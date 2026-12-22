from pathlib import Path
import sys
from threading import Thread
from unittest.mock import patch
import logging

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pandas as pd
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server
import intraday_dashboard as dashboard


def main():
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    minutes = pd.DataFrame({'price': [1 + i * .01 for i in range(20)]}, index=pd.date_range('2026-12-07T09:00Z', periods=20, freq='min'))
    with patch('dashboard_components.contract_selector.contract_months', return_value=['F27', 'G27', 'H27']), patch.object(dashboard, 'load_session_minutes', return_value=minutes) as loader, patch.object(dashboard, 'session_window', return_value=(pd.Timestamp('2026-12-07', tz='UTC'), pd.Timestamp('2026-12-07T12:00Z'))), sync_playwright() as p:
        server = make_server('127.0.0.1', 0, dashboard.app.server, threaded=True)
        Thread(target=server.serve_forever, daemon=True).start()
        browser = p.chromium.launch(channel='msedge', headless=True)
        try:
            page = browser.new_page(viewport={'width': 1440, 'height': 920})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(f'http://127.0.0.1:{server.server_port}', wait_until='networkidle')
            assert page.locator('.dash-graph').count() == 1
            assert page.locator('[role=tab]').count() == 0
            loader.assert_not_called()
            page.get_by_role('button', name='Select F27', exact=True).click()
            graph = "document.querySelector('#intraday-candle-chart .js-plotly-plot')"
            page.wait_for_function(f'{graph}.data.length === 5')
            assert loader.call_args.args == ('CL', 'F27-G27', 12)
            assert loader.call_args.kwargs['calendar_timezone'] == 'Europe/London'
            page.locator('#intraday-days').hover()
            page.mouse.wheel(0, -100)
            page.wait_for_function(f"{graph}.layout.uirevision.endsWith(':13:candles:15')")
            assert loader.call_args.args[2] == 13
            page.mouse.wheel(0, 100)
            page.wait_for_function(f"{graph}.layout.uirevision.endsWith(':12:candles:15')")
            page.locator('#intraday-days').fill('5')
            page.locator('#intraday-days').press('Tab')
            page.wait_for_function(f"{graph}.layout.uirevision.endsWith(':5:candles:15')")
            assert loader.call_args.args[2] == 5
            for boundary, delta in [('1', 100), ('30', -100)]:
                page.locator('#intraday-days').fill(boundary)
                page.locator('#intraday-days').press('Tab')
                page.wait_for_function(f"{graph}.layout.uirevision.endsWith(':{boundary}:candles:15')")
                page.locator('#intraday-days').hover()
                page.mouse.wheel(0, delta)
                assert page.locator('#intraday-days').input_value() == boundary
            page.locator('#intraday-builder-clear').click()
            page.wait_for_function(f'{graph}.data.length === 0')
            assert not errors, errors
            assert not dashboard.plot_contract({'product': 'CL', 'expression': 'F27'}, 1.5).data
            page.set_viewport_size({'width': 390, 'height': 844})
            page.wait_for_timeout(300)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            print('PASS: minute plot, days typing and wheel, bounds, clear, mobile, no browser errors')
        finally:
            browser.close()
            server.shutdown()


if __name__ == '__main__':
    main()
