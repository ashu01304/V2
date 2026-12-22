"""Headless Edge check for the optional 8060 four-chart section."""
from contextlib import ExitStack
import json
import logging
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from threading import Thread
import time
from unittest.mock import patch
from urllib.request import urlopen
from urllib.parse import urlsplit, parse_qs

import pandas as pd
import plotly.graph_objects as go
import websocket
from werkzeug.serving import make_server

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import seac_experiment as dashboard
from dashboard_components import seac_experiment as seac, related_charts as related, minute_charts as minute


def main():
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    times=pd.date_range('2026-12-15T23:00Z',periods=60,freq='min')
    minutes=pd.DataFrame({'price':[1+i*.001 for i in range(60)]},index=times)
    candles=pd.DataFrame({'open':[1.], 'high':[1.1], 'low':[.9], 'close':[1.05]},index=times[:1])
    simple=go.Figure(go.Scatter(x=[0,1,2],y=[1,1.1,1.2])).update_layout(height=610)
    forward=go.Figure([
        go.Scatter(x=['F27','G27'],y=[.8,1.8],name='Settlement'),
        go.Scatter(x=['F27','G27'],y=[1,2],name='Live',customdata=['F27-G27','G27-H27']),
    ]).update_layout(height=610)
    with ExitStack() as stack:
        fetcher=stack.enter_context(patch.object(seac,'data_fetch'))
        fetcher.start.return_value=('Fetching data…',True)
        fetcher.status.return_value=('Fetching data…',True)
        stack.enter_context(patch.object(seac,'contract_chain',return_value=['F27','G27','H27']))
        stack.enter_context(patch('dashboard_components.contract_selector.contract_months',return_value=['F27','G27','H27']))
        candle_load=stack.enter_context(patch.object(minute,'load_candles',return_value=candles))
        overlay_load=stack.enter_context(patch.object(minute,'load_session_minutes',return_value=minutes))
        stack.enter_context(patch.object(minute,'fetch_live_quote',return_value={}))
        database=stack.enter_context(patch.object(related,'MarketData'))
        curve=stack.enter_context(patch.object(related,'ForwardCurve'))
        rollover=stack.enter_context(patch.object(related,'StrategyRollover'))
        live=stack.enter_context(patch.object(related,'WorkflowLiveClient'))
        live.return_value.quotes.return_value={'F27-G27':{'value':1.5},'G27-H27':{'value':2.5}}
        stack.enter_context(patch.object(related.SeasonalityPlotter,'build_rollover_figure',side_effect=lambda *a,**k:go.Figure(simple)))
        stack.enter_context(patch.object(related.SeasonalityPlotter,'build_forward_curve_figure',side_effect=lambda *a,**k:go.Figure(forward)))
        server=make_server('127.0.0.1',0,dashboard.app.server,threaded=True)
        Thread(target=server.serve_forever,daemon=True).start()
        stack.callback(server.shutdown)
        with socket.socket() as probe:
            probe.bind(('127.0.0.1',0)); port=probe.getsockname()[1]
        profile=stack.enter_context(tempfile.TemporaryDirectory(prefix='seac-related-',ignore_cleanup_errors=True))
        process=subprocess.Popen([r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
            '--headless=new','--disable-gpu','--no-first-run','--no-default-browser-check','--window-size=1440,1100',
            f'--remote-debugging-port={port}','--remote-allow-origins=*',f'--user-data-dir={profile}',
            f'http://127.0.0.1:{server.server_port}'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW)
        def stop():
            process.terminate()
            try:process.wait(timeout=5)
            except subprocess.TimeoutExpired:process.kill()
        stack.callback(stop)
        until=time.monotonic()+20
        while True:
            try:
                pages=json.load(urlopen(f'http://127.0.0.1:{port}/json/list',timeout=1))
                page=next(p for p in pages if p['type']=='page' and f':{server.server_port}' in p['url'])
                break
            except Exception:
                if time.monotonic()>until:raise
                time.sleep(.1)
        ws=websocket.create_connection(page['webSocketDebuggerUrl'],timeout=15,suppress_origin=True)
        stack.callback(ws.close)
        serial=0;exceptions=[]
        def send(method,params=None):
            nonlocal serial
            serial+=1
            ws.send(json.dumps(dict(id=serial,method=method,params=params or {})))
            while True:
                result=json.loads(ws.recv())
                if result.get('method')=='Runtime.exceptionThrown':exceptions.append(result['params'])
                if result.get('id')==serial:
                    if 'error' in result:raise AssertionError(result['error'])
                    return result.get('result',{})
        def evaluate(expression):
            result=send('Runtime.evaluate',dict(expression=expression,returnByValue=True,awaitPromise=True))
            if 'exceptionDetails' in result:raise AssertionError(result['exceptionDetails'])
            return result.get('result',{}).get('value')
        def wait(expression,timeout=15):
            until=time.monotonic()+timeout
            while not evaluate(expression):
                if time.monotonic()>until:
                    print('PAGE DEBUG',ascii(evaluate('document.body.innerText.slice(0,2500)')),exceptions,
                          evaluate('window.relatedResponses'))
                    raise AssertionError(expression)
                time.sleep(.05)
        def key(name,code):
            for event in ['keyDown','keyUp']:
                send('Input.dispatchKeyEvent',dict(type=event,key=name,code=name,windowsVirtualKeyCode=code))
        send('Runtime.enable')
        wait("document.getElementById('seac-related-toggle') !== null")
        fetcher.start.assert_not_called()
        evaluate("document.getElementById('seac-fetch-data').click()")
        wait("document.getElementById('seac-fetch-data').disabled && document.getElementById('seac-fetch-status').textContent.includes('Fetching data')")
        wait("document.querySelectorAll('.contract-month-value').length===3")
        assert evaluate("getComputedStyle(document.getElementById('seac-related-section')).display==='none'")
        candle_load.assert_not_called();overlay_load.assert_not_called()
        database.assert_not_called();curve.assert_not_called();rollover.assert_not_called()
        assert evaluate("typeof window.marketCurveMinuteMarkers.update==='function'")
        evaluate("document.getElementById('seac-related-toggle').click()")
        wait("document.getElementById('seac-related-error').textContent.includes('Select a contract')")
        assert evaluate("getComputedStyle(document.getElementById('seac-related-section')).display==='none'")
        plotted={'product':'CL','rows':[{'F27':{'count':1,'structure':'spread'}}]}
        evaluate("window.dash_clientside.set_props('seac-plot-settings',{data:"+json.dumps(plotted)+"})")
        time.sleep(.15)
        candle_load.assert_not_called();curve.assert_not_called()
        evaluate("document.getElementById('seac-related-toggle').click()")
        graphs=['rollover-chart','forward-curve-chart','popup-candle-chart','popup-overlay-chart']
        for chart in graphs:
            wait("document.querySelector('#"+chart+" .js-plotly-plot')?.data?.length>0")
        assert evaluate("document.querySelector('#popup-candle-chart .js-plotly-plot').data[0].type==='candlestick'")
        assert evaluate("document.getElementById('seac-related-title').textContent==='CL F27-G27'")
        panels=evaluate("Array.from(document.querySelector('.seac-related-grid').children).map(e=>{const r=e.getBoundingClientRect();return [Math.round(r.left),Math.round(r.top),Math.round(r.width)]})")
        assert len(panels)==4 and panels[0][1]==panels[1][1] and panels[2][1]==panels[3][1]
        assert panels[0][0]==panels[2][0] and panels[1][0]==panels[3][0] and panels[2][1]>panels[0][1],panels
        candle_load.assert_called_with('CL','F27-G27',15)
        rollover.return_value.calculate.assert_called_with('CL','F27-G27')
        curve.return_value.calculate.assert_called_with('CL','F27-G27')
        wait("document.getElementById('seac-forward-playback').getAttribute('href')!==null")
        playback_url=urlsplit(evaluate("document.getElementById('seac-forward-playback').href"))
        self_query=parse_qs(playback_url.query)
        assert playback_url.port==8063
        assert self_query=={'product':['CL'],'structure':['F27-G27'],'contracts':['2']}
        assert evaluate("document.getElementById('seac-forward-playback').target==='_blank'")
        forward_calls=curve.return_value.calculate.call_count
        evaluate("window.originalForwardGraph=document.querySelector('#forward-curve-chart .js-plotly-plot');Plotly.relayout(window.originalForwardGraph,{'xaxis.range':[-.25,1.25],'xaxis.autorange':false,'yaxis.range':[.5,3],'yaxis.autorange':false}).then(()=>Plotly.restyle(window.originalForwardGraph,{visible:'legendonly'},[0])).then(()=>true)")
        evaluate("window.forwardSpinnerSeen=false;new MutationObserver(()=>{if(document.getElementById('forward-curve-chart').getAttribute('data-dash-is-loading')==='true')window.forwardSpinnerSeen=true;}).observe(document.getElementById('forward-curve-chart'),{attributes:true});window.dash_clientside.set_props('live-chart-refresh',{n_intervals:99})")
        wait("document.querySelector('#forward-curve-chart .js-plotly-plot').data[1].y[0]===1.5")
        assert curve.return_value.calculate.call_count==forward_calls
        live.return_value.quotes.assert_called_with('CL',['F27-G27','G27-H27'])
        assert evaluate("window.originalForwardGraph===document.querySelector('#forward-curve-chart .js-plotly-plot')")
        assert evaluate("window.originalForwardGraph._fullLayout.xaxis.range")==[-.25,1.25]
        assert evaluate("window.originalForwardGraph._fullLayout.yaxis.range")==[.5,3]
        assert evaluate("window.originalForwardGraph.data[0].visible==='legendonly'")
        assert evaluate("window.originalForwardGraph.data[0].y")==[.8,1.8]
        assert not evaluate('window.forwardSpinnerSeen')
        print('PASS: timer restyles only live forward prices; no figure reload or spinner; viewport, settlements and legend preserved')
        evaluate("document.getElementById('popup-candle-timeframe').click()")
        wait("Array.from(document.querySelectorAll('[role=option]')).some(e=>e.textContent.trim()==='30 minutes')")
        evaluate("Array.from(document.querySelectorAll('[role=option]')).find(e=>e.textContent.trim()==='30 minutes').click()")
        until=time.monotonic()+10
        while candle_load.call_args.args[-1]!=30:
            if time.monotonic()>until:raise AssertionError('Timeframe did not update')
            time.sleep(.05)
        plotted['product']='CO'
        evaluate("window.dash_clientside.set_props('seac-plot-settings',{data:"+json.dumps(plotted)+"})")
        wait("document.getElementById('seac-related-title').textContent==='CO F27-G27'")
        wait("document.querySelector('#popup-overlay-chart .js-plotly-plot')?.layout.meta?.selection?.symbol==='CO'")
        wait("new URL(document.getElementById('seac-forward-playback').href).searchParams.get('product')==='CO'")
        evaluate("document.getElementById('seac-related-toggle').click()")
        wait("getComputedStyle(document.getElementById('seac-related-section')).display==='none'")
        assert evaluate("document.getElementById('seac-related-toggle').textContent==='Show related charts'")
        before=(candle_load.call_count,overlay_load.call_count,curve.call_count)
        time.sleep(.6)
        assert before==(candle_load.call_count,overlay_load.call_count,curve.call_count)
        fetcher.status.return_value=('Fetch complete. Press Plot to refresh.',False)
        wait("!document.getElementById('seac-fetch-data').disabled && document.getElementById('seac-fetch-status').textContent.includes('Fetch complete')")
        fetcher.start.assert_called_once()
        assert not exceptions,exceptions
        print('PASS: no data loads while closed; invalid selection handled; all four charts render in a 2x2 grid')
        print('PASS: timeframe controls work; plotted-contract changes update charts; hiding pauses refreshes; shared marker script loads')
        print('PASS: Fetch data button shows background status and completion while all other dashboard controls stay responsive (updater mocked)')


if __name__=='__main__':main()
