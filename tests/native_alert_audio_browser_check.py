"""Prove the backend continues monitoring and sounding with every page closed."""
from pathlib import Path
import sys
import threading
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

import alerts_dashboard as dashboard
from dashboard_components.price_alerts import make_alert
from price_alerts_browser_check import FixtureClient
from alert_backend_fixtures import isolated_backend


def main():
    with patch.object(FixtureClient, 'bid', .095), patch.object(FixtureClient, 'ask', .097), isolated_backend(
            dashboard, FixtureClient) as monitor, sync_playwright() as playwright:
        row = make_alert('CL', 'F27-G27', .1, 'above')
        monitor.upsert(row)
        monitor.player.wait_for([1])
        server = make_server('127.0.0.1', 0, dashboard.app.server, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        browser = playwright.chromium.launch(channel='msedge', headless=True,
                                             args=['--autoplay-policy=user-gesture-required'])
        try:
            context = browser.new_context()
            page = context.new_page()
            page.add_init_script("window.AudioContext=class { constructor() { throw new Error('Browser audio disabled'); } };")
            requests = []
            page.on('request', lambda request: requests.append((request.method, request.url)))
            page.goto(f'http://127.0.0.1:{server.server_port}', wait_until='networkidle')
            page.locator('.alert-card').wait_for()
            assert page.locator('#alerts-sound').inner_text() == 'Sound on'
            page.close()
            assert not context.pages
            FixtureClient.bid, FixtureClient.ask = .099, .101
            monitor.tick()
            assert monitor.player.events == [1]  # Exact target stays in the one-sound range.
            FixtureClient.bid, FixtureClient.ask = .100, .102
            monitor.player.wait_for([1, 3])  # No browser exists to request this alarm.
            monitor.mute(row['id'])
            FixtureClient.bid, FixtureClient.ask = .04, .06
            monitor.tick()
            FixtureClient.bid, FixtureClient.ask = .08, .10
            monitor.tick()
            assert monitor.player.events == [1, 3]
            page = context.new_page()
            page.goto(f'http://127.0.0.1:{server.server_port}', wait_until='networkidle')
            page.get_by_role('button', name='Unmute CL', exact=False).wait_for()
            monitor.sound(False)
            page.reload(wait_until='networkidle')
            page.wait_for_function("document.getElementById('alerts-sound').textContent === 'Sound off'")
            assert not any(method == 'POST' and url.endswith('/alert-sound') for method, url in requests)
            print('PASS: backend alarms fire with all browser pages closed; mute state survives reopening; browser never triggers alarms.')
        finally:
            browser.close()
            server.shutdown()
            thread.join(timeout=5)


if __name__ == '__main__':
    main()
