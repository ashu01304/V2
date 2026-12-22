"""Opt-in browser check with synthetic quotes; never connects to the live manager."""

from datetime import date, datetime, timezone
from pathlib import Path
import sys
import logging
import threading
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

import alerts_dashboard as dashboard
from alert_backend_fixtures import isolated_backend
app = dashboard.app
from dashboard_components.price_alerts import contract_months


class FixtureClient:
    bid, ask = .08, .10
    available = True
    def __init__(self, *args):
        self.client = self

    def replace(self, texts):
        pass

    def live_many(self, texts):
        if not self.available:
            return [dict(data={}, message='No complete fresh bid/ask recipe available') for _ in texts]
        return [dict(data=dict(bid=self.bid, ask=self.ask, timestamp=datetime.now(timezone.utc).isoformat())) for text in texts]


def main():
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    with patch('alerts_dashboard.WorkflowLiveClient', FixtureClient), patch(
            'dashboard_components.contract_selector.contract_months', side_effect=lambda product, cells=None:
            contract_months(product, cells, today=date(2026, 11, 16))), isolated_backend(dashboard, FixtureClient) as monitor, sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='msedge', headless=True)
        server = make_server('127.0.0.1', 0, app.server, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        page = browser.new_page(viewport={'width': 1440, 'height': 1000})
        errors = []
        accept_changes = True
        confirmations = []
        def confirm_target(dialog):
            confirmations.append(dialog.message)
            dialog.accept() if accept_changes else dialog.dismiss()
        page.on('dialog', confirm_target)
        page.on('pageerror', lambda error: errors.append(str(error)))
        try:
            page.goto(f'http://127.0.0.1:{server.server_port}', wait_until='networkidle')
            page.get_by_text('Keep your levels in sight').wait_for()
            page.evaluate("window.dash_clientside.set_props('alerts-tick',{interval:100})")
            assert page.locator('#alerts-sound').get_attribute('aria-pressed') == 'true'
            page.get_by_role('heading', name='Your alerts').click()
            page.wait_for_function("document.getElementById('alerts-sound').textContent === 'Sound on'")
            assert page.locator('.page-header').count() == 0
            assert page.locator('#alerts-builder-gap').count() == 0
            assert page.locator('#alerts-basis').count() == 0
            assert page.locator('#alerts-target').get_attribute('type') == 'text'
            assert page.locator('.alert-form .dash-input-stepper').count() == 0
            controls = [page.locator('#'+key).bounding_box() for key in
                        ('alerts-product', 'alerts-target', 'alerts-direction', 'alerts-save')]
            assert max(box['y'] for box in controls) - min(box['y'] for box in controls) < 3, controls
            page.get_by_role('button', name='Select Z26', exact=True).wait_for()
            page.locator('#alerts-product').click()
            page.get_by_role('option', name='CO', exact=True).click()
            assert 'CO' in page.locator('#alerts-product').inner_text()
            page.locator('#alerts-product').click()
            page.get_by_role('option', name='CL', exact=True).click()
            page.get_by_role('button', name='Select Z26', exact=True).click()
            page.wait_for_function("document.getElementById('alerts-structure').value === 'Z26-F27'")
            page.locator('#alerts-target').fill('0.1')
            page.locator('#alerts-target').hover()
            page.mouse.wheel(0, -100)
            page.wait_for_function("document.getElementById('alerts-target').value === '0.11'")
            page.mouse.wheel(0, 100)
            page.wait_for_function("document.getElementById('alerts-target').value === '0.10'")
            page.locator('#alerts-save').click()
            page.locator('.alert-card').wait_for()
            assert page.locator('.alert-card').count() == 1
            assert '1.0 ticks away' in page.locator('.alert-card').inner_text()
            assert '0.09' in page.locator('.alert-card').inner_text()
            assert page.locator('.structure-description').first.inner_text() == '1 Dec 2026 spread'
            assert page.locator('.meter').count() == 0
            assert page.locator('#alerts-sound').inner_text() == 'Sound on'
            row_price = page.locator('.row-target input').first
            accept_changes = False
            row_price.hover()
            for _ in range(3):
                page.mouse.wheel(0, 100)
            page.wait_for_function("document.querySelector('.row-target input').value === '0.07'")
            assert not confirmations
            page.wait_for_timeout(3300)
            assert row_price.input_value() == '0.07'
            assert page.evaluate("JSON.parse(localStorage.getItem('alerts-saved'))[0].target") == .1
            page.locator('.target-apply').first.click()
            page.wait_for_function("document.querySelector('.row-target input').value === '0.1'")
            assert confirmations and 'Change target' in confirmations[-1]
            assert page.evaluate("JSON.parse(localStorage.getItem('alerts-saved'))[0].target") == .1
            accept_changes = True
            def target(value, ticks):
                row_price.fill(value)
                row_price.press('Tab')
                page.locator('.target-apply').first.click()
                page.wait_for_function("expected => JSON.parse(localStorage.getItem('alerts-saved'))[0].target === expected", arg=float(value))
                page.wait_for_function("expected => Math.abs(Number(document.querySelector('.signal-box').dataset.alertTicks) - expected) < 1e-7", arg=ticks)
                page.wait_for_timeout(150)

            target('0.11', 2)
            target('0.1001', 1.01)
            target('0.10', 1)
            target('0.099', .9)
            target('0.095', .5)
            target('0.09', 0)
            target('0.089', 0)
            target('0.10', 1)
            row_price.hover()
            row_price.hover()
            page.mouse.wheel(0, 100)
            page.locator('.target-apply').first.click()
            page.locator('.signal-box.blinking').wait_for()
            page.wait_for_timeout(3400)  # A live poll must not repeat a reached alert.
            assert row_price.input_value() == '0.09'
            row_price.hover()
            page.mouse.wheel(0, -100)
            page.locator('.target-apply').first.click()
            page.wait_for_function("!document.querySelector('.signal-box.blinking')")
            assert row_price.input_value() == '0.10'
            row_price.hover()
            page.mouse.wheel(0, 100)
            page.locator('.target-apply').first.click()
            page.locator('#alerts-sound').click()
            row_price.hover()
            row_price.hover()
            page.mouse.wheel(0, -100)
            page.locator('.target-apply').first.click()
            page.wait_for_function("!document.querySelector('.signal-box.blinking')")
            row_price.hover()
            page.mouse.wheel(0, 100)
            page.locator('.target-apply').first.click()
            page.locator('.signal-box.blinking').wait_for()
            page.wait_for_timeout(300)
            row_price.hover()
            page.mouse.wheel(0, -100)
            page.locator('.target-apply').first.click()
            page.wait_for_function("!document.querySelector('.signal-box.blinking')")
            FixtureClient.available = False
            page.wait_for_timeout(3300)
            assert page.locator('.signal-box small').inner_text() == 'LIVE MIDPOINT'
            assert page.locator('.signal-box strong').inner_text() == '0.09'
            assert '1.0 ticks away' in page.locator('.signal-box span').inner_text()
            assert 'stale' not in page.locator('.signal-box').inner_text()
            assert page.locator('.signal-box.blinking').count() == 0
            page.reload(wait_until='networkidle')
            page.evaluate("window.dash_clientside.set_props('alerts-tick',{interval:100})")
            page.wait_for_function("document.querySelector('.signal-box strong')?.textContent === '0.09'")
            assert page.locator('.signal-box strong').inner_text() == '0.09'
            FixtureClient.available = True
            FixtureClient.bid, FixtureClient.ask = .10, .12
            page.wait_for_function("document.querySelector('.signal-box strong').textContent === '0.11'")
            FixtureClient.bid, FixtureClient.ask = .08, .10
            page.wait_for_function("document.querySelector('.signal-box strong').textContent === '0.09'")
            row_price.fill('0.125')
            # A live poll must preserve a focused price input before debounce/blur.
            FixtureClient.bid, FixtureClient.ask = .11, .13
            page.wait_for_function("document.querySelector('.signal-box strong').textContent === '0.12'")
            assert row_price.input_value() == '0.125'
            FixtureClient.bid, FixtureClient.ask = .08, .10
            row_price.press('Tab')
            page.locator('.target-apply').first.click()
            page.wait_for_function("document.querySelector('.signal-box span').textContent === '3.5 ticks away'")
            row_price.fill('0.10')
            row_price.press('Tab')
            page.locator('.target-apply').first.click()
            page.wait_for_function("document.querySelector('.signal-box span').textContent === '1.0 ticks away'")
            page.locator('.alert-card').get_by_role('button', name='Edit CL').click()
            page.get_by_role('button', name='Save changes').wait_for()
            page.wait_for_function("document.querySelector('.month-cell.selected') !== null")
            page.locator('#alerts-target').fill('0.05')
            page.locator('#alerts-save').click()
            page.locator('.alert-card.met').wait_for()
            assert page.locator('.alert-card').count() == 1
            assert page.locator('.signal-box span').first.inner_text() == '4 ticks better'
            page.reload(wait_until='networkidle')
            page.evaluate("window.dash_clientside.set_props('alerts-tick',{interval:100})")
            page.locator('.alert-card.met').wait_for()
            assert page.locator('.row-target input').first.input_value() == '0.05'
            page.get_by_role('button', name='Select F27', exact=True).click()
            page.wait_for_function("document.getElementById('alerts-structure').value === 'F27-G27'")
            page.locator('#alerts-target').fill('0.12')
            page.locator('#alerts-save').click()
            page.wait_for_function("document.querySelectorAll('.alert-card').length === 2")
            page.get_by_role('button', name='Select G27', exact=True).click()
            page.locator('#alerts-month-editor').wait_for(state='visible')
            page.locator('#alerts-builder-kind').click()
            page.get_by_role('option', name='Fly', exact=True).click()
            page.wait_for_function("document.getElementById('alerts-structure').value === 'G27-2*H27+J27'")
            page.locator('#alerts-builder-kind').hover()
            page.mouse.wheel(0, -100)
            page.wait_for_function("document.getElementById('alerts-structure').value === 'G27-3*H27+3*J27-K27'")
            page.mouse.wheel(0, 100)
            page.wait_for_function("document.getElementById('alerts-structure').value === 'G27-2*H27+J27'")
            page.locator('#alerts-builder-count').hover()
            page.mouse.wheel(0, -100)
            page.wait_for_function("document.getElementById('alerts-structure').value === '2*G27-4*H27+2*J27'")
            page.mouse.wheel(0, 100)
            page.wait_for_function("document.getElementById('alerts-structure').value === 'G27-2*H27+J27'")
            page.screenshot(path='data/alerts_month_popup_preview.png', full_page=True)
            page.keyboard.press('Escape')
            page.locator('#alerts-month-editor').wait_for(state='hidden')
            assert page.locator('#alerts-structure').input_value() == 'G27-2*H27+J27'
            page.locator('#alerts-target').fill('0.25')
            page.locator('#alerts-save').click()
            page.wait_for_function("document.querySelectorAll('.alert-card').length === 3")
            assert page.locator('#alerts-product').evaluate("el=>getComputedStyle(el).backgroundColor") == 'rgb(14, 20, 28)'
            page.locator('#alerts-search').fill('February fly')
            page.wait_for_function("document.querySelectorAll('.alert-card').length === 1")
            assert 'G27' in page.locator('.alert-card').inner_text()
            assert len(monitor.snapshot()['alerts']) == 3
            page.locator('#alerts-search').fill('not-a-real-contract')
            page.get_by_text('No alerts match your search.').wait_for()
            page.locator('#alerts-search').fill('')
            page.wait_for_function("document.querySelectorAll('.alert-card').length === 3")
            page.locator('#alerts-sort').click()
            page.wait_for_function("document.querySelector('.row-target input').value === '0.12'")
            FixtureClient.bid, FixtureClient.ask = .24, .26
            page.wait_for_function("document.querySelector('.signal-box strong').textContent === '0.25'")
            assert page.locator('.row-target input').first.input_value() == '0.12'
            page.locator('#alerts-sort').click()
            page.wait_for_function("document.querySelector('.row-target input').value === '0.25'")
            FixtureClient.bid, FixtureClient.ask = .08, .10
            page.wait_for_function("document.querySelector('.signal-box strong').textContent === '0.09'")
            assert page.locator('.row-target input').first.input_value() == '0.25'
            page.locator('#alerts-sort').click()
            page.wait_for_function("document.querySelector('.row-target input').value === '0.12'")
            cards = [page.locator('.alert-card').nth(index).bounding_box() for index in range(3)]
            assert max(box['y'] for box in cards) - min(box['y'] for box in cards) < 3, cards
            assert cards[0]['x'] < cards[1]['x'] < cards[2]['x'], cards
            assert max(box['height'] for box in cards) < 150, cards
            page.screenshot(path='data/alerts_dashboard_preview.png', full_page=True)
            page.set_viewport_size({'width': 390, 'height': 844})
            page.screenshot(path='data/alerts_dashboard_mobile_preview.png', full_page=True)
            assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
            page.locator('.alert-card').first.get_by_role('button', name='Delete CL').click()
            page.wait_for_function("document.querySelectorAll('.alert-card').length === 2")
            page.get_by_role('button', name='Select X27', exact=True).click()
            page.locator('#alerts-month-editor').wait_for(state='visible')
            page.locator('#alerts-builder-kind').click()
            page.get_by_role('option', name='Spread', exact=True).click()
            page.wait_for_function("document.getElementById('alerts-structure').value === 'X27-Z27'")
            page.locator('#alerts-target').fill('0.085')
            page.locator('#alerts-direction').click()
            page.get_by_role('option', name='At / below').click()
            page.locator('#alerts-save').click()
            page.wait_for_function("document.querySelectorAll('.alert-card').length === 3")
            assert '0.5 ticks away' in page.locator('.alert-card').last.inner_text()
            assert 'MIDPOINT' in page.locator('.alert-card').last.inner_text()
            assert not errors, errors
            print('PASS: add, live colours, edit, persistence, delete, mobile layout; no browser errors.')
            print('Screenshots: data/alerts_dashboard_preview.png and data/alerts_dashboard_mobile_preview.png')
        except Exception:
            print('Selector diagnostics:', page.locator('#alerts-structure').input_value(),
                  page.locator('#alerts-builder-message').inner_text(), page.locator('#alerts-builder-kind').inner_text())
            page.screenshot(path='data/alerts_selector_failure.png', full_page=True)
            raise
        finally:
            browser.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == '__main__':
    main()
