"""Check both dashboards together with synthetic data and temporary local servers."""
from contextlib import ExitStack
from pathlib import Path
import sys
import re
import threading
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

import alerts_dashboard
from dashboard_components import seac_experiment as seac
from price_alerts_browser_check import FixtureClient
from seac_browser_check import FixtureExpiry, fixture_history
from seac_experiment import app as chart_app
from alert_backend_fixtures import isolated_backend


def main():
    with ExitStack() as stack, sync_playwright() as playwright:
        stack.enter_context(patch.object(seac, 'history', side_effect=fixture_history))
        stack.enter_context(patch.object(seac, 'OfficialExpiryLookup', FixtureExpiry))
        stack.enter_context(patch.object(seac, 'database_signature', return_value=(1,)))
        stack.enter_context(patch.object(seac, 'daily_minute_bars', return_value=(pd.DataFrame(), 'Synthetic data.')))
        stack.enter_context(patch.object(seac, 'fetch_live_quote', return_value=None))
        stack.enter_context(patch.object(alerts_dashboard, 'WorkflowLiveClient', FixtureClient))
        monitor = stack.enter_context(isolated_backend(alerts_dashboard, FixtureClient))
        servers = {port: make_server('127.0.0.1', 0, app.server, threaded=True)
                   for port, app in [(8057, chart_app), (8061, alerts_dashboard.app)]}
        threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in servers.values()]
        for thread in threads:
            thread.start()
        browser = playwright.chromium.launch(channel='msedge', headless=True)
        try:
            context = browser.new_context(viewport={'width': 1440, 'height': 1000})
            context.set_default_timeout(15_000)
            errors = []
            def watch_page(page):
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.on('dialog', lambda dialog: dialog.accept())
            context.on('page', watch_page)


            def route_dashboard(route):
                url = urlsplit(route.request.url)
                destination = f'http://127.0.0.1:{servers[url.port].server_port}{url.path}'
                if url.query:
                    destination += '?' + url.query
                route.fulfill(response=route.fetch(url=destination))

            # Reserve neither user's real dashboard port; proxy only this isolated browser.
            context.route('http://127.0.0.1:8057/**', route_dashboard)
            context.route('http://127.0.0.1:8061/**', route_dashboard)
            chart = context.new_page()
            chart.goto('http://127.0.0.1:8057/', wait_until='networkidle')
            chart.locator('.seac-month-value').first.click()
            chart.locator('#seac-structure').click()
            chart.get_by_role('option', name='Fly', exact=True).click()
            chart.locator('#seac-leg-count').fill('1')
            chart.locator('#seac-close-month').click()
            chart.locator('#seac-add-alert').click()
            chart.locator('#seac-alert-form').wait_for(state='visible')
            assert chart.locator('#seac-alert-target').bounding_box()['width'] >= 100
            chart.screenshot(path='data/seac_alert_form_preview.png', full_page=True)
            expression = chart.locator('#seac-alert-structure').inner_text().split(' ', 1)[1]
            chart.locator('#seac-alert-target').fill('invalid')
            chart.locator('#seac-alert-save').click()
            chart.wait_for_function("document.querySelector('#seac-alert-result').textContent.includes('finite target')")
            chart.locator('#seac-alert-target').fill('0.10')
            chart.locator('#seac-alert-save').click()
            chart.wait_for_function("document.querySelector('#seac-alert-result').textContent === 'Alert added.'")
            assert len(context.pages) == 1  # Saving must never redirect or open an alert tab.
            assert chart.url == 'http://127.0.0.1:8057/'
            alerts = context.new_page()
            alerts.goto('http://127.0.0.1:8061/', wait_until='networkidle')
            alerts.locator('.alert-card').wait_for()
            assert alerts.locator('#alerts-sound').get_attribute('aria-pressed') == 'true'
            alerts.get_by_role('heading', name='Your alerts').click()
            alerts.wait_for_function("document.getElementById('alerts-sound').textContent === 'Sound on'")
            alerts.locator('#alerts-sound').click()
            saved_alert = alerts.evaluate("JSON.parse(localStorage.getItem('alerts-saved'))[0]")
            chart.evaluate('alert => window.saveSeacAlert(alert)', saved_alert)
            assert len(alerts.evaluate("JSON.parse(localStorage.getItem('alerts-saved'))")) == 1
            chart.evaluate('alert => window.saveSeacAlert({...alert,target:.11})', saved_alert)
            alerts.wait_for_function("document.querySelector('.row-target input').value === '0.11'")
            assert alerts.locator('.alert-card').count() == 1
            chart.evaluate('alert => window.saveSeacAlert(alert)', saved_alert)
            alerts.wait_for_function("document.querySelector('.row-target input').value === '0.10'")
            assert expression in alerts.locator('.contract-link').inner_text()
            alerts.get_by_role('button', name=re.compile(r'^Mute CL')).click()
            alerts.wait_for_function("document.querySelector('.signal-box').dataset.alertMuted === 'true'")
            alerts.locator('#alerts-sound').click()
            target = alerts.locator('.row-target input')
            target.fill('0.09')
            target.press('Tab')
            alerts.locator('.target-apply').first.click()
            alerts.locator('.signal-box.blinking').wait_for()
            alerts.wait_for_timeout(300)
            target.fill('0.10')
            target.press('Tab')
            alerts.locator('.target-apply').first.click()
            alerts.wait_for_function("!document.querySelector('.signal-box.blinking')")
            alerts.get_by_role('button', name=re.compile(r'^Unmute CL')).click()
            alerts.wait_for_function("document.querySelector('.signal-box').dataset.alertMuted === 'false'")
            target.fill('0.09')
            target.press('Tab')
            alerts.locator('.target-apply').first.click()
            alerts.get_by_role('button', name=re.compile(r'^Mute CL')).click()
            alerts.get_by_role('button', name=re.compile(r'^Unmute CL')).wait_for()
            alerts.reload(wait_until='networkidle')
            alerts.get_by_role('button', name=re.compile(r'^Unmute CL')).wait_for()
            assert alerts.locator('.signal-box').get_attribute('data-alert-muted') == 'true'
            with alerts.expect_popup() as popup:
                alerts.locator('.contract-link').click()
            reopened = popup.value
            reopened.locator('#seac-expression').wait_for()
            reopened.wait_for_function('expected => document.querySelector("#seac-expression").textContent.includes(expected)', arg=expression)
            reopened.wait_for_function("document.querySelector('#seac-chart .js-plotly-plot')?._seacVisibilityControls")
            assert reopened.locator('#seac-status .seac-error').count() == 0
            alerts.bring_to_front()
            alerts.get_by_role('button', name=re.compile(r'^Unmute CL')).click()
            alerts.get_by_role('button', name=re.compile(r'^Mute CL')).wait_for()
            alerts.reload(wait_until='networkidle')
            alerts.get_by_role('button', name=re.compile(r'^Mute CL')).wait_for()
            alerts.wait_for_function("document.querySelector('.signal-box')?.dataset.alertMuted === 'false'")
            # Another save on 8057 updates an existing alert page without reloading it.
            chart.bring_to_front()
            chart.locator('#seac-add-alert').click()
            chart.locator('#seac-alert-form').wait_for(state='visible')
            chart.locator('#seac-alert-target').fill('0.12')
            chart.locator('#seac-alert-save').click()
            chart.wait_for_function("document.querySelector('#seac-alert-result').textContent === 'Alert updated.'")
            alerts.wait_for_function("document.querySelector('.row-target input').value === '0.12'")
            assert alerts.locator('.alert-card').count() == 1
            chart.locator('#seac-add-alert').click()
            chart.locator('#seac-alert-form').wait_for(state='visible')
            chart.locator('#seac-alert-target').fill('0.08')
            chart.locator('#seac-alert-direction').click()
            chart.get_by_role('option', name='At / below', exact=False).click()
            chart.locator('#seac-alert-save').click()
            chart.wait_for_function("document.querySelector('#seac-alert-result').textContent === 'Alert added.'")
            alerts.wait_for_function("document.querySelectorAll('.alert-card').length === 2")
            assert not errors, errors
            print('PASS: direct 8057 saves without navigation, live alert list sync, chart links, mute/unmute and persistence.')
        except Exception:
            for page in context.pages:
                print('Page:', page.url)
                print(ascii(page.locator('body').inner_text()[:1500]))
                if ':8061/' in page.url:
                    page.screenshot(path='data/dashboard_links_failure.png', full_page=True)
            print('Browser errors:', errors)
            raise
        finally:
            browser.close()
            for server in servers.values():
                server.shutdown()
            for thread in threads:
                thread.join(timeout=5)


if __name__ == '__main__':
    main()
