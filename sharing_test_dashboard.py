"""Forward-curve experiment dashboard. Run: python sharing_test_dashboard.py."""

import argparse
import logging
from datetime import date, datetime
from math import fsum, isclose, isfinite
from uuid import uuid4
from zoneinfo import ZoneInfo

from dash import Dash, Input, Output, State, dash_table, dcc, html, no_update
from flask import jsonify
import numpy as np
import plotly.graph_objects as go

from analysis.forward_curve import FORWARD_CONTRACT_LIMIT, ForwardCurve
from analysis.plotting import SeasonalityPlotter
from dashboard_components.contract_selector import ContractSelector
from market_data.config import LIVE_PRODUCTS
from market_data.workflow_client import WorkflowLiveClient, full_structure


app = Dash(__name__, title='Forward curve lab', include_assets_files=False, update_title=None)
selector = ContractSelector('curve-lab', product_id='curve-product')
app.index_string = app.index_string.replace('</head>', '''<style>
:root{color-scheme:dark}*{box-sizing:border-box}
body{margin:0;background:#101114;color:#eee;font:12px Arial,sans-serif}
main{padding:14px;min-width:0;--Dash-Fill-Inverse-Strong:#202126;--Dash-Text-Strong:#eee;
--Dash-Text-Weak:#bbb;--Dash-Stroke-Strong:#484848}
h1{font-size:17px;margin:0 0 14px}
.curve-toolbar{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-bottom:12px}
.curve-toolbar label{display:flex;align-items:center;gap:8px}
#curve-product{width:120px}
#curve-count{width:70px;background:#202126;color:#eee;border:1px solid #484848;padding:6px}
button{background:#24262c;color:#eee;border:1px solid #45454f;border-radius:3px;
padding:7px 12px;cursor:pointer}button:disabled{opacity:.5;cursor:wait}
#curve-plot{background:#95c6a5;color:#102518;border:0;font-weight:bold}
#curve-status{color:#b9c1cc;font-size:11px}
#curve-chart{width:100%}
.curve-chart-panel{position:relative}
#curve-playback{position:absolute;right:25px;top:8px;z-index:10;background:#24262c;color:#eee;
border:1px solid #45454f;border-radius:3px;padding:7px 12px;text-decoration:none}
#curve-playback:not([href]){opacity:.45;pointer-events:none}
.curve-table-heading{font-size:13px;margin:16px 0 6px}
.curve-deviation-note{color:#9ca3af;font-size:11px;margin:0 0 10px}
#curve-deviation-table{width:100%;min-width:0}
#curve-deviation-table .dash-spreadsheet.dash-freeze-left{max-width:none;width:100%}
.curve-history .dash-spreadsheet.dash-freeze-left{max-width:none;width:100%}
</style></head>''')


def empty_figure(message='Select a contract and press Plot'):
    figure = go.Figure().update_layout(template='plotly_dark', paper_bgcolor='#101114',
        plot_bgcolor='#101114', height=850, margin=dict(l=60,r=25,t=65,b=70),
        xaxis=dict(visible=False), yaxis=dict(visible=False))
    figure.add_annotation(text=message, x=.5, y=.5, xref='paper', yref='paper', showarrow=False)
    return figure


def neighbour_lines(labels, prices, contracts):
    """Join i-1 to i+1; compare each observed middle price with that chord."""
    x, y = [], []
    hover = [[contract, ''] for contract in contracts]
    rows = []
    for i in range(1, len(prices)-1):
        triple = prices[i-1:i+2]
        row = dict(contract=contracts[i], price=prices[i] if prices[i] is not None and isfinite(prices[i]) else None,
                   reference=None, deviation=None)
        rows.append(row)
        if any(value is None or not isfinite(value) for value in triple):
            continue
        expected = (triple[0]+triple[2])/2
        deviation = triple[1]-expected
        row.update(reference=expected, deviation=deviation)
        hover[i][1] = f'Neighbour line: {expected:.2f}<br>Price deviation: {deviation:+.4f}'
        x.extend([labels[i-1], labels[i+1], None])
        y.extend([triple[0], triple[2], None])
    return dict(x=x, y=y, hover=hover, rows=rows)


def quadratic_fits(prices, contracts):
    """Least-squares quadratic for each complete rolling four-contract window."""
    x, y, hover, windows = [], [], [], []
    positions = np.arange(4, dtype=float)
    samples = np.linspace(0, 3, 25)
    for start in range(len(prices)-3):
        values = prices[start:start+4]
        if any(value is None or not isfinite(value) for value in values):
            continue
        coefficients = np.polyfit(positions, values, 2)
        fitted = np.polyval(coefficients, positions)
        windows.append(dict(start=start, coefficients=coefficients.tolist(), fitted=fitted.tolist(),
                            residuals=(np.asarray(values)-fitted).tolist()))
        label = f'{contracts[start]} to {contracts[start+3]}'
        x.extend((samples+start).tolist()+[None])
        y.extend(np.polyval(coefficients, samples).tolist()+[None])
        hover.extend([label]*len(samples)+[None])
    return dict(x=x, y=y, hover=hover, windows=windows)


def endpoint_quadratics(prices, contracts):
    """Interpolate endpoints + either middle; score only the unused point."""
    result = dict(x=[], y=[], hover=[], check_x=[], check_y=[], check_hover=[], windows=[])
    samples = np.linspace(0, 3, 25)
    for start in range(len(prices)-3):
        values = prices[start:start+4]
        if any(value is None or not isfinite(value) for value in values):
            continue
        candidates = []
        for middle in (1, 2):
            included = [0, middle, 3]
            checked = 3-middle
            coefficients = np.linalg.solve(np.vander(included, 3), np.asarray(values)[included])
            predicted = float(np.polyval(coefficients, checked))
            candidates.append(dict(middle=middle, checked=checked, coefficients=coefficients.tolist(),
                                   predicted=predicted, error=values[checked]-predicted))
        first, second = candidates
        tied = isclose(abs(first['error']), abs(second['error']), rel_tol=1e-9, abs_tol=1e-12)
        chosen = first if tied or abs(first['error']) < abs(second['error']) else second
        window = f'{contracts[start]} to {contracts[start+3]}'
        anchor = contracts[start+chosen['middle']]
        checked = contracts[start+chosen['checked']]
        details = [window, anchor, checked, chosen['predicted'], chosen['error']]
        result['x'].extend((samples+start).tolist()+[None])
        result['y'].extend(np.polyval(chosen['coefficients'], samples).tolist()+[None])
        result['hover'].extend([details]*len(samples)+[None])
        result['check_x'].append(start+chosen['checked'])
        result['check_y'].append(values[chosen['checked']])
        result['check_hover'].append(details)
        result['windows'].append(dict(start=start, **chosen, tied=tied,
                                      residuals=(np.asarray(values)-np.polyval(chosen['coefficients'],np.arange(4))).tolist(),
                                      candidate_errors=[item['error'] for item in candidates]))
    return result


def neighbour_positions(labels, reference):
    positions = {label:i for i,label in enumerate(labels)}
    return [positions.get(label) if label is not None else None for label in reference['x']]


def limit_contracts(result, count):
    """Keep the same first N months across live and historical traces."""
    live = result.get('live', [])[:min(count,FORWARD_CONTRACT_LIMIT)]
    labels = {point['label'] for point in live}
    return dict(live=live, settlements=[{**settlement, 'points': [point for point in settlement['points']
                        if point['label'] in labels]} for settlement in result.get('settlements', [])])


def error_summary(contracts, reference, quadratic, endpoints):
    """Sum signed errors over windows per contract, keeping missing values blank."""
    columns = [{'name':'Method','id':'method'}] + [
        {'name':contract,'id':f'contract_{i}','type':'numeric','format':{'specifier':'+.4f'}}
        for i,contract in enumerate(contracts)]
    contributions = [[[] for _ in contracts] for _ in range(3)]
    positions = {contract:i for i,contract in enumerate(contracts)}
    for row in reference['rows']:
        if row['deviation'] is not None:
            contributions[0][positions[row['contract']]].append(row['deviation'])
    for method, model in enumerate((quadratic,endpoints), start=1):
        for window in model['windows']:
            for offset,error in enumerate(window['residuals']):
                contributions[method][window['start']+offset].append(float(error))
    rows = []
    for name, values in zip(('Neighbour line','Best-fitting quadratic','Endpoint-constrained quadratic'), contributions):
        row = {'method':name}
        for i,errors in enumerate(values):
            total = fsum(errors) if errors else None
            row[f'contract_{i}'] = 0. if total is not None and abs(total)<1e-12 else total
        rows.append(row)
    total_row = {'method':'Total'}
    for i in range(len(contracts)):
        key = f'contract_{i}'
        values = [row[key] for row in rows if row[key] is not None]
        total = fsum(values) if values else None
        total_row[key] = 0. if total is not None and abs(total)<1e-12 else total
    rows.append(total_row)
    return dict(data=rows,columns=columns)


def summary_table_layout(table_id='curve-deviation-table', data=None, columns=None):
    return dash_table.DataTable(id=table_id, data=data if data is not None else [],
        columns=columns if columns is not None else [{'name':'Method','id':'method'}], page_action='none',
        fixed_columns={'headers':True,'data':1},
        style_table={'overflowX':'auto','width':'100%','maxWidth':'100%'},
        style_cell={'backgroundColor':'#101114','color':'#eee','border':'1px solid #30323a',
                    'fontFamily':'Arial','fontSize':'12px','padding':'8px','textAlign':'right'},
        style_header={'backgroundColor':'#202126','fontWeight':'bold'},
        style_data_conditional=[{'if':{'filter_query':'{method} = "Total"'},
                                 'fontWeight':'bold','backgroundColor':'#202126','borderTop':'2px solid #606570'}],
        style_cell_conditional=[{'if':{'column_id':'method'},'textAlign':'left','minWidth':'240px'}])


def settlement_summaries(result, config, curve=None, as_of=None):
    """Use two completed settlement dates, aligned to the live contract columns."""
    today = as_of or datetime.now(ZoneInfo('Europe/London')).date()
    histories = {date.fromisoformat(str(item['date'])[:10]):item['points']
                 for item in result.get('settlements', [])
                 if date.fromisoformat(str(item['date'])[:10]) < today}
    if len(histories)<2 and curve is not None:
        try:
            days = sorted({date.fromisoformat(str(day)[:10]) for day in
                           curve.db.settlement_dates(config['product'],limit=3)
                           if date.fromisoformat(str(day)[:10]) < today}, reverse=True)
            for day in days[:2]:
                if day in histories:
                    continue
                points = []
                for contract in config['contracts']:
                    frame = curve.data.seac(full_structure(config['product'],contract),start=day,end=day)['data']
                    if not frame.empty:
                        points.append(dict(contract=contract,price=float(frame['price'].iloc[-1])))
                histories[day] = points
        except Exception:
            logging.getLogger(__name__).exception('Previous settlement error tables could not be completed')
    summaries = []
    for day in sorted(histories,reverse=True)[:2]:
        prices_by_contract = {point['contract']:point['price'] for point in histories[day]}
        prices = [prices_by_contract.get(contract) for contract in config['contracts']]
        reference = neighbour_lines(config['labels'],prices,config['contracts'])
        summary = error_summary(config['contracts'],reference,quadratic_fits(prices,config['contracts']),
                                endpoint_quadratics(prices,config['contracts']))
        summaries.append(dict(date=day.isoformat(),**summary))
    return summaries


def history_table_layout(summaries, contracts):
    sections = []
    blank = error_summary(contracts,{'rows':[]},{'windows':[]},{'windows':[]})
    for i,label in enumerate(('Previous settlement','Second previous settlement')):
        summary = summaries[i] if i<len(summaries) else blank
        suffix = summary.get('date','unavailable')
        sections.append(html.Section([
            html.H2(f'{label} \u00b7 {suffix}',className='curve-table-heading'),
            summary_table_layout(f'curve-history-{i+1}-table',summary['data'],summary['columns']),
        ]))
    return sections


def total_values(summary, contracts):
    row = next((row for row in summary.get('data',[]) if row['method']=='Total'),{})
    return [row.get(f'contract_{i}') for i in range(len(contracts))]


def totals_figure(config, live_summary, settlements):
    contracts = config['contracts']
    figure = go.Figure()
    series = [('Live',live_summary,'#38bdf8')]
    for i,label in enumerate(('Previous settlement','Second previous settlement')):
        summary = settlements[i] if i<len(settlements) else {}
        series.append((f"{label} \u00b7 {summary.get('date','unavailable')}",summary,
                       '#cbd5e1' if i==0 else '#8b95a5'))
    for name,summary,color in series:
        figure.add_trace(go.Scatter(x=list(range(len(contracts))),y=total_values(summary,contracts),
            customdata=contracts, name=name, mode='lines+markers', connectgaps=False,
            line=dict(color=color,width=2),marker=dict(size=6),
            hovertemplate='%{customdata}<br>Total: %{y:+.4f}<extra>%{fullData.name}</extra>'))
    figure.update_layout(template='plotly_dark',paper_bgcolor='#101114',plot_bgcolor='#101114',
        title='Total error by contract',height=500,margin=dict(l=70,r=25,t=85,b=95),
        legend=dict(orientation='h',y=1.02),
        xaxis=dict(tickmode='array',tickvals=list(range(len(contracts))),ticktext=contracts,tickangle=-35,
                   range=[-.5,len(contracts)-.5],autorange=False,gridcolor='#30323a'),
        yaxis=dict(title='Total price error',tickformat='+.4f',zeroline=True,zerolinecolor='#8b95a5',gridcolor='#30323a'),
        uirevision=f"totals:{config['product']}:{config['expression']}:{len(contracts)}",
        meta={'curve_revision':config['revision']})
    return figure


def layout():
    return html.Main([
        html.H1('Forward curve lab'),
        html.Div([
            html.Label(['Product', dcc.Dropdown(
                options=[{'label':'BOX' if p=='CL-CO' else p,'value':p} for p in (*LIVE_PRODUCTS,'CL-CO')],
                value='CL', id='curve-product', clearable=False, searchable=False,
                persistence=True, persistence_type='local')]),
            html.Label(['Contracts shown', dcc.Input(id='curve-count', type='number', min=3, max=FORWARD_CONTRACT_LIMIT,
                step=1, value=FORWARD_CONTRACT_LIMIT, persistence='curve-count-16-v1', persistence_type='local', debounce=True)],
                title='Number of contracts to display, starting at the front of the curve. Press Plot to apply.'),
            html.Button('Plot', id='curve-plot', n_clicks=0),
            html.Span(id='curve-status', role='status'),
        ], className='curve-toolbar'),
        selector.layout(),
        dcc.Store(id='curve-config'), dcc.Store(id='curve-live'), dcc.Store(id='curve-live-ack'),
        dcc.Interval(id='curve-clock', interval=10_000, disabled=True),
        html.Div([
            html.A('Open playback',id='curve-playback',target='_blank',rel='noopener noreferrer',
                   role='button',**{'aria-disabled':'true'}),
            dcc.Loading(dcc.Graph(id='curve-chart', figure=empty_figure(), responsive=True,
                config={'displaylogo':False,'scrollZoom':True}, style={'height':'850px'})),
        ],className='curve-chart-panel'),
        html.H2('Live summed price errors', className='curve-table-heading'),
        html.P('Signed price errors summed across valid windows for each contract. '
               'Positive = above the model; negative = below. Missing results stay blank.',
               className='curve-deviation-note'),
        summary_table_layout(),
        html.Div(id='curve-history',className='curve-history'),
        dcc.Loading(dcc.Graph(id='curve-totals-chart',figure=empty_figure(),responsive=True,
            config={'displaylogo':False,'scrollZoom':True},style={'height':'500px'})),
    ])


@app.callback(Output('curve-chart','figure'), Output('curve-config','data'),
              Output('curve-status','children'), Output('curve-clock','disabled'),
              Output('curve-deviation-table','data'), Output('curve-deviation-table','columns'),
              Output('curve-history','children'),
              Output('curve-totals-chart','figure'),
              Input('curve-plot','n_clicks'), State(selector.ids['result'],'data'), State('curve-count','value'),
              prevent_initial_call=True, running=[(Output('curve-plot','disabled'),True,False)])
def plot_curve(clicks, selection, contract_count=FORWARD_CONTRACT_LIMIT):
    if not selection or not selection.get('expression'):
        return empty_figure(), None, 'Select a contract first.', True, [], error_summary([],{'rows':[]},{'windows':[]},{'windows':[]})['columns'], [], empty_figure()
    if (contract_count is None or isinstance(contract_count, bool) or not isinstance(contract_count, (int, float))
            or not isfinite(contract_count) or int(contract_count) != contract_count or not 3 <= contract_count <= FORWARD_CONTRACT_LIMIT):
        return no_update, no_update, f'Contracts shown must be a whole number from 3 to {FORWARD_CONTRACT_LIMIT}.', no_update, no_update, no_update, no_update, no_update
    product, expression = selection['product'], selection['expression']
    curve = None
    try:
        curve = ForwardCurve()
        result = limit_contracts(curve.calculate(product, expression), int(contract_count))
        figure = SeasonalityPlotter().build_forward_curve_figure(result, product, expression, height=850)
        figure.update_layout(paper_bgcolor='#101114', plot_bgcolor='#101114',
                             yaxis_tickformat='.2f', yaxis_hoverformat='.2f')
        figure.update_traces(hovertemplate='%{customdata}<br>Price: %{y:.2f}<extra>%{fullData.name}</extra>')
        trace = next((i for i, item in enumerate(figure.data) if item.name=='Live'), None)
        config = None
        if trace is not None:
            config = dict(product=product, expression=expression, revision=uuid4().hex,
                          trace=trace, contracts=list(figure.data[trace].customdata),
                          labels=list(figure.data[trace].x), neighbour_trace=len(figure.data))
            # Numeric contract positions let fitted curves pass between months.
            positions = {label:i for i,label in enumerate(config['labels'])}
            for item in figure.data:
                item.x = [positions[label] for label in item.x]
            figure.update_xaxes(type='linear', tickvals=list(positions.values()), ticktext=config['labels'],
                                categoryarray=None, categoryorder=None,
                                range=[-.5,len(positions)-.5], autorange=False)
            reference = neighbour_lines(config['labels'], list(figure.data[trace].y), config['contracts'])
            fits = quadratic_fits(list(figure.data[trace].y), config['contracts'])
            figure.data[trace].update(customdata=reference['hover'],
                hovertemplate='%{customdata[0]}<br>Price: %{y:.2f}<br>%{customdata[1]}<extra>Live</extra>')
            figure.add_trace(go.Scatter(x=neighbour_positions(config['labels'],reference), y=reference['y'], mode='lines',
                name='Neighbour line', line=dict(color='#fbbf24', width=1.4, dash='dash'),
                connectgaps=False, hoverinfo='skip', visible='legendonly'))
            figure.update_layout(meta={'curve_revision':config['revision']})
            prices = list(figure.data[trace].y)
            endpoints = endpoint_quadratics(prices, config['contracts'])
            config.update(quadratic_trace=len(figure.data), endpoint_trace=len(figure.data)+1,
                          check_trace=len(figure.data)+2)
            figure.add_trace(go.Scatter(x=fits['x'], y=fits['y'], customdata=fits['hover'], mode='lines',
                name='Best-fitting quadratic', line=dict(color='#c084fc',width=1.5),
                visible='legendonly', connectgaps=False,
                hovertemplate='Window: %{customdata}<br>Quadratic price: %{y:.4f}<extra></extra>'))
            figure.add_trace(go.Scatter(x=endpoints['x'], y=endpoints['y'], customdata=endpoints['hover'],
                mode='lines', name='Endpoint-constrained quadratic', visible='legendonly', connectgaps=False,
                line=dict(color='#4ade80',width=1.7),
                hovertemplate='Window: %{customdata[0]}<br>Included middle: %{customdata[1]}'
                              '<br>Checked point: %{customdata[2]}<br>Quadratic price: %{y:.4f}<extra></extra>'))
            figure.add_trace(go.Scatter(x=endpoints['check_x'], y=endpoints['check_y'], customdata=endpoints['check_hover'],
                mode='markers', name='Checked middle points', visible='legendonly',
                marker=dict(color='#fbbf24',symbol='diamond-open',size=11),
                hovertemplate='Window: %{customdata[0]}<br>Included middle: %{customdata[1]}'
                              '<br>Checked point: %{customdata[2]}<br>Price: %{y:.2f}'
                              '<br>Quadratic price: %{customdata[3]:.4f}<br>Price deviation: %{customdata[4]:+.4f}<extra></extra>'))
        count = len(result.get('live', []))
        summary = error_summary(config['contracts'],reference,fits,endpoints) if config else error_summary([],{'rows':[]},{'windows':[]},{'windows':[]})
        data, columns = summary['data'], summary['columns']
        settlements = settlement_summaries(result,config,curve) if config else []
        history = history_table_layout(settlements,config['contracts']) if config else []
        totals = totals_figure(config,summary,settlements) if config else empty_figure()
        return figure, config, f'{product} {expression} \u00b7 {count} months', config is None, data, columns, history, totals
    except Exception:
        logging.getLogger(__name__).exception('Forward curve lab could not load the selection')
        return empty_figure('Forward curve unavailable for this selection'), None, 'Could not load prices. Check the live-data service.', True, [], error_summary([],{'rows':[]},{'windows':[]},{'windows':[]})['columns'], [], empty_figure('Total errors unavailable for this selection')
    finally:
        if curve is not None:
            curve.close()


@app.callback(Output('curve-live','data'), Input('curve-clock','n_intervals'),
              State('curve-config','data'), prevent_initial_call=True)
def refresh_prices(tick, config):
    if not config:
        return no_update
    client = WorkflowLiveClient('curve')
    try:
        quotes = client.quotes(config['product'], config['contracts'])
        prices = [quotes.get(contract, {}).get('value') for contract in config['contracts']]
        reference = neighbour_lines(config['labels'], prices, config['contracts'])
        fits = quadratic_fits(prices, config['contracts'])
        endpoints = endpoint_quadratics(prices, config['contracts'])
        summary = error_summary(config['contracts'],reference,fits,endpoints)
        return dict(revision=config['revision'], trace=config['trace'],
                    y=prices, neighbour_trace=config['neighbour_trace'],
                    neighbour_x=neighbour_positions(config['labels'],reference), neighbour_y=reference['y'], hover=reference['hover'],
                    quadratic_x=fits['x'], quadratic_y=fits['y'],
                    quadratic_hover=fits['hover'],
                    endpoints=endpoints,
                    table_data=summary['data'],total_y=total_values(summary,config['contracts']))
    except Exception:
        logging.getLogger(__name__).exception('Forward curve lab live prices unavailable')
        return no_update
    finally:
        client.close()


app.clientside_callback(
    """function(config) {
        if(!config)return [null,'true'];
        const url=new URL(window.location.href);
        url.port='8063';url.pathname='/';url.search='';url.hash='';
        url.searchParams.set('product',config.product);
        url.searchParams.set('structure',config.expression);
        url.searchParams.set('contracts',String(config.contracts.length));
        return [url.toString(),'false'];
    }""",
    Output('curve-playback','href'),Output('curve-playback','aria-disabled'),Input('curve-config','data'),
)

app.clientside_callback(
    """function(data,config) {
        const n=window.dash_clientside.no_update;
        if(!data || !config || data.revision!==config.revision)return n;
        const graph=document.querySelector('#curve-chart .js-plotly-plot');
        if(!graph || graph.layout.meta?.curve_revision!==data.revision || graph._dragging)return n;
        const fits=data.endpoints;
        const updates=[window.Plotly.restyle(graph,{
            x:[config.labels.map((_,i)=>i),data.neighbour_x,data.quadratic_x,fits.x,fits.check_x],
            y:[data.y,data.neighbour_y,data.quadratic_y,fits.y,fits.check_y],
            customdata:[data.hover,[],data.quadratic_hover,fits.hover,fits.check_hover]
        },[config.trace,config.neighbour_trace,config.quadratic_trace,config.endpoint_trace,config.check_trace])];
        const totals=document.querySelector('#curve-totals-chart .js-plotly-plot');
        if(totals && totals.layout.meta?.curve_revision===data.revision && !totals._dragging)
            updates.push(window.Plotly.restyle(totals,{y:[data.total_y]},[0]));
        return Promise.all(updates).then(()=>{
            if(graph.layout.meta?.curve_revision===data.revision) {
                window.dash_clientside.set_props('curve-deviation-table',{data:data.table_data});
            }
            return data.revision;
        });
    }""",
    Output('curve-live-ack','data'), Input('curve-live','data'), Input('curve-config','data'),
    prevent_initial_call=True,
)


selector.register(app)
app.layout = layout


@app.server.get('/health')
def health():
    return jsonify(status='ok', app='forward-curve-lab')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8064)
    args=parser.parse_args()
    app.run(host='127.0.0.1', port=args.port, debug=False)
