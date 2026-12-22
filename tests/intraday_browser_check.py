"""Opt-in browser check of the standalone charts, using synthetic minute data."""
from contextlib import ExitStack
from pathlib import Path
import sys
import logging
from threading import Thread
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

import intraday_dashboard as dashboard
from dashboard_components import minute_charts as charts


def main():
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    index = pd.date_range('2026-11-24T23:00Z', periods=180, freq='min')
    prices = np.sin(np.arange(len(index)) / 20) * .02
    minutes = pd.DataFrame({'price': prices}, index=index)
    candles = pd.DataFrame({'open': prices[::15], 'close': prices[::15] + .005,
                            'high': prices[::15] + .01, 'low': prices[::15] - .01}, index=index[::15])
    with ExitStack() as stack, sync_playwright() as p:
        stack.enter_context(patch('dashboard_components.contract_selector.contract_months', return_value=['F27', 'G27', 'H27']))
        candle_loader = stack.enter_context(patch.object(charts, 'load_candles', return_value=candles))
        minute_loader = stack.enter_context(patch.object(charts, 'load_session_minutes', return_value=minutes))
        stack.enter_context(patch.object(charts, 'database_signature', return_value=['fixture']))
        stack.enter_context(patch.object(charts, 'fetch_live_quote', return_value=None))
        server = make_server('127.0.0.1', 0, dashboard.app.server, threaded=True)
        Thread(target=server.serve_forever, daemon=True).start()
        browser = p.chromium.launch(channel='msedge', headless=True)
        try:
            page = browser.new_page(viewport={'width': 1440, 'height': 920})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(f'http://127.0.0.1:{server.server_port}', wait_until='networkidle')
            page.wait_for_selector('.month-value')
            assert page.get_by_text('Analysis', exact=True).count() == 0
            assert page.get_by_text('Prediction', exact=True).count() == 0
            assert page.locator('#research-controls-panel').count() == 0
            assert page.locator('#intraday-charts-panel .dash-graph').count() == 2
            assert page.locator('#intraday-days').input_value() == '12'
            assert page.locator('#popup-overlay-days').count() == 0
            candle_loader.assert_not_called()
            page.locator('.month-value').first.click()
            page.wait_for_function("document.querySelector('#alerts-expression').textContent.includes('-')")
            page.wait_for_function("document.querySelector('#popup-candle-chart .js-plotly-plot').data.length > 0 && document.querySelector('#popup-overlay-chart .js-plotly-plot').data.length > 0")
            page.wait_for_timeout(500)
            assert candle_loader.call_args.kwargs == dict(past_days=12, calendar_timezone='Europe/London')
            assert minute_loader.call_args.args[2] == 12
            calls = candle_loader.call_count
            page.wait_for_timeout(1_000)
            assert candle_loader.call_count == calls, 'Idle selection should not reload history'
            page.locator('#intraday-builder-count').fill('2')
            page.locator('#intraday-builder-count').press('Tab')
            page.wait_for_function("document.querySelector('#alerts-expression').textContent.includes('2*')")
            page.locator('#intraday-builder-kind').click()
            page.get_by_role('option', name='Fly', exact=True).click()
            page.wait_for_function("document.querySelector('#alerts-expression').textContent.includes('4*')")
            page.locator('#intraday-close-month').click()
            page.locator('.contract-month-value').nth(0).drag_to(page.locator('.contract-month-value').nth(1))
            page.wait_for_function("document.querySelector('#alerts-expression').textContent === 'CL 2*G27-4*H27+2*J27'")
            assert page.locator('.contract-month-value').nth(0).inner_text() == '0'
            assert page.locator('.contract-month-value').nth(1).inner_text() == '2 Fly'
            page.locator('#popup-candle-timeframe').click()
            page.get_by_role('option', name='30 minutes', exact=True).click()
            page.wait_for_function("document.querySelector('#popup-candle-chart .js-plotly-plot').layout.meta.selection.expression.includes('4*')")
            page.locator('#intraday-days').fill('8')
            page.locator('#intraday-days').press('Tab')
            graph_js = "document.querySelector('#popup-overlay-chart .js-plotly-plot')"
            page.wait_for_function(f"{graph_js}.layout.meta.zeroReference !== null")
            # Move the real Plotly editable shape using the mouse, then use its wheel control.
            page.wait_for_function(f"{graph_js}.layout.uirevision.endsWith(':8')")
            assert candle_loader.call_args.kwargs['past_days'] == 8
            assert minute_loader.call_args.args[2] == 8
            page.locator('#popup-overlay-chart').scroll_into_view_if_needed()
            page.wait_for_timeout(500)
            loads = minute_loader.call_count
            coordinates = page.evaluate(f"""() => {{
                const g = {graph_js}, r = g.getBoundingClientRect(), a = g._fullLayout.xaxis;
                return {{x: r.left + a._offset + a.l2p(0),
                         target: r.left + a._offset + a.l2p(60),
                         y: r.top + g._fullLayout.yaxis._offset + 100}};
            }}""")
            page.mouse.move(coordinates['x'], coordinates['y'])
            page.mouse.down()
            page.mouse.move(coordinates['target'], coordinates['y'], steps=10)
            page.mouse.up()
            page.wait_for_function(f"{graph_js}.layout.meta.zeroAt >= 58 && {graph_js}.layout.meta.zeroAt <= 62")
            reference = page.evaluate(f"{graph_js}.layout.meta.zeroAt")
            coordinates = page.evaluate(f"""() => {{
                const g = {graph_js}, r = g.getBoundingClientRect(), a = g._fullLayout.xaxis;
                return {{x: r.left + a._offset + a.l2p(g.layout.meta.zeroAt),
                         y: r.top + g._fullLayout.yaxis._offset + 100}};
            }}""")
            page.mouse.move(coordinates['x'], coordinates['y'])
            page.mouse.wheel(0, -100)
            page.wait_for_function(f"{graph_js}.layout.meta.zeroAt === {reference + 1}")
            assert minute_loader.call_count == loads, 'Reference moves must reuse loaded history'
            page.locator('#popup-overlay-zero-base input').uncheck()
            page.wait_for_function(f"{graph_js}.layout.meta.zeroReference === null")
            page.locator('#popup-overlay-zero-base input').check()
            page.wait_for_function(f"{graph_js}.layout.meta.zeroReference?.x === {reference + 1}")
            page.wait_for_timeout(600)
            page.screenshot(path='data/intraday_dashboard_preview.png', full_page=True)
            page.locator('#intraday-builder-clear').click()
            page.wait_for_function("document.querySelector('#alerts-expression').textContent === 'No contract selected'")
            page.wait_for_function("document.querySelector('#popup-candle-chart .js-plotly-plot').data.length === 0 && document.querySelector('#popup-overlay-chart .js-plotly-plot').data.length === 0")
            page.locator('#alerts-product').click()
            page.get_by_role('option', name='NG', exact=True).click()
            page.locator('.month-value').first.click()
            page.wait_for_function("document.querySelector('#alerts-expression').textContent.startsWith('NG ')")
            page.set_viewport_size({'width': 600, 'height': 900})
            page.wait_for_timeout(500)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert not errors, errors
            print('PASS: two charts, selection, controls, drag and wheel zero reference without history reloads, clear, product switch, mobile width; no browser errors')
        finally:
            browser.close()
            server.shutdown()


if __name__ == '__main__':
    main()
