"""Opt-in 8060 browser check using synthetic history, without the live manager."""
from contextlib import ExitStack
from pathlib import Path
import sys
import logging
import threading
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from analysis.expiry import OfficialExpiryLookup
from analysis.expression import parse_expression
from dashboard_components import seac_experiment as seac
from seac_experiment import app


class FixtureExpiry:
    def get(self, product, code):
        official = OfficialExpiryLookup().get(product, code)
        return official if official is not None else pd.Timestamp(
            2000 + int(code[1:]), seac.MONTHS.index(code[0]) + 1, 1) - pd.offsets.BDay(5)


def fixture_history(product, expression, start, end, window, signature):
    month = parse_expression(expression)[0][1][0]
    series = {}
    for year in range(start, end + 1):
        expiry = FixtureExpiry().get(product, f'{month}{year % 100:02d}')
        if expiry is None:
            continue
        dates = pd.bdate_range(end=expiry, periods=window + 1)
        series[year] = pd.DataFrame({'date': dates, 'value': np.sin(np.arange(len(dates)) / 20) * .02 + (year - end) * .01})
    return {'series': series, 'warnings': []}


def main():
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    with ExitStack() as stack, sync_playwright() as playwright:
        stack.enter_context(patch.object(seac, 'history', side_effect=fixture_history))
        stack.enter_context(patch.object(seac, 'OfficialExpiryLookup', FixtureExpiry))
        stack.enter_context(patch.object(seac, 'database_signature', return_value=(1,)))
        stack.enter_context(patch.object(seac, 'daily_minute_bars', return_value=(pd.DataFrame(), 'Synthetic quotes only.')))
        stack.enter_context(patch.object(seac, 'fetch_live_quote', return_value=None))
        browser = playwright.chromium.launch(channel='msedge', headless=True)
        server = make_server('127.0.0.1', 0, app.server, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            page = browser.new_page(viewport={'width': 1440, 'height': 1000})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(f'http://127.0.0.1:{server.server_port}', wait_until='networkidle')
            assert page.locator('[id^="seac-score-"]').count() == 0
            assert page.locator('#seac-window').is_visible()
            page.locator('.seac-month-value').first.click()
            page.locator('#seac-structure').click()
            page.get_by_role('option', name='Spread', exact=True).click()
            page.locator('#seac-leg-count').fill('1')
            page.locator('#seac-close-month').click()
            page.wait_for_function("document.querySelector('#seac-expression').textContent.includes('-')", timeout=10_000)
            page.locator('#seac-window').fill('15')
            page.locator('#seac-plot').click()
            page.wait_for_function("document.querySelector('#seac-status').textContent.includes('Today −15 to +15 weekdays')")
            page.wait_for_function("document.querySelector('#seac-chart .js-plotly-plot')._seacVisibilityControls")
            state = page.evaluate("""() => {
                const g=document.querySelector('#seac-chart .js-plotly-plot');
                return {range:g.layout.xaxis.range, traces:g.data.map(t=>({name:t.name, visible:t.visible}))};
            }""")
            assert state['range'][1] - state['range'][0] == 30, state
            for trace in state['traces']:
                if trace['name'] == 'Other years rolling mean' or trace['name'].startswith(('Rolling historical', 'Held-out')) or ' SD' in trace['name']:
                    assert trace['visible'] == 'legendonly', trace
                elif trace['name'].isdigit() or trace['name'].endswith(' SEAC'):
                    assert trace['visible'] is not False and trace['visible'] != 'legendonly', trace
            # Apply a different radius and verify the same field moves both limits.
            page.locator('#seac-window').fill('30')
            page.locator('#seac-plot').click()
            page.wait_for_function("document.querySelector('#seac-status').textContent.includes('Today −30 to +30 weekdays')")
            page.wait_for_function("(() => {const r=document.querySelector('#seac-chart .js-plotly-plot').layout.xaxis.range; return r[1]-r[0]===60;})()")
            raw = page.evaluate("""() => document.querySelector('#seac-chart .js-plotly-plot')._fullData
                .filter(t=>t.name.match(/^\\d{4}( SEAC)?$/)).map(t=>({name:t.name,x:Array.from(t.x),y:Array.from(t.y)}))""")
            page.get_by_text('Zero base', exact=True).click()
            page.wait_for_function("document.querySelector('#seac-chart .js-plotly-plot').layout.meta.zeroReference")
            page.wait_for_function("document.querySelector('#seac-chart .js-plotly-plot')._zeroReferenceBound")
            def check_rebased():
                state = page.evaluate("""() => {
                    const g=document.querySelector('#seac-chart .js-plotly-plot');
                    const ref=g.layout.meta.zeroReference;
                    return {ref,traces:g._fullData.filter(t=>t.name.match(/^\\d{4}( SEAC)?$/))
                        .map(t=>({name:t.name,x:Array.from(t.x),y:Array.from(t.y)})),
                        pixel:g.getBoundingClientRect().left+g._fullLayout.xaxis._offset+g._fullLayout.xaxis.l2p(ref.x),
                        y:g.getBoundingClientRect().top+g._fullLayout.yaxis._offset+g._fullLayout.yaxis._length/2};
                }""")
                for before in raw:
                    after = next(trace for trace in state['traces'] if trace['name'] == before['name'])
                    index = min(range(len(before['x'])), key=lambda i: (abs(before['x'][i]-state['ref']['x']), before['x'][i]))
                    baseline = before['y'][index]
                    assert all(abs(a-(b-baseline)) < 1e-9 for a,b in zip(after['y'],before['y'])), before['name']
                return state
            state = check_rebased()
            old = state['ref']['x']
            page.mouse.move(state['pixel'], state['y'])
            page.mouse.wheel(0, -100)
            page.wait_for_function("x=>document.querySelector('#seac-chart .js-plotly-plot').layout.meta.zeroReference.x===x", arg=old+1)
            state = check_rebased()
            # Drag the actual reference line with the mouse.
            target = page.evaluate("""x=>{
                const g=document.querySelector('#seac-chart .js-plotly-plot');
                return g.getBoundingClientRect().left+g._fullLayout.xaxis._offset+g._fullLayout.xaxis.l2p(x);
            }""", old-3)
            page.mouse.move(state['pixel'], state['y'])
            page.mouse.down()
            page.mouse.move(target, state['y'], steps=12)
            page.mouse.up()
            page.wait_for_function("x=>document.querySelector('#seac-chart .js-plotly-plot').layout.meta.zeroReference.x===x", arg=old-3)
            check_rebased()
            page.get_by_text('Zero base', exact=True).click()
            page.wait_for_function("!document.querySelector('#seac-chart .js-plotly-plot').layout.meta.zeroReference")
            restored = page.evaluate("""() => document.querySelector('#seac-chart .js-plotly-plot')._fullData
                .filter(t=>t.name.match(/^\\d{4}( SEAC)?$/)).map(t=>({name:t.name,x:Array.from(t.x),y:Array.from(t.y)}))""")
            assert restored == raw
            page.locator('.contract-month-value').first.scroll_into_view_if_needed()
            page.locator('.contract-month-value').first.drag_to(page.locator('.contract-month-value').nth(1))
            page.wait_for_function("document.querySelectorAll('.contract-month-value')[0].textContent === '0' && document.querySelectorAll('.contract-month-value')[1].textContent === '1 Spread'")
            assert page.locator('.contract-month-value').first.inner_text() == '0'
            assert page.locator('.contract-month-value').nth(1).inner_text() == '1 Spread'
            page.screenshot(path='data/seac_dashboard_preview.png', full_page=True)
            assert not errors, errors
            print('PASS: weekday windows, zero-reference scroll/drag rebasing and raw-price restoration; no browser errors.')
        except Exception:
            print('Selector diagnostics:', ascii((page.locator('#seac-expression').inner_text(),
                  page.locator('#seac-editor-error').inner_text(), page.locator('#seac-status').inner_text())))
            page.screenshot(path='data/seac_selector_failure.png', full_page=True)
            raise
        finally:
            browser.close()
            server.shutdown()
            thread.join(timeout=5)


if __name__ == '__main__':
    main()
