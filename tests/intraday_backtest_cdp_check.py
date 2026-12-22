"""Local Edge/CDP check for the clean price plot and retained trade settings."""
from contextlib import ExitStack
import json
import logging
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time
from urllib.request import urlopen

import pandas as pd
import websocket
from werkzeug.serving import make_server
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import intraday_dashboard as dashboard


def main():
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    history_calls = []
    def backtest_histories(plan, config, *args, **kwargs):
        history_calls.append(config.round_trip_cost_ticks)
        if len(history_calls) == 1:
            # Keep the first run loading while the user changes settings and reruns.
            pause = Event()
            for _ in range(100):
                pause.wait(.05)
                kwargs['cancel_check']()
        index = pd.date_range(config.start_date, pd.Timestamp(config.end_date) + pd.Timedelta(days=1), freq='min', tz='UTC')
        history = pd.Series([70 + (i % 60) * .01 for i in range(len(index))], index=index)
        structures = list(plan['structure'].unique())
        coverage = pd.DataFrame([dict(structure=s, rows=len(history), status='ok', message='') for s in structures])
        return {s: history for s in structures}, coverage
    with ExitStack() as stack:
        stack.enter_context(patch('dashboard_components.contract_selector.contract_months', return_value=['F27', 'G27', 'H27']))
        stack.enter_context(patch.object(dashboard, 'load_histories', side_effect=backtest_histories))
        server = make_server('127.0.0.1', 0, dashboard.app.server, threaded=True)
        Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        profile = stack.enter_context(tempfile.TemporaryDirectory(prefix='intraday-browser-', ignore_cleanup_errors=True))
        process = subprocess.Popen([
            r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
            '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check', '--window-size=1440,1100',
            f'--remote-debugging-port={port}', '--remote-allow-origins=*', f'--user-data-dir={profile}',
            f'http://127.0.0.1:{server.server_port}',
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        def stop():
            process.terminate()
            try: process.wait(timeout=5)
            except subprocess.TimeoutExpired: process.kill()
        stack.callback(stop)
        deadline = time.monotonic() + 20
        while True:
            try:
                pages = json.load(urlopen(f'http://127.0.0.1:{port}/json/list', timeout=1))
                page = next(p for p in pages if p['type'] == 'page' and f':{server.server_port}' in p['url'])
                break
            except Exception:
                if time.monotonic() > deadline: raise
                time.sleep(.1)
        ws = websocket.create_connection(page['webSocketDebuggerUrl'], timeout=15, suppress_origin=True)
        stack.callback(ws.close)
        serial = 0
        exceptions = []
        def send(method, params=None):
            nonlocal serial
            serial += 1
            ws.send(json.dumps({'id': serial, 'method': method, 'params': params or {}}))
            while True:
                result = json.loads(ws.recv())
                if result.get('method') == 'Runtime.exceptionThrown':
                    exceptions.append(result['params'])
                if result.get('id') == serial:
                    if 'error' in result: raise AssertionError(result['error'])
                    return result.get('result', {})
        def evaluate(expression):
            result = send('Runtime.evaluate', {'expression': expression, 'returnByValue': True, 'awaitPromise': True})
            if 'exceptionDetails' in result: raise AssertionError(result['exceptionDetails'])
            return result.get('result', {}).get('value')
        def close_browser():
            try: send('Browser.close')
            except Exception: pass
        stack.callback(close_browser)
        def wait(expression, timeout=15):
            until = time.monotonic() + timeout
            while not evaluate(expression):
                if time.monotonic() > until:
                    print('PAGE DEBUG', ascii(evaluate('document.body.innerText.slice(0,2000)')), exceptions, flush=True)
                    raise AssertionError('Timed out: ' + expression)
                time.sleep(.1)
        send('Runtime.enable')
        wait("document.querySelectorAll('.contract-month-value').length > 0")
        wait("document.querySelectorAll('.bt-contract-tile').length === 72")
        assert evaluate("document.getElementById('bt-fronts') === null")
        evaluate("document.querySelector('.bt-contract-tile[aria-label=\"Select CO Jun 2027 spread\"]').click()")
        wait("document.querySelector('#bt-contract-summary summary')?.textContent === '19 contracts selected'")
        assert evaluate("document.querySelectorAll('.dash-graph').length") == 3
        assert evaluate("document.getElementById('intraday-adaptive-chart') === null")
        assert evaluate("document.getElementById('bound-visible') === null")
        assert evaluate("document.getElementById('peak-spacing-minutes') === null")
        evaluate("document.querySelector('.contract-month-value').click()")
        def change_number(element_id, value):
            evaluate(f"document.getElementById('{element_id}').focus(); document.getElementById('{element_id}').select()")
            send('Input.insertText', {'text': str(value)})
            send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Tab', 'code': 'Tab', 'windowsVirtualKeyCode': 9})
            send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Tab', 'code': 'Tab', 'windowsVirtualKeyCode': 9})
        for removed in ['intraday-candle-chart','intraday-candle-timeframe','intraday-candle-mean-lookback','intraday-days']:
            assert evaluate(f"document.getElementById('{removed}') === null")
        print('PASS: standalone price plot and its controls removed; backtest graphs retained')
        assert evaluate("document.querySelector('#backtest-cost-ticks').value") == '0'
        for removed in ['backtest-trade-side','bt-rule','bt-signal','bt-signal-min']:
            assert evaluate(f"document.getElementById('{removed}') === null")
        change_number('backtest-cost-ticks', 2)
        change_number('bt-scan-step', 240)
        wait("document.getElementById('bt-scan-step').value === '240'")
        for removed in ['bt-scan-preview','bt-roll','bt-tolerance','bt-flat','bt-split','bt-min-trades','bt-period']:
            assert evaluate(f"document.getElementById('{removed}') === null")
        assert evaluate("document.getElementById('bt-times') === null")
        evaluate("document.getElementById('bt-run').scrollIntoView({block:'center'}); document.getElementById('bt-run').click()")
        wait("document.getElementById('bt-status').textContent.includes('Scanning')")
        assert not evaluate("document.getElementById('bt-run').disabled")
        change_number('backtest-cost-ticks', 3)
        evaluate("document.getElementById('bt-run').click()")
        wait("document.getElementById('bt-status').textContent.startsWith('Done')", timeout=30)
        assert history_calls == [2., 3.], history_calls
        assert any(job['status'] == 'cancelled' for job in dashboard.BACKTEST_JOBS.values())
        assert all(job['config'].round_trip_cost_ticks == 3 for job in dashboard.BACKTEST_JOBS.values() if job['status'] == 'done')
        assert not evaluate("document.getElementById('bt-run').disabled")
        print('PASS: rerun cancels the loading job, starts the latest settings and keeps Run enabled')
        wait("document.querySelector('#bt-equity .js-plotly-plot')?.data.length === 2")
        assert evaluate("document.getElementById('bt-results').style.display") != 'none'
        assert evaluate("document.getElementById('bt-side-summary') === null")
        assert evaluate("document.getElementById('backtest-download-button') === null")
        assert evaluate("document.getElementById('bt-run').closest('.research-controls') !== null")
        assert evaluate("document.querySelectorAll('#bt-table tbody tr').length") > 1
        assert evaluate("document.getElementById('bt-table').textContent.includes('Time rank')")
        assert evaluate("!document.getElementById('bt-table').textContent.includes('\u2192')")
        evaluate("document.getElementById('bt-result-view').click()")
        wait("Array.from(document.querySelectorAll('[role=option]')).some(e=>e.textContent.trim()==='Best trades')")
        evaluate("Array.from(document.querySelectorAll('[role=option]')).find(e=>e.textContent.trim()==='Best trades').click()")
        wait("!document.getElementById('bt-table').textContent.includes('Time rank')")
        assert evaluate("Array.from(document.querySelectorAll('#bt-table td[data-dash-column=win_rate]')).every(e=>Number(e.textContent)>=65)")
        assert evaluate("Array.from(document.querySelectorAll('#bt-table td[data-dash-column=net_usd]')).every(e=>Number(e.textContent)>0)")
        assert evaluate("document.querySelectorAll('#bt-table td[data-dash-column=profit_factor]').length > 0")
        assert evaluate("Array.from(document.querySelectorAll('#bt-table td[data-dash-column=profit_factor]')).every(e=>e.textContent.includes('\u221e')||Number(e.textContent)>1.5)")
        assert evaluate("document.querySelector('#bt-heatmap .js-plotly-plot').data.length") == 2
        replay = "document.querySelector('#bt-trade-chart .js-plotly-plot')"
        wait(f"{replay}?.data.some(t => t.name === 'Exit')")
        assert evaluate(f"{replay}.data[0].x.every(x=>x!==null)")
        assert evaluate(f"{replay}.data[0].y.length === {replay}.layout.meta.source_count")
        previous_id = evaluate(f"{replay}.layout.meta.strategy_id")
        evaluate("document.querySelectorAll('#bt-table input[type=radio]')[1].closest('tr').querySelector('td.dash-cell').click()")
        wait(f"{replay}.layout.meta.strategy_id !== '{previous_id}'")
        assert evaluate(f"{replay}.data.some(t => t.name.endsWith('entry'))")
        assert evaluate(f"{replay}.data.find(t => t.name === 'Exit').customdata[0].includes('Entry:')")
        evaluate("document.getElementById('bt-trade').click()")
        wait("Array.from(document.querySelectorAll('[role=option]')).some(e=>e.textContent.includes('net $'))")
        evaluate("Array.from(document.querySelectorAll('[role=option]')).find(e=>e.textContent.includes('net $')).click()")
        wait(f"{replay}.layout.meta.trade_count === 1")
        assert evaluate(f"{replay}.data.find(t=>t.name==='Exit').x.length") == 1
        time.sleep(.5)
        evaluate("document.getElementById('bt-trade-chart').scrollIntoView({block:'center'})")
        point = evaluate(f"(()=>{{const p={replay},t=p.data.find(t=>t.name==='Exit'),r=p.getBoundingClientRect(),l=p._fullLayout;return {{x:r.left+l.xaxis._offset+l.xaxis.l2p(t.x[0]),y:r.top+l.yaxis._offset+l.yaxis.l2p(t.y[0])}}}})()")
        send('Input.dispatchMouseEvent', {'type': 'mouseMoved', **point})
        time.sleep(.3)
        if not evaluate("document.querySelector('#bt-trade-chart .hoverlayer')?.textContent.includes('Entry:')"):
            print('HOVER DEBUG', point, ascii(evaluate("document.querySelector('#bt-trade-chart .hoverlayer')?.textContent")), evaluate(f"{replay}._hoverdata?.map(d=>[d.curveNumber,d.pointNumber])"))
        wait("document.querySelector('#bt-trade-chart .hoverlayer')?.textContent.includes('Entry:')")
        assert evaluate("document.querySelector('#bt-trade-chart .hoverlayer').textContent.includes('Net:')")
        print('PASS: clicking a result cell updates trade replay; single-trade zoom shows entries, exits and hover details')
        # Change preferences, restart the HTTP service and regenerate date defaults.
        change_number('bt-holds', '45, 90')
        change_number('bt-tp', '7')
        change_number('bt-sl', '9')
        saved_dates = evaluate("Array.from(document.querySelectorAll('#bt-dates input')).map(e=>e.value)")
        evaluate("document.getElementById('alerts-product').click()")
        wait("Array.from(document.querySelectorAll('[role=option]')).some(e=>e.textContent.trim()==='CO')")
        evaluate("Array.from(document.querySelectorAll('[role=option]')).find(e=>e.textContent.trim()==='CO').click()")
        wait("document.getElementById('alerts-expression').textContent === 'No contract selected'")
        evaluate("document.querySelector('.contract-month-value').click()")
        wait("document.getElementById('alerts-expression').textContent.startsWith('CO ')")
        change_number('intraday-builder-count', 3)
        wait("document.getElementById('alerts-expression').textContent.includes('3*F27')")
        saved_contract = evaluate("document.getElementById('alerts-expression').textContent")
        original_backtest_layout = dashboard.backtest_layout
        def different_date_defaults():
            panel = original_backtest_layout()
            def visit(component):
                if isinstance(component, (tuple, list)):
                    for child in component: visit(child)
                elif hasattr(component, '_prop_names'):
                    if getattr(component, 'id', None) == 'bt-dates':
                        component.start_date = '2001-01-01'
                        component.end_date = '2001-01-02'
                    visit(getattr(component, 'children', None))
            visit(panel)
            return panel
        service_port = server.server_port
        server.shutdown()
        server.server_close()
        server = make_server('127.0.0.1', service_port, dashboard.app.server, threaded=True)
        Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        with dashboard.BACKTEST_LOCK:
            dashboard.BACKTEST_JOBS.clear()
        with patch.object(dashboard, 'backtest_layout', side_effect=different_date_defaults):
            send('Page.reload', {'ignoreCache': True})
            wait("document.getElementById('bt-status')?.textContent === 'Choose settings, then run.'")
            wait("document.getElementById('backtest-cost-ticks')?.value === '3'")
            wait(f"document.getElementById('alerts-expression')?.textContent === {json.dumps(saved_contract)}")
            for id, value in [('bt-holds','45, 90'),('bt-tp','7'),('bt-sl','9'),('bt-scan-step','240')]:
                assert evaluate(f"document.getElementById('{id}').value") == value, id
            assert evaluate("Array.from(document.querySelectorAll('#bt-dates input')).map(e=>e.value)") == saved_dates
            assert evaluate("document.getElementById('intraday-builder-count').value") == '3'
            wait("document.querySelector('#bt-contract-summary summary')?.textContent === '19 contracts selected'")
            assert evaluate("document.querySelector('.bt-contract-tile[aria-label=\"Select CO Jun 2027 spread\"]').classList.contains('selected')")
            assert evaluate("document.getElementById('bt-results').style.display") == 'none'
        print('PASS: settings, dates and contract survive server restart and refresh; changed daily defaults preserve saved dates')
        evaluate("document.getElementById('intraday-builder-clear').click()")
        wait("document.getElementById('alerts-expression').textContent === 'No contract selected'")
        assert not exceptions, exceptions
        print('PASS: custom contract selection, replay and backtest controls remain functional')
        send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': False})
        time.sleep(.5)
        if not evaluate('document.documentElement.scrollWidth <= innerWidth'):
            print('Overflow elements:', evaluate("Array.from(document.querySelectorAll('body *')).filter(e=>e.getBoundingClientRect().right>innerWidth+1).slice(0,12).map(e=>[e.tagName,e.id,e.className,e.getBoundingClientRect().width])"))
            print('Dropdown ancestors:', evaluate("(()=>{let e=document.querySelector('.dash-dropdown-value-item');let a=[];for(let i=0;e&&i<8;i++,e=e.parentElement)a.push([e.tagName,e.id,e.className,getComputedStyle(e).display,getComputedStyle(e).overflowX,e.getBoundingClientRect().width,e.scrollWidth]);return a})()"))
            print('Page width:', evaluate('[innerWidth,document.documentElement.scrollWidth]'))
            print('Unclipped overflow:', evaluate("Array.from(document.querySelectorAll('body *')).filter(e=>{let r=e.getBoundingClientRect();if(r.right<=innerWidth+1)return false;for(let p=e.parentElement;p;p=p.parentElement)if(['auto','hidden','scroll','clip'].includes(getComputedStyle(p).overflowX))return false;return true}).slice(0,20).map(e=>[e.tagName,e.id,typeof e.className==='string'?e.className:'svg',e.getBoundingClientRect().right,e.outerHTML.slice(0,250)])"))
        assert evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Mobile overflow'
        print('PASS: narrow viewport fits without horizontal page overflow')


if __name__ == '__main__':
    main()
