"""Focused alerts integration check for the shared selector with an isolated backend."""
import logging
from pathlib import Path
import sys
from threading import Thread
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

import alerts_dashboard as dashboard
from alert_backend_fixtures import isolated_backend
from price_alerts_browser_check import FixtureClient


def main():
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    with patch('dashboard_components.contract_selector.contract_months', return_value=['F27', 'G27', 'H27']), \
         isolated_backend(dashboard, FixtureClient), sync_playwright() as p:
        server = make_server('127.0.0.1', 0, dashboard.app.server, threaded=True)
        Thread(target=server.serve_forever, daemon=True).start()
        browser = p.chromium.launch(channel='msedge', headless=True)
        page = browser.new_page(viewport={'width': 1440, 'height': 920})
        page.set_default_timeout(10_000)
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('dialog', lambda dialog: dialog.accept())
        try:
            page.goto(f'http://127.0.0.1:{server.server_port}', wait_until='networkidle')
            page.get_by_role('button', name='Select F27', exact=True).click()
            page.locator('#alerts-builder-kind').click()
            page.get_by_role('option', name='Fly', exact=True).click()
            page.locator('#alerts-builder-count').fill('2')
            page.locator('#alerts-builder-count').press('Tab')
            page.wait_for_function("document.getElementById('alerts-structure').value === '2*F27-4*G27+2*H27'")
            page.keyboard.press('Escape')
            page.locator('.contract-month-value').nth(0).drag_to(page.locator('.contract-month-value').nth(1))
            page.wait_for_function("document.getElementById('alerts-structure').value === '2*G27-4*H27+2*J27'")
            page.locator('#alerts-target').fill('0.1')
            page.locator('#alerts-target').press('Tab')
            page.locator('#alerts-save').click()
            page.wait_for_function("document.querySelectorAll('.alert-card').length === 1")
            page.wait_for_function("document.getElementById('alerts-structure').value === ''")
            page.locator('.alert-card button[aria-label^="Edit "]').click()
            page.locator('#alerts-month-editor').wait_for(state='visible')
            assert page.locator('#alerts-builder-count').input_value() == '2'
            page.locator('#alerts-builder-kind').hover()
            page.mouse.wheel(0, -100)
            page.wait_for_function("document.getElementById('alerts-structure').value === '2*G27-6*H27+6*J27-2*K27'")
            page.locator('#alerts-target').fill('0.2')
            page.locator('#alerts-target').press('Tab')
            page.locator('#alerts-save').click()
            page.wait_for_function("document.getElementById('alerts-structure').value === ''")
            assert page.locator('.alert-card').count() == 1
            page.set_viewport_size({'width': 390, 'height': 844})
            page.get_by_role('button', name='Select H27', exact=True).click()
            page.locator('#alerts-builder-kind').click()
            page.get_by_role('option', name='Spread', exact=True).click()
            page.wait_for_function("document.getElementById('alerts-structure').value === 'H27-J27'")
            page.locator('#alerts-target').fill('0.085')
            page.locator('#alerts-target').press('Tab')
            page.locator('#alerts-direction').click()
            page.get_by_role('option', name='At / below').click()
            page.locator('#alerts-save').click()
            page.wait_for_function("document.querySelectorAll('.alert-card').length === 2")
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert not errors, errors
            print('PASS: alerts selector drag/drop, wheel, saved-construction editing, reset after save, desktop and mobile saves')
        finally:
            browser.close()
            server.shutdown()
            server.server_close()


if __name__ == '__main__':
    main()
