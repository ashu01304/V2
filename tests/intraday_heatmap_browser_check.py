"""Opt-in browser check; all prices are explicit synthetic fixtures."""
from contextlib import ExitStack
import logging
from pathlib import Path
import sys
from time import perf_counter
from threading import Thread
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

import intraday_dashboard as dashboard
from dashboard_components import intraday_heatmap as heatmap, minute_charts as charts


def fixture(base):
    frames = []
    for i, day in enumerate(pd.bdate_range('2026-11-09', periods=15)):
        index = pd.date_range(day.tz_localize('Europe/London'), periods=1440//base, freq=f'{base}min').tz_convert('UTC')
        price = np.round(-.7 + .03*np.sin(np.arange(len(index))/3+i), 2)
        buy = 10+np.arange(len(index))%11
        frames.append(pd.DataFrame(dict(open=price, high=price+.01, low=price-.01, close=price+.01,
            buy_volume=buy, sell_volume=18., volume=buy+18), index=index))
    return pd.concat(frames)


def main():
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    stored = fixture(1).drop(columns=['volume', 'buy_volume', 'sell_volume'])
    # A sparse window must still show its available price movement.
    last_day = stored.index[-1].normalize()
    stored = stored.drop(stored.loc[last_day:last_day+pd.Timedelta(minutes=29)].index[1:-1])
    with ExitStack() as stack, sync_playwright() as p:
        stack.enter_context(patch('dashboard_components.contract_selector.contract_months', return_value=['F27', 'G27', 'H27']))
        stack.enter_context(patch.object(charts, 'load_candles', return_value=stored.iloc[::15]))
        stack.enter_context(patch.object(charts, 'load_session_minutes', return_value=stored.rename(columns={'close': 'price'})[['price']]))
        stack.enter_context(patch.object(charts, 'database_signature', return_value=['fixture']))
        stack.enter_context(patch.object(charts, 'fetch_live_quote', return_value=None))
        stored_load = stack.enter_context(patch.object(heatmap, 'load_stored', return_value=(stored,
            dict(base_minutes=1, source='Stored prices · synthetic browser fixture', notes=[]))))
        server = make_server('127.0.0.1', 0, dashboard.app.server, threaded=True)
        Thread(target=server.serve_forever, daemon=True).start()
        browser = p.chromium.launch(channel='msedge', headless=True)
        try:
            page = browser.new_page(viewport={'width': 1440, 'height': 1000})
            page.set_default_timeout(10000)
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(f'http://127.0.0.1:{server.server_port}', wait_until='networkidle')
            page.evaluate("window.dash_clientside.intraday_heatmap.londonNow = () => ({date:'2026-11-30',weekday:'Mon',minutes:602,label:'10:02'})")
            print('Loaded dashboard', flush=True)
            page.locator('.month-value').first.click()
            page.wait_for_function("document.querySelector('#alerts-expression').textContent.includes('-')")
            page.get_by_text('Date heatmap', exact=True).click()
            for removed in ('dates', 'start', 'end', 'timezone', 'rows', 'source', 'instrument', 'mode', 'days', 'scale'):
                assert page.locator(f'#heatmap-{removed}').count() == 0
            assert page.locator('#intraday-days').input_value() == '12'
            assert page.locator('#heatmap-load').count() == 0
            stored_load.assert_not_called()
            page.locator('#intraday-days').fill('30')
            page.locator('#intraday-days').press('Tab')
            page.get_by_text('Time window', exact=True).click(button='middle')
            try:
                page.wait_for_selector('.calendar-heatmap tbody tr')
            except Exception:
                print('Load diagnostics:', errors, 'stored calls', stored_load.call_count, 'status', page.locator('#heatmap-status').inner_text(), flush=True)
                raise
            assert page.locator('.calendar-heatmap tbody tr').count() == 15
            assert page.locator('.calendar-heatmap thead th').count() == 49
            assert page.locator('#heatmap-bias-days').input_value() == '10'
            page.wait_for_selector('.bias-table tbody tr')
            assert page.locator('.bias-table tbody tr').count() == 12
            for tf in (5,15,30,60):
                assert page.locator(f'.bias-table tbody tr[data-timeframe="{tf}"]').count() == 3
            page.wait_for_selector('.next-window-table tbody tr')
            next_rows = page.locator('.next-window-table tbody tr')
            assert 1 <= next_rows.count() <= 4
            for index in range(next_rows.count()):
                upcoming = next_rows.nth(index)
                tf = int(upcoming.get_attribute('data-timeframe'))
                assert int(upcoming.get_attribute('data-window-start')) == (602//tf+1)*tf
                valid, used = map(int, upcoming.locator('td').last.inner_text().split('/'))
                assert valid >= 5
                assert upcoming.locator('td').nth(2).inner_text() in ('Long bias','Short bias')
            next_rows.first.click()
            assert page.locator('.heatmap-window-selected').count() > 0
            assert next_rows.first.get_attribute('aria-selected') == 'true'
            next_rows.first.click()
            calls = stored_load.call_count
            page.evaluate("window.dash_clientside.intraday_heatmap.londonNow = () => ({date:'2026-11-30',weekday:'Mon',minutes:609,label:'10:09'}); window.dash_clientside.set_props('heatmap-clock', {n_intervals:1})")
            page.wait_for_function("document.querySelector('#heatmap-next-table h4').textContent.includes('10:09')")
            for index in range(next_rows.count()):
                upcoming = next_rows.nth(index)
                tf = int(upcoming.get_attribute('data-timeframe'))
                assert int(upcoming.get_attribute('data-window-start')) == (609//tf+1)*tf
            assert stored_load.call_count == calls
            page.evaluate("window.dash_clientside.intraday_heatmap.londonNow = () => ({date:'2026-12-01',weekday:'Tue',minutes:609,label:'10:09'}); window.dash_clientside.set_props('heatmap-clock', {n_intervals:2})")
            page.wait_for_function("document.querySelector('#heatmap-next-table').textContent.includes('refresh history for today')")
            assert page.locator('.next-window-table tbody tr').count() == 0
            page.evaluate("window.dash_clientside.intraday_heatmap.londonNow = () => ({date:'2026-11-30',weekday:'Mon',minutes:609,label:'10:09'}); window.dash_clientside.set_props('heatmap-clock', {n_intervals:3})")
            page.wait_for_selector('.next-window-table tbody tr')
            valid, chosen = map(int, page.locator('.bias-table tbody tr').first.locator('td').last.inner_text().split('/'))
            assert 5 <= valid <= chosen <= 10
            chosen = int(page.locator('.bias-table tbody tr').first.locator('td').nth(5).inner_text())
            start = int(page.locator('.bias-table tbody tr').first.get_attribute('data-window-start'))
            timeframe = int(page.locator('.bias-table tbody tr').first.get_attribute('data-timeframe'))
            columns = int(page.locator('.bias-table tbody tr').first.get_attribute('data-columns'))
            assert timeframe in (5,15,30,60) and columns in (1,3)
            assert page.locator('#heatmap-bias-size').count() == 0
            dates = sorted(set(stored.index.date), reverse=True)[:chosen]
            weighted, denominator = 0., 0.
            for rank, day in enumerate(dates):
                daily = stored[stored.index.date == day]
                moves = []
                for slot in range(start, start+timeframe*columns, timeframe):
                    clocks = daily.index.hour*60+daily.index.minute
                    values = daily[(clocks >= slot) & (clocks < slot+timeframe)]
                    moves.append(round((values.close.iloc[-1]-values.open.iloc[0])/.01, 8))
                weighted += sum(moves)*(chosen-rank)
                denominator += chosen-rank
            score = weighted/denominator
            expected = f'{score:+.4g}' if score else '0'
            assert page.locator('.bias-table tbody tr').first.locator('td').nth(1).inner_text() == expected
            assert page.locator('.calendar-heatmap thead th').nth(1).inner_text().replace('\n', '') == '00:00–00:30'
            assert page.locator('.calendar-heatmap thead th').last.inner_text().replace('\n', '') == '23:30–24:00'
            assert 'tick' not in page.locator('.calendar-heatmap tbody td').all_text_contents()[0]
            assert page.locator('.calendar-heatmap tbody tr').first.locator('td').first.inner_text() != 'N/A tick'
            assert page.locator('.calendar-heatmap tbody tr').first.locator('td').first.inner_text().endswith('*')
            assert '2/30 source bars' in page.locator('.calendar-heatmap tbody tr').first.locator('td').first.get_attribute('title')
            assert page.locator('.calendar-heatmap tbody tr').first.locator('td').last.inner_text() != 'N/A tick'
            assert 'Net ' not in page.locator('.calendar-heatmap').inner_text()
            assert 'NF ' not in page.locator('.calendar-heatmap').inner_text()
            assert 'Vol:' not in page.locator('.calendar-heatmap').inner_text()
            assert page.locator('.heatmap-divergence').count() == 0
            stored_load.assert_called_once()
            page.locator('.heatmap-scroll').evaluate('(e) => e.scrollLeft=e.scrollWidth')
            late = page.locator('.bias-table tbody tr').nth(0)
            late.click()
            assert late.get_attribute('aria-selected') == 'true'
            left = int(late.get_attribute('data-window-start'))
            right = int(late.get_attribute('data-window-end'))
            marked = (right+29)//30-left//30
            assert page.locator('.calendar-heatmap thead .heatmap-window-selected').count() == marked
            assert page.locator('.calendar-heatmap tbody .heatmap-window-selected').count() == 15*marked
            assert page.locator('.calendar-heatmap thead .heatmap-window-selected').first.get_attribute('data-window-start') == str(left//30*30)
            assert page.locator('.calendar-heatmap thead .heatmap-window-selected').first.evaluate('(e) => e.getBoundingClientRect().left >= e.closest(".heatmap-scroll").getBoundingClientRect().left+105')
            other = page.locator('.bias-table tbody tr').nth(1)
            other.press('Enter')
            assert late.get_attribute('aria-selected') == 'false'
            assert other.get_attribute('aria-selected') == 'true'
            other.press('Enter')
            assert page.locator('.heatmap-window-selected').count() == 0
            page.locator('.bias-table tbody tr').first.press('Enter')
            stored_load.assert_called_once()
            assert page.locator('#heatmap-status').inner_text() == ''
            assert page.locator('#intraday-heatmap-panel .research-explanation').count() == 0
            handles = page.locator('#heatmap-time-range').get_by_role('slider')
            handles.nth(0).press('ArrowRight')
            handles.nth(1).press('ArrowLeft')
            page.wait_for_function("document.querySelectorAll('.calendar-heatmap thead th').length === 47")
            assert page.locator('#heatmap-time-label').inner_text() == '00:30\u201323:30'
            opposite = [1410,1440] if int(page.locator('.bias-table tbody tr').first.get_attribute('data-window-start')) < 720 else [0,30]
            page.evaluate("value => window.dash_clientside.set_props('heatmap-time-range', {value})", opposite)
            page.wait_for_function("document.querySelectorAll('.heatmap-window-selected').length === 0")
            stored_load.assert_called_once()
            handles.nth(0).press('Home')
            handles.nth(1).press('End')
            page.wait_for_function("document.querySelectorAll('.calendar-heatmap thead th').length === 49")
            assert str(stored_load.call_args.args[1]) == '2026-11-01 00:00:00+00:00'
            assert str(stored_load.call_args.args[2]) == '2026-12-01 00:00:00+00:00'
            assert 'CL F27-G27' in page.locator('.calendar-heatmap h3').inner_text()
            assert page.locator('#heatmap-export').count() == 0
            assert page.locator('#heatmap-download').count() == 0
            page.locator('.calendar-heatmap').scroll_into_view_if_needed()
            page.locator('.heatmap-scroll').evaluate('(e) => {e.scrollLeft=500; e.scrollTop=180;}')
            page.wait_for_timeout(100)
            assert page.locator('.heatmap-scroll').evaluate('(e) => e.scrollLeft === Math.min(500, e.scrollWidth-e.clientWidth) && e.scrollLeft > 0')
            page.set_viewport_size({'width': 390, 'height': 844})
            page.wait_for_timeout(100)
            overflow = page.evaluate("""() => ({width: innerWidth, scroll: document.documentElement.scrollWidth,
                elements: [...document.querySelectorAll('body *')].filter(e => e.getBoundingClientRect().right > innerWidth+2 &&
                !e.closest('.heatmap-scroll')).slice(0,15).map(e=>[e.tagName,e.id,e.className,e.getBoundingClientRect().right])})""")
            assert overflow['scroll'] <= overflow['width']+2, f'Page overflows on mobile: {overflow}'
            page.set_viewport_size({'width': 1440, 'height': 1000})
            calls = stored_load.call_count
            started = perf_counter()
            page.locator('#heatmap-interval').click()
            page.get_by_role('option', name='5 minutes', exact=True).click()
            page.wait_for_function("document.querySelectorAll('.calendar-heatmap thead th').length === 289")
            assert stored_load.call_count == calls
            assert page.locator('#heatmap-time-range').get_by_role('slider').nth(0).get_attribute('aria-valuenow') == '0'
            assert page.locator('.calendar-heatmap tbody td').count() == 15*288
            print(f'Cached timeframe switch: {perf_counter()-started:.2f}s (4,320 cells, no database read).')
            for label, count in [('15 minutes',97),('1 hour',25),('30 minutes',49),('5 minutes',289)]:
                page.locator('#heatmap-interval').click()
                page.get_by_role('option', name=label, exact=True).click()
                page.wait_for_function(f"document.querySelectorAll('.calendar-heatmap thead th').length === {count}")
                assert stored_load.call_count == calls
            calls = stored_load.call_count
            handles.nth(0).press('ArrowRight')
            handles.nth(1).press('ArrowLeft')
            page.wait_for_function("document.querySelectorAll('.calendar-heatmap thead th').length === 287")
            assert page.locator('#heatmap-time-label').inner_text() == '00:05\u201323:55'
            assert stored_load.call_count == calls
            page.get_by_text('Price charts', exact=True).click()
            page.locator('#intraday-price-charts').wait_for(state='visible')
            page.locator('#intraday-heatmap-panel').wait_for(state='hidden')
            page.get_by_text('Date heatmap', exact=True).click()
            page.locator('#intraday-days').fill('7')
            page.locator('#intraday-days').press('Tab')
            page.wait_for_function("!document.querySelector('.calendar-heatmap')")
            page.get_by_text('Time window', exact=True).click(button='middle')
            page.wait_for_selector('.calendar-heatmap tbody tr')
            assert page.locator('.calendar-heatmap tbody tr').count() == 4
            valid, chosen = map(int, page.locator('.bias-table tbody tr').first.locator('td').last.inner_text().split('/'))
            assert 5 <= valid <= chosen <= 10
            assert str(stored_load.call_args.args[1]) == '2026-11-07 00:00:00+00:00'
            assert '2026-11-24 to 2026-11-30' in page.locator('.calendar-heatmap h3').inner_text()
            calls = stored_load.call_count
            page.locator('.calendar-heatmap tbody td').first.click(button='middle')
            page.wait_for_function("document.querySelector('#intraday-heatmap-panel').getAttribute('aria-busy') === 'false'")
            assert stored_load.call_count == calls+1
            calls = stored_load.call_count
            page.locator('.bias-table tbody tr').first.click()
            chosen_row = page.locator('.bias-table tbody tr').first
            span = int(chosen_row.get_attribute('data-window-end'))-int(chosen_row.get_attribute('data-window-start'))
            assert page.locator('.calendar-heatmap thead .heatmap-window-selected').count() == span//5
            assert page.locator('.calendar-heatmap tbody .heatmap-window-selected').count() == 4*(span//5)
            assert stored_load.call_count == calls
            page.locator('#heatmap-bias-days').fill('3')
            page.locator('#heatmap-bias-days').press('Tab')
            page.wait_for_function("Number(document.querySelector('.bias-table tbody td:nth-child(6)').textContent) <= 3 && document.querySelector('#intraday-heatmap-panel').getAttribute('aria-busy') === 'false'")
            valid, chosen = map(int, page.locator('.bias-table tbody tr').first.locator('td').last.inner_text().split('/'))
            assert 2 <= valid <= chosen <= 3
            assert stored_load.call_count == calls+1
            assert not errors, errors
            print('PASS: cached heatmaps, weighted bias, next-slot direction/clock updates, stale-history gating, clickable highlights, range filtering, refresh and mobile.')
        finally:
            browser.close()
            server.shutdown()


if __name__ == '__main__':
    main()
