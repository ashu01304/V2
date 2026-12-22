"""Headless check for the 8064 selector, plotting and silent live refresh."""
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
from urllib.parse import parse_qs, urlsplit

import websocket
from werkzeug.serving import make_server

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import sharing_test_dashboard as lab
import forward_curve_playback as playback
from tests.test_forward_curve_lab import fixture
from tests.curve_movie_browser_check import fixture as playback_fixture


def main():
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    with ExitStack() as stack:
        stack.enter_context(patch('dashboard_components.contract_selector.contract_months',return_value=['F27','G27','H27']))
        playback_data=playback_fixture()
        playback_data['horizon']=4
        playback_loader=stack.enter_context(patch.object(playback,'load_curve_movie',return_value=playback_data))
        playback_server=make_server('127.0.0.1',0,playback.app.server,threaded=True)
        Thread(target=playback_server.serve_forever,daemon=True).start()
        stack.callback(playback_server.shutdown)
        curve=stack.enter_context(patch.object(lab,'ForwardCurve'))
        curves=fixture()
        curves['live']=[dict(label=label,contract=contract,price=price) for label,contract,price in [
            ('F27','F27-G27',1.),('G27','G27-H27',1.5),('H27','H27-J27',2.),('J27','J27-K27',3.)]]
        for history,prices in zip(curves['settlements'],([1.,2.,1.,3.],[2.,2.,3.,4.])):
            history['points']=[{**point,'price':price} for point,price in zip(curves['live'],prices)]
        curve.return_value.calculate.return_value=curves
        live=stack.enter_context(patch.object(lab,'WorkflowLiveClient'))
        live.return_value.quotes.return_value={'F27-G27':{'value':1.5},'G27-H27':{'value':2.5},'H27-J27':{'value':2.5},'J27-K27':{'value':3.5}}
        server=make_server('127.0.0.1',0,lab.app.server,threaded=True)
        Thread(target=server.serve_forever,daemon=True).start()
        stack.callback(server.shutdown)
        with socket.socket() as probe:
            probe.bind(('127.0.0.1',0)); port=probe.getsockname()[1]
        profile=stack.enter_context(tempfile.TemporaryDirectory(prefix='curve-lab-',ignore_cleanup_errors=True))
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
        wait("document.querySelectorAll('.contract-month-value').length===3")
        curve.assert_not_called()
        assert evaluate("!document.getElementById('curve-playback').getAttribute('href')")
        evaluate("document.getElementById('curve-plot').click()")
        wait("document.getElementById('curve-status').textContent.includes('Select a contract')")
        evaluate("document.querySelector('.contract-month-value').click()")
        wait("document.querySelector('.contract-month-value').textContent.includes('Spread')")
        evaluate("window.dash_clientside.set_props('curve-count',{value:3})")
        evaluate("document.getElementById('curve-plot').click()")
        graph="document.querySelector('#curve-chart .js-plotly-plot')"
        wait(f"{graph}?.data?.length===7")
        wait("document.querySelectorAll('.js-plotly-plot').length===2")
        totals="document.querySelector('#curve-totals-chart .js-plotly-plot')"
        wait(f"{totals}?.data?.length===3")
        assert evaluate("document.getElementById('curve-totals-chart').getBoundingClientRect().top>=document.getElementById('curve-history').getBoundingClientRect().bottom")
        curve.return_value.calculate.assert_called_once_with('CL','F27-G27')
        assert evaluate(f"{graph}.data[2].y")==[1,1.5,2]
        assert evaluate(f"{graph}.data[3].x")==[0,2,None]
        assert evaluate(f"{graph}.data[3].visible==='legendonly' && {graph}.data[4].visible==='legendonly'")
        assert evaluate(f"{graph}.data[3].y")==[1,2,None]
        wait("document.querySelector('#curve-deviation-table td[data-dash-row=\"0\"][data-dash-column=contract_1]')?.textContent==='+0.0000'")
        evaluate(f"window.curveLabGraph={graph};Plotly.relayout(window.curveLabGraph,{{'xaxis.range':[-.25,1.25],'xaxis.autorange':false,'yaxis.range':[0,3],'yaxis.autorange':false}}).then(()=>Plotly.restyle(window.curveLabGraph,{{visible:'legendonly'}},[0])).then(()=>true)")
        evaluate("window.dash_clientside.set_props('curve-clock',{n_intervals:1})")
        wait(f"{graph}.data[2].y[0]===1.5")
        assert evaluate(f"{graph}.data[3].y")==[1.5,2.5,None]
        assert '+0.50' in evaluate(f"{graph}.data[2].customdata[1][1]")
        wait("document.querySelector('#curve-deviation-table td[data-dash-row=\"0\"][data-dash-column=contract_1]')?.textContent==='+0.5000'")
        assert evaluate(f"{graph}===window.curveLabGraph")
        assert evaluate(f"{graph}._fullLayout.xaxis.range")==[-.25,1.25]
        assert evaluate(f"{graph}._fullLayout.yaxis.range")==[0,3]
        assert evaluate(f"{graph}.data[0].visible==='legendonly'")
        curve.return_value.calculate.assert_called_once()
        evaluate("window.dash_clientside.set_props('curve-count',{value:4})")
        evaluate("document.getElementById('curve-plot').click()")
        wait(f"{graph}.data[2].y.length===4")
        wait("document.querySelectorAll('#curve-deviation-table th[data-dash-column]').length>=3")
        wait("document.getElementById('curve-history').textContent.includes('2026-12-16') && document.getElementById('curve-history').textContent.includes('2026-12-15')")
        wait("document.querySelector('#curve-history-1-table td[data-dash-row=\"1\"][data-dash-column=contract_2]')?.textContent?.replace('\u2212','-')==='-0.7500'")
        wait("document.querySelector('#curve-history-2-table td[data-dash-row=\"1\"][data-dash-column=contract_2]')?.textContent==='+0.1500'")
        assert evaluate("(()=>{const table=document.querySelector('#curve-deviation-table .dash-spreadsheet');const page=document.querySelector('main');return table.getBoundingClientRect().width>=page.clientWidth-32;})()"),'Table is narrower than the available page width'
        assert curve.return_value.calculate.call_count==2
        wait(f"{totals}.data[0].y.length===4")
        assert abs(evaluate(f"{totals}.data[0].y[2]")+.25+.075+1/6)<1e-10
        assert abs(evaluate(f"{totals}.data[1].y[2]")+1.5+.75+5/3)<1e-10
        assert abs(evaluate(f"{totals}.data[2].y[2]")-.15-1/3)<1e-10
        historical_totals=evaluate(f"{totals}.data.slice(1).map(trace=>trace.y)")
        evaluate(f"window.originalTotals={totals};Plotly.relayout(window.originalTotals,{{'xaxis.range':[-.25,3.25],'xaxis.autorange':false,'yaxis.range':[-5,2],'yaxis.autorange':false}}).then(()=>Plotly.restyle(window.originalTotals,{{visible:'legendonly'}},[2])).then(()=>true)")
        wait(f"{graph}.data[4].x.length===26")
        wait("document.querySelector('#curve-deviation-table td[data-dash-row=\"1\"][data-dash-column=contract_2]')?.textContent?.replace('\u2212','-')==='-0.0750'")
        wait(f"{graph}?.data?.[5]?.x?.length===26")
        assert evaluate(f"{graph}.data[5].visible==='legendonly'")
        assert evaluate(f"{graph}.data[6].x")==[2]
        assert abs(evaluate(f"{graph}.data[6].customdata[0][4]")+1/6)<1e-10
        wait("document.querySelector('#curve-deviation-table td[data-dash-row=\"2\"][data-dash-column=contract_2]')?.textContent?.replace('\u2212','-')==='-0.1667'")
        evaluate(f"window.combinedGraph={graph};Plotly.relayout(window.combinedGraph,{{'xaxis.range':[.25,2.75],'xaxis.autorange':false,'yaxis.range':[.25,4.25],'yaxis.autorange':false}}).then(()=>Plotly.restyle(window.combinedGraph,{{visible:true}},[4,5,6])).then(()=>true)")
        evaluate("window.dash_clientside.set_props('curve-clock',{n_intervals:2})")
        wait(f"{graph}.data[2].y[0]===1.5")
        wait("document.querySelector('#curve-deviation-table td[data-dash-row=\"1\"][data-dash-column=contract_2]')?.textContent?.replace('\u2212','-')==='-0.3000'")
        wait("document.querySelector('#curve-deviation-table td[data-dash-row=\"2\"][data-dash-column=contract_2]')?.textContent?.replace('\u2212','-')==='-0.6667'")
        assert evaluate("document.querySelector('#curve-history-1-table td[data-dash-row=\"1\"][data-dash-column=contract_2]').textContent.replace('\u2212','-')==='-0.7500'")
        assert evaluate("document.querySelector('#curve-history-2-table td[data-dash-row=\"1\"][data-dash-column=contract_2]').textContent==='+0.1500'")
        assert abs(evaluate(f"{graph}.data[6].customdata[0][4]")+2/3)<1e-10
        assert evaluate(f"{graph}===window.combinedGraph")
        assert evaluate(f"{graph}.data.slice(4).every(trace=>trace.visible===true) && {graph}.data[3].visible==='legendonly'")
        assert evaluate(f"{graph}.data[4].x.length")==26
        assert evaluate(f"{graph}._fullLayout.xaxis.range")==[.25,2.75]
        assert evaluate(f"{graph}._fullLayout.yaxis.range")==[.25,4.25]
        wait(f"Math.abs({totals}.data[0].y[2]+.5+.3+2/3)<1e-10")
        assert evaluate(f"{totals}.data.slice(1).map(trace=>trace.y)")==historical_totals
        assert evaluate(f"{totals}===window.originalTotals && {totals}.data[2].visible==='legendonly'")
        assert evaluate(f"{totals}._fullLayout.xaxis.range")==[-.25,3.25]
        assert evaluate(f"{totals}._fullLayout.yaxis.range")==[-5,2]
        href=evaluate("document.getElementById('curve-playback').href")
        link=urlsplit(href)
        self_query=parse_qs(link.query)
        assert link.port==8063
        assert self_query=={'product':['CL'],'structure':['F27-G27'],'contracts':['4']}
        assert evaluate("document.getElementById('curve-playback').target==='_blank'")
        send('Page.navigate',{'url':f'http://127.0.0.1:{playback_server.server_port}/?{link.query}'})
        wait("document.getElementById('movie-selection')?.textContent==='CL F27-G27'")
        wait("document.querySelector('#movie-chart .js-plotly-plot')?.data?.length===3")
        assert evaluate("document.getElementById('movie-horizon').value")== '4'
        playback_loader.assert_called_once()
        assert playback_loader.call_args.args[0]=='CL'
        assert playback_loader.call_args.args[5]==4
        assert playback_loader.call_args.kwargs['expression']=='F27-G27'
        assert not exceptions,exceptions
        print('PASS: totals and live updates; Open playback link carries the plotted product, exact structure and contract count and auto-loads the matching curve')


if __name__=='__main__':main()
