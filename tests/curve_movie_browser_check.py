"""Headless Edge check for curve playback, seeking, controls and local preferences."""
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

import pandas as pd
import websocket
from werkzeug.serving import make_server

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import forward_curve_playback as movie


def fixture():
    history=pd.bdate_range('2026-11-27',periods=8).strftime('%Y-%m-%d').tolist()
    anchors=['F27','G27','H27','J27','K27','M27']
    values=[[-.4+day*.04+month*.06 for month in range(6)] for day in range(8)]
    values[3][2]=None
    return dict(product='CL',kind='MS',structure='Spread',gap=1,horizon=6,dates=history[2:],history_dates=history,
                frame_rows=list(range(2,8)),fronts=[0]*6,anchors=anchors,
                labels=['Jan 2027','Feb 2027','Mar 2027','Apr 2027','May 2027','Jun 2027'],
                expressions=[anchors[i]+'-'+movie.month_code(movie.ordinal(anchors[i])+1) for i in range(6)],
                values=values,y_range=[-1,1])


def main():
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    with ExitStack() as stack:
        stack.enter_context(patch('dashboard_components.contract_selector.contract_months',return_value=['F27','G27','H27','J27']))
        loader=stack.enter_context(patch.object(movie,'load_curve_movie',return_value=fixture()))
        server=make_server('127.0.0.1',0,movie.app.server,threaded=True)
        Thread(target=server.serve_forever,daemon=True).start()
        stack.callback(server.shutdown)
        with socket.socket() as probe:
            probe.bind(('127.0.0.1',0)); port=probe.getsockname()[1]
        profile=stack.enter_context(tempfile.TemporaryDirectory(prefix='curve-movie-',ignore_cleanup_errors=True))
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
                    print('PAGE DEBUG',ascii(evaluate('document.body.innerText.slice(0,2500)')),exceptions)
                    raise AssertionError(expression)
                time.sleep(.05)
        def key(name,code):
            for event in ['keyDown','keyUp']:
                send('Input.dispatchKeyEvent',dict(type=event,key=name,code=name,windowsVirtualKeyCode=code))
        send('Runtime.enable')
        wait("document.getElementById('movie-load') !== null")
        wait("document.querySelectorAll('.contract-month-value').length === 4")
        assert evaluate("document.querySelector('h3').textContent")=='Forward Curve Playback'
        assert evaluate("document.getElementById('movie-kind')===null && document.getElementById('movie-gap')===null")
        evaluate("document.querySelector('.contract-month-value').click()")
        wait("document.getElementById('movie-selection').textContent==='CL F27-G27'")
        assert evaluate("document.getElementById('movie-play').disabled")
        evaluate("document.getElementById('movie-load').click()")
        graph="document.querySelector('#movie-chart .js-plotly-plot')"
        wait(f"{graph}?.data.length===3 && {graph}.layout.meta?.frame===0")
        assert loader.call_args.kwargs['expression']=='F27-G27'
        assert loader.call_args.kwargs['timeframe']=='daily'
        assert loader.call_args.kwargs['max_quote_age']==5
        assert evaluate("document.getElementById('playback-quote-age')===null")
        assert evaluate(f"{graph}.data.map(t=>t.name)")==['2026-11-27','2026-11-30','2026-12-01']
        assert evaluate(f"{graph}.layout.yaxis.range")==[-1,1]
        evaluate("document.getElementById('movie-play').click()")
        wait(f"{graph}.layout.meta.frame>=1")
        evaluate("document.getElementById('movie-play').click()")
        paused=evaluate(f"{graph}.layout.meta.frame")
        time.sleep(.65)
        assert evaluate(f"{graph}.layout.meta.frame")==paused
        evaluate("document.getElementById('movie-prev').click()")
        wait(f"{graph}.layout.meta.frame==={max(0,paused-1)}")
        evaluate("document.getElementById('movie-next').click()")
        wait(f"{graph}.layout.meta.frame==={paused}")
        evaluate(f"Plotly.relayout({graph},{{'xaxis.range':[.5,4.5],'xaxis.autorange':false,'yaxis.range':[-.25,.15],'yaxis.autorange':false}}).then(()=>true)")
        evaluate("document.getElementById('movie-next').click()")
        wait(f"{graph}.layout.meta.frame==={min(5,paused+1)}")
        assert evaluate(f"{graph}._fullLayout.xaxis.range")==[.5,4.5]
        assert evaluate(f"{graph}._fullLayout.yaxis.range")==[-.25,.15]
        evaluate("document.getElementById('movie-play').click()")
        wait(f"{graph}.layout.meta.frame>={min(5,paused+2)}")
        evaluate("document.getElementById('movie-play').click()")
        assert evaluate(f"{graph}._fullLayout.xaxis.range")==[.5,4.5]
        assert evaluate(f"{graph}._fullLayout.yaxis.range")==[-.25,.15]
        evaluate("document.querySelector('#movie-frame [role=slider]').focus()")
        key('Home',36);wait(f"{graph}.layout.meta.frame===0")
        key('ArrowRight',39);wait(f"{graph}.layout.meta.frame===1")
        assert evaluate(f"{graph}._fullLayout.xaxis.range")==[.5,4.5]
        assert evaluate(f"{graph}._fullLayout.yaxis.range")==[-.25,.15]
        assert evaluate(f"{graph}.data[2].y[2]===null")
        key('End',35);wait(f"{graph}.layout.meta.frame===5")
        evaluate("document.getElementById('movie-speed').click()")
        wait("Array.from(document.querySelectorAll('[role=option]')).some(e=>e.textContent.startsWith('4'))")
        evaluate("Array.from(document.querySelectorAll('[role=option]')).find(e=>e.textContent.startsWith('4')).click()")
        evaluate("document.querySelector('#movie-loop input').click();document.getElementById('movie-play').click()")
        observed=[]
        for _ in range(18):
            observed.append(evaluate(f"{graph}.layout.meta.frame"));time.sleep(.1)
        assert any(a>b for a,b in zip(observed,observed[1:])),observed
        evaluate("document.getElementById('movie-play').click();document.querySelector('#movie-loop input').click()")
        evaluate("document.querySelector('#movie-frame [role=slider]').focus()")
        key('End',35);wait(f"{graph}.layout.meta.frame===5")
        evaluate("document.getElementById('movie-play').click()")
        wait(f"{graph}.layout.meta.frame===5 && document.getElementById('movie-play').textContent==='Play'")
        assert loader.call_count==1,'Playback must not reload the database'
        evaluate("document.querySelector('#movie-axis input').click()")
        wait(f"{graph}.layout.yaxis.autorange===true")
        evaluate("document.querySelector('#movie-axis input').click()")
        wait(f"{graph}.layout.yaxis.autorange===false")
        assert evaluate(f"{graph}.layout.yaxis.range")==[-1,1]
        evaluate(f"Plotly.relayout({graph},{{'xaxis.range':[-.5,5.5],'xaxis.autorange':false}}).then(()=>true)")
        evaluate("document.getElementById('movie-speed').click()")
        wait("Array.from(document.querySelectorAll('[role=option]')).some(e=>e.textContent.startsWith('0.5'))")
        evaluate("Array.from(document.querySelectorAll('[role=option]')).find(e=>e.textContent.startsWith('0.5')).click()")
        evaluate("document.querySelector('#movie-frame [role=slider]').focus()")
        key('Home',36);wait(f"{graph}.layout.meta.frame===0")
        for index in range(1,5):
            key('ArrowRight',39);wait(f"{graph}.layout.meta.frame==={index}")
        evaluate(f"(()=>{{const p={graph};window.curveTransitions=0;window.curveFinished=0;p.on('plotly_transitioning',()=>window.curveTransitions++);p.on('plotly_animatingframe',()=>window.curveTransitions++);p.on('plotly_animated',()=>window.curveFinished++);return true;}})()")
        evaluate("document.getElementById('movie-next').click()")
        wait('window.curveTransitions>0')
        paths=[]
        for _ in range(7):
            paths.append(evaluate("document.querySelector('#movie-chart .scatterlayer .trace:last-child .js-line')?.getAttribute('d')"))
            time.sleep(.08)
        wait('window.curveFinished>0')
        self_paths={path for path in paths if path}
        assert len(self_paths)>=3,paths
        assert evaluate(f"{graph}.data[2].name")=='2026-12-08'
        assert evaluate(f"{graph}.data[2].customdata[0][4]")==fixture()['values'][7][0]
        assert evaluate("document.querySelector('#movie-chart .legend').textContent.includes('2026-12-08')")
        print('PASS: curve SVG moves through intermediate positions; final prices and date labels remain recorded values')
        print('PASS: three dated curves; play/pause, seeking, stepping, speed, loop/end stop, axis lock and no playback queries')
        print('PASS: zoom ranges survive playback, stepping and timeline seeking')
        evaluate("document.getElementById('movie-chart').scrollIntoView({block:'center'})")
        point=evaluate(f"(()=>{{let p={graph},t=p.data[2],l=p._fullLayout,r=p.getBoundingClientRect();return {{x:r.left+l.xaxis._offset+l.xaxis.l2p(0),y:r.top+l.yaxis._offset+l.yaxis.l2p(t.y[0])}}}})()")
        send('Input.dispatchMouseEvent',dict(type='mouseMoved',**point))
        wait("document.querySelector('#movie-chart .hoverlayer')?.textContent.includes('Settlement')")
        send('Emulation.setDeviceMetricsOverride',dict(width=390,height=844,deviceScaleFactor=1,mobile=False))
        time.sleep(.5)
        if not evaluate('document.documentElement.scrollWidth<=innerWidth'):
            print('OVERFLOW',evaluate("Array.from(document.querySelectorAll('body *')).filter(e=>{if(e.getBoundingClientRect().right<=innerWidth+1)return false;for(let p=e.parentElement;p;p=p.parentElement)if(['auto','hidden','scroll','clip'].includes(getComputedStyle(p).overflowX))return false;return true}).slice(0,12).map(e=>[e.tagName,e.id,typeof e.className==='string'?e.className:'svg',e.getBoundingClientRect().right])"))
        assert evaluate('document.documentElement.scrollWidth<=innerWidth'),'Mobile overflow'
        assert not exceptions,exceptions
        print('PASS: price/date hover and narrow viewport layout')
        for id,value in [('movie-horizon','6'),('playback-builder-count','3')]:
            if id=='playback-builder-count':
                evaluate("document.querySelector('.contract-month-value').click()")
                wait("getComputedStyle(document.getElementById('playback-month-editor')).display!=='none'")
            evaluate(f"document.getElementById('{id}').focus();document.getElementById('{id}').select()")
            send('Input.insertText',{'text':value});key('Tab',9)
        wait("document.getElementById('movie-selection').textContent==='CL 3*F27-3*G27'")
        send('Page.reload',{'ignoreCache':True})
        wait("document.getElementById('movie-play')?.disabled===true && document.getElementById('playback-builder-count')?.value==='3'")
        wait("document.getElementById('movie-selection').textContent==='CL 3*F27-3*G27'")
        assert evaluate("document.getElementById('movie-horizon').value")=='6'
        assert evaluate("document.getElementById('movie-speed').textContent.startsWith('0.5')")
        assert loader.call_count==1
        print('PASS: settings survive refresh without automatically querying or playing a movie')
        intraday=fixture()
        times=pd.date_range('2026-12-01T08:50Z',periods=8,freq='5min')
        intraday.update(timeframe='5min',timeframe_label='5 min',source='Stored minute prices',
                        history_dates=times.strftime('%Y-%m-%d %H:%M GMT').tolist(),
                        dates=times[2:].strftime('%Y-%m-%d %H:%M GMT').tolist(),
                        slider_labels=times[2:].strftime('%H:%M').tolist(),
                        quote_times=[[int(stamp.timestamp())-60*(col%3) for col in range(6)] for stamp in times])
        intraday['oldest_leg_times'] = [[int(stamp.timestamp())-180 for col in range(6)] for stamp in times]
        intraday['reused_legs'] = [[1]*6 for stamp in times]
        for row in intraday['values'][3:]:
            row[0] = None  # Expired first month must leave the others in place.
        loader.return_value=intraday
        evaluate("document.getElementById('playback-timeframe').click()")
        wait("Array.from(document.querySelectorAll('[role=option]')).some(e=>e.textContent.trim()==='5 min')")
        evaluate("Array.from(document.querySelectorAll('[role=option]')).find(e=>e.textContent.trim()==='5 min').click()")
        evaluate("document.getElementById('movie-load').click()")
        wait(f"{graph}?.layout.meta?.timeframe==='5min'")
        assert loader.call_args.kwargs['timeframe']=='5min'
        assert evaluate(f"{graph}.layout.meta.source")=='Stored minute prices'
        assert evaluate(f"{graph}.data[2].name")=='2026-12-01 09:00 GMT'
        month_labels = evaluate(f"{graph}.layout.xaxis.ticktext")
        month_positions = evaluate(f"{graph}.data[2].x")
        evaluate(f"Plotly.relayout({graph},{{'xaxis.range':[0,4],'xaxis.autorange':false,'yaxis.range':[-.5,.3],'yaxis.autorange':false}}).then(()=>true)")
        evaluate("document.getElementById('movie-play').click()")
        wait(f"{graph}.layout.meta.frame>=1")
        evaluate("document.getElementById('movie-play').click()")
        assert evaluate(f"{graph}._fullLayout.xaxis.range")==[0,4]
        assert evaluate(f"{graph}._fullLayout.yaxis.range")==[-.5,.3]
        assert evaluate(f"{graph}.layout.xaxis.ticktext")==month_labels
        assert evaluate(f"{graph}.data[2].x")==month_positions
        assert evaluate(f"{graph}.data[2].y[0]===null")
        evaluate("document.getElementById('movie-chart').scrollIntoView({block:'center'})")
        point=evaluate(f"(()=>{{let p={graph},t=p.data[2],l=p._fullLayout,r=p.getBoundingClientRect();return {{x:r.left+l.xaxis._offset+l.xaxis.l2p(1),y:r.top+l.yaxis._offset+l.yaxis.l2p(t.y[1])}}}})()")
        send('Input.dispatchMouseEvent',dict(type='mouseMoved',**point))
        wait("document.querySelector('#movie-chart .hoverlayer')?.textContent.includes('Quote')")
        assert evaluate("document.querySelector('#movie-chart .hoverlayer').textContent.includes('GMT')")
        assert evaluate("document.querySelector('#movie-chart .hoverlayer').textContent.includes('Earlier leg quotes used: 1')")
        print('PASS: intraday timeframe selection, timestamped curves, observed quote hover and preserved zoom')


if __name__=='__main__':main()
