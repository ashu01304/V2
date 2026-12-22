"""Historical forward-curve playback using settlements or stored minute prices (8063)."""

import argparse
from bisect import bisect_left
from uuid import uuid4
from urllib.parse import parse_qs

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import duckdb
from dash import Dash, Input, Output, State, dcc, html, no_update

from analysis.forward_curve import FORWARD_CONTRACT_LIMIT, ForwardCurve
from analysis.expiry import OfficialExpiryLookup
from dashboard_components.contract_selector import ContractSelector
from dashboard_components.dashboard_links import read_chart_link
from market_data.config import LIVE_PRODUCTS
from market_data.data_client import DataClient
from market_data.queries import MarketData
from market_data.minute_resolver import stored_recipe
from market_data.structure_parser import MONTHS, WEIGHTS, month_code, parse_structure
from market_data.workflow_client import full_structure


PRODUCTS = [*LIVE_PRODUCTS, 'CL-CO']
KINDS = {'OUT': 'Outright', 'MS': 'Spread', 'MF': 'Fly', 'DF': 'Double fly'}
TIMEFRAMES = {'daily': None, **{f'{n}min': n for n in (1,5,10,15,30,60)}}
app = Dash(__name__, title='Forward Curve Playback', assets_folder='forward_curve_playback_assets', update_title=None)


class PlaybackContractSelector(ContractSelector):
    def layout(self):
        component = super().layout()
        component.children[0].storage_type = 'local'
        return component

    def change(self, product, kind, count, state, trigger, **kwargs):
        if trigger is None and state and state.get('product') == product:
            cell = (state.get('cells') or {}).get(state.get('selected'))
            if cell:
                kind, count = cell['kind'], cell['count']
        return super().change(product, kind, count, state, trigger, **kwargs)


selector = PlaybackContractSelector('playback',product_id='movie-product')


def read_playback_link(search):
    linked = read_chart_link(search)
    if linked is None:
        return None
    value = parse_qs((search or '').lstrip('?')).get('contracts')
    count = int(value[0]) if value else None
    if count is not None and not 1 <= count <= FORWARD_CONTRACT_LIMIT:
        raise ValueError(f'Contracts shown must be between 1 and {FORWARD_CONTRACT_LIMIT}.')
    return {**linked,'contracts':count}


def ordinal(code):
    return (2000+int(code[1:]))*12+MONTHS.index(code[0])


def validate_settings(product, kind, gap, start, end, horizon):
    if product not in PRODUCTS or kind not in KINDS:
        raise ValueError('Choose a supported product and structure.')
    for value, maximum, label in [(gap, 24, 'Month spacing'), (horizon, FORWARD_CONTRACT_LIMIT, 'Contracts shown')]:
        if isinstance(value, bool) or value is None or not float(value).is_integer() or not 1 <= value <= maximum:
            raise ValueError(f'{label} must be a whole number between 1 and {maximum}.')
    if not start or not end:
        raise ValueError('Choose both playback dates.')
    start, end = pd.Timestamp(start).date(), pd.Timestamp(end).date()
    if start > end or not 2000 <= start.year <= end.year <= 2099:
        raise ValueError('Choose ordered dates between 2000 and 2099.')
    return int(gap), start, end, int(horizon)


def nearby_leg_prices(reader, structure, start, end, max_age, cache):
    """Combine stored legs at observed timestamps using bounded past quotes only."""
    recipe, _ = stored_recipe(parse_structure(structure), reader, start, end)
    if not recipe:
        return pd.DataFrame()
    legs = {}
    for instrument in recipe:
        if instrument not in cache:
            frame = reader.spread(instrument, start=start, end=end)
            index = pd.DatetimeIndex(pd.to_datetime(frame['timestamp'], utc=True))
            values = pd.Series(pd.to_numeric(frame['price'], errors='coerce').to_numpy(), index=index)
            values = values[np.isfinite(values) & (values.index < end)]
            cache[instrument] = values.sort_index().loc[lambda x: ~x.index.duplicated(keep='last')]
        legs[instrument] = cache[instrument]
    timeline = pd.DatetimeIndex(sorted(set().union(*(v.index for v in legs.values()))))
    if timeline.empty:
        return pd.DataFrame()
    prices, times = {}, {}
    for instrument, values in legs.items():
        prices[instrument] = values.reindex(timeline, method='ffill', tolerance=pd.Timedelta(minutes=max_age))
        stamps = pd.Series(values.index.as_unit('s').asi8, index=values.index)
        times[instrument] = stamps.reindex(timeline, method='ffill', tolerance=pd.Timedelta(minutes=max_age))
    prices, times = pd.DataFrame(prices), pd.DataFrame(times)
    complete = prices.notna().all(axis=1)
    result = pd.DataFrame({'timestamp': timeline,
                           'price': prices.mul(pd.Series(recipe)).sum(axis=1).to_numpy(),
                           'oldest_leg_time': times.min(axis=1).to_numpy(),
                           'reused_legs': times.lt(timeline.as_unit('s').asi8, axis=0).sum(axis=1).to_numpy()})
    result.attrs['leg_count'] = len(recipe)
    return result.loc[complete.to_numpy()].reset_index(drop=True)


def load_curve_movie(product, kind, gap, start, end, horizon=FORWARD_CONTRACT_LIMIT, database=None, expression=None, timeframe='daily', max_quote_age=0):
    """Shift structures and sample observed interval closes with optional leg fallback."""
    gap, start, end, horizon = validate_settings(product, kind, gap, start, end, horizon)
    if timeframe not in TIMEFRAMES:
        raise ValueError('Choose Daily settlement or a supported minute timeframe.')
    minutes = TIMEFRAMES[timeframe]
    intraday = minutes is not None
    if max_quote_age is None or isinstance(max_quote_age, bool) or not float(max_quote_age).is_integer() or not 0 <= float(max_quote_age) <= 60:
        raise ValueError('Maximum quote age must be a whole number from 0 to 60 minutes (0 = exact quotes).')
    max_quote_age = int(max_quote_age)
    if expression is not None:
        request = parse_structure(full_structure(product,expression))
        exposure = request.exposures()
        if any(p != product for p,_ in exposure):
            raise ValueError('Use a contract selection for the chosen product.')
        anchor = min(ordinal(code) for _,code in exposure)
        offsets = sorted([(weight,ordinal(code)-anchor) for (_,code),weight in exposure.items()],key=lambda x:x[1])
    else:
        offsets = [(weight,i*gap) for i,weight in enumerate(WEIGHTS[kind])]
    if intraday and not np.isclose(sum(weight for weight,_ in offsets),0):
        raise ValueError('Intraday prices support spreads, flies and zero-net combinations. Use Daily settlement for outright contracts.')
    local_start = pd.Timestamp(start).tz_localize('Europe/London')
    local_stop = (pd.Timestamp(end)+pd.Timedelta(days=1)).tz_localize('Europe/London')
    reader = database if database is not None else MarketData()
    owned = database is None
    try:
        if intraday:
            history_start = local_start-pd.Timedelta(days=7)
        else:
            available_days = sorted(pd.Timestamp(day).date() for day in reader.settlement_dates(product, limit=100000)
                                    if pd.Timestamp(day).date() <= end)
            if not any(start <= day <= end for day in available_days):
                raise ValueError('No stored settlements in this date range.')
            before = [day for day in available_days if day < start][-2:]
            history_start = before[0] if before else start
        first = start.year*12+start.month-1
        maximum_anchor = 2100*12-1-max(offset for _,offset in offsets)
        initial_front = first
        expiry_lookup = OfficialExpiryLookup()
        products = ('CL','CO') if product=='CL-CO' else (product,)
        while initial_front < maximum_anchor:
            dates = [expiry_lookup.get(p,month_code(initial_front+offset))
                     for p in products for _,offset in offsets]
            if not any(day is not None and pd.notna(day) and pd.Timestamp(day).date()<start for day in dates):
                break
            initial_front += 1
        # Include a full horizon after the first active month, rather than losing
        # columns to delivery months which expired before playback starts.
        last = min(max(end.year*12+end.month-1+horizon-1,initial_front+horizon-1),maximum_anchor)
        anchors = list(range(first, last+1))
        if not intraday and len(anchors)*len(available_days) > 1_500_000:
            raise ValueError('This date range is too large. Reduce the range or contracts shown.')
        known = set(reader.contract_codes(product)) if not intraday else set()
        if not intraday and product == 'CL-CO':
            known &= set(reader.contract_codes('CO'))
        series, quote_series, oldest_series, reused_series, expressions, complete = {}, {}, {}, {}, [], set()
        leg_cache = {}
        leg_counts = {}
        observed_frames = set()
        with DataClient(database=reader) as client:
            for anchor in anchors:
                legs = [(weight, month_code(anchor+offset)) for weight,offset in offsets]
                shifted = ForwardCurve._format(legs)
                expressions.append(shifted)
                if not intraday and not all(code in known for _, code in legs):
                    continue
                if not intraday:
                    complete.add(anchor)
                if intraday:
                    if max_quote_age:
                        response = {'data': nearby_leg_prices(reader, full_structure(product,shifted), history_start,
                                                             local_stop, max_quote_age, leg_cache)}
                    else:
                        response = client.minute(full_structure(product,shifted),start=history_start,end=local_stop,
                                                 interval=None,fetched_only=False,fill_live_gaps=False,normalize_spikes=False)
                else:
                    response = client.seac(full_structure(product, shifted), start=history_start, end=end)
                frame = response['data']
                if intraday and max_quote_age:
                    leg_counts[anchor] = frame.attrs.get('leg_count', 0)
                if frame.empty:
                    continue
                if intraday:
                    index = pd.DatetimeIndex(pd.to_datetime(frame['timestamp'],utc=True)).tz_convert('Europe/London')
                    observed = pd.DataFrame({'price':pd.to_numeric(frame['price'],errors='coerce').to_numpy(),
                                             'quote_time':index.as_unit('s').asi8},index=index)
                    observed['oldest_leg_time'] = frame['oldest_leg_time'].to_numpy() if max_quote_age else observed['quote_time']
                    observed['reused_legs'] = frame['reused_legs'].to_numpy() if max_quote_age else 0
                    observed = observed[np.isfinite(observed['price']) & (observed.index>=history_start) & (observed.index<local_stop)]
                    observed = observed.sort_index().loc[lambda x:~x.index.duplicated(keep='last')]
                    # Each snapshot closes at its label; every included quote is
                    # at or before that time, and no values carry into empty bins.
                    bars = observed.resample(f'{minutes}min',origin='start_day',closed='right',label='right').last().dropna(subset=['price'])
                    values = bars['price']
                    quote_series[anchor] = bars['quote_time']
                    oldest_series[anchor] = bars['oldest_leg_time']
                    reused_series[anchor] = bars['reused_legs']
                else:
                    values = pd.Series(pd.to_numeric(frame['price'], errors='coerce').to_numpy(),
                                       index=pd.to_datetime(frame['timestamp']).dt.normalize())
                    values = values[np.isfinite(values)].groupby(level=0).last()
                if len(values):
                    series[anchor] = values
                    complete.add(anchor)
                    if intraday:
                        observed_frames.update(values.index)
                        if len(observed_frames)*len(anchors) > 1_500_000:
                            raise ValueError('Too many intraday frames. Use a larger timeframe, fewer contracts or a shorter date range.')
        if not series:
            raise ValueError('No complete forward curves for this structure and date range.')
        matrix = pd.DataFrame(series).sort_index().reindex(columns=anchors)
        if intraday and max_quote_age:
            # Also fill a missing contract at another curve's snapshot, provided
            # every source leg is still within the age limit at that close.
            for anchor in series:
                oldest = oldest_series[anchor].reindex(matrix.index).ffill()
                eligible = matrix[anchor].isna() & oldest.notna() & (
                    matrix.index.as_unit('s').asi8 - oldest <= max_quote_age * 60)
                matrix.loc[eligible, anchor] = series[anchor].reindex(matrix.index).ffill()[eligible]
                for source in (quote_series, oldest_series, reused_series):
                    aligned = source[anchor].reindex(matrix.index)
                    aligned.loc[eligible] = aligned.ffill()[eligible]
                    source[anchor] = aligned
                reused_series[anchor].loc[eligible] = leg_counts[anchor]
        expiries = OfficialExpiryLookup()
        products = ('CL','CO') if product == 'CL-CO' else (product,)
        known_expiries = []
        for anchor in anchors:
            dates = [expiries.get(p,month_code(anchor)) for p in products]
            dates = [pd.Timestamp(day).date() for day in dates if day is not None and not pd.isna(day)]
            known_expiries.append(min(dates) if dates else None)
        # Pin the month window once, at the start of the requested playback.
        # Expired contracts disappear in place; remaining months never slide left.
        for i, expiry in enumerate(known_expiries):
            if expiry is not None:
                matrix.loc[[stamp.date() > expiry for stamp in matrix.index], anchors[i]] = np.nan
        fixed_front = None
        for stamp, row in matrix.iterrows():
            if stamp.date() < start:
                continue
            minimum = bisect_left(anchors, stamp.year*12+stamp.month-1)
            candidates = [i for i in range(minimum,len(anchors)) if anchors[i] in complete and
                          (stamp.date() <= known_expiries[i] if known_expiries[i] is not None
                           else np.isfinite(row.iloc[i]))]
            if len(candidates):
                fixed_front = candidates[0]
                break
        if fixed_front is None:
            raise ValueError('No complete forward curves inside the requested dates.')
        valid_dates = [stamp for stamp, row in matrix.iterrows()
                       if np.isfinite(row.iloc[fixed_front:fixed_front+horizon].to_numpy(dtype=float)).any()]
        fronts = [fixed_front] * len(valid_dates)
        matrix = matrix.loc[valid_dates]
        frame_rows = [i for i, stamp in enumerate(matrix.index) if
                      (local_start<=stamp<=local_stop if intraday else start<=stamp.date()<=end)]
        if not frame_rows:
            raise ValueError('No complete forward curves inside the requested dates.')
        visible_values = []
        for row in frame_rows:
            front = fronts[row]
            for earlier in range(max(0, row-2), row+1):
                values = matrix.iloc[earlier, front:front+horizon].to_numpy(dtype=float)
                visible_values.extend(values[np.isfinite(values)])
        low, high = float(min(visible_values)), float(max(visible_values))
        padding = max((high-low)*.06, .01)
        timestamp_label = lambda stamp: stamp.strftime('%Y-%m-%d %H:%M %Z') if intraday else stamp.date().isoformat()
        result = dict(product=product, kind=kind, structure=expression or KINDS[kind], gap=gap, horizon=horizon,
                    timeframe=timeframe, timeframe_label=f'{minutes} min' if intraday else 'Daily settlement',
                    source='Stored minute prices' if intraday else 'SEAC settlements',
                    dates=[timestamp_label(matrix.index[i]) for i in frame_rows],
                    history_dates=[timestamp_label(stamp) for stamp in matrix.index],
                    slider_labels=[matrix.index[i].strftime('%H:%M' if intraday and start==end else '%d %b') for i in frame_rows],
                    frame_rows=frame_rows, fronts=[fronts[i] for i in frame_rows],
                    anchors=[month_code(anchor) for anchor in anchors],
                    labels=[f"{'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()[anchor%12]} {anchor//12}"
                            for anchor in anchors], expressions=expressions,
                    values=[[float(v) if np.isfinite(v) else None for v in row] for row in matrix.to_numpy(dtype=float)],
                    y_range=[low-padding, high+padding])
        if intraday:
            quotes = pd.DataFrame(quote_series).reindex(index=matrix.index,columns=anchors)
            result['quote_times'] = [[int(v) if pd.notna(v) else None for v in row] for row in quotes.to_numpy()]
            result['max_quote_age'] = max_quote_age
            for name, source in [('oldest_leg_times', oldest_series), ('reused_legs', reused_series)]:
                aligned = pd.DataFrame(source).reindex(index=matrix.index, columns=anchors)
                result[name] = [[int(v) if pd.notna(v) else None for v in row] for row in aligned.to_numpy()]
        return result
    finally:
        if owned:
            reader.close()


def empty_movie():
    figure = go.Figure().update_layout(template='plotly_dark', paper_bgcolor='#161616', plot_bgcolor='#161616',
        height=900, margin=dict(l=65,r=25,t=80,b=75), xaxis_title='Contract expiry', yaxis_title='Price')
    figure.add_annotation(text='Select a contract and load the curve',showarrow=False,x=.5,y=.5,xref='paper',yref='paper')
    return figure


def layout():
    end = pd.Timestamp.now(tz='Europe/London').date()
    def field(label, component):
        if hasattr(component, 'persistence') or 'persistence' in component._prop_names:
            component.persistence = 'curve-horizon-16-v1' if component.id=='movie-horizon' else 'curve-movie-v1'
            component.persistence_type = 'local'
        return html.Label([label,component])
    return html.Main([
        dcc.Location(id='movie-url',refresh=False),
        dcc.Store(id='movie-link'),dcc.Store(id='movie-link-loaded'),
        html.H3('Forward Curve Playback'),
        html.Div([
            field('Product', dcc.Dropdown(id='movie-product', options=[{'label':'BOX' if p=='CL-CO' else p,'value':p} for p in PRODUCTS],value='CL',clearable=False)),
            field('Timeframe',dcc.Dropdown(id='playback-timeframe',options=[{'label':'Daily settlement' if key=='daily' else f'{value} min','value':key}
                                                                         for key,value in TIMEFRAMES.items()],value='daily',clearable=False,searchable=False)),
            html.Label(['Date range',dcc.DatePickerRange(id='movie-dates',start_date=(pd.Timestamp(end)-pd.Timedelta(days=90)).date(),end_date=end,display_format='DD MMM YY')]),
            field('Contracts shown',dcc.Input(id='movie-horizon',type='number',min=1,max=FORWARD_CONTRACT_LIMIT,step=1,value=FORWARD_CONTRACT_LIMIT)),
            html.Button('Load curve',id='movie-load',n_clicks=0,className='primary'),
            html.Span('Select a timeframe and load the curve.',id='movie-status',role='status'),
        ],className='movie-controls'),
        html.Div(id='movie-link-status',role='alert'),
        selector.layout(),
        html.Code(id='movie-selection'),
        dcc.Store(id='movie-date-settings',storage_type='local'),
        dcc.Store(id='movie-playing',data=False),dcc.Interval(id='movie-clock',interval=500,disabled=True),
        html.Div([
            html.Button('Previous',id='movie-prev',n_clicks=0,disabled=True),
            html.Button('Play',id='movie-play',n_clicks=0,disabled=True,className='primary'),
            html.Button('Next',id='movie-next',n_clicks=0,disabled=True),
            field('Speed',dcc.Dropdown(id='movie-speed',options=[{'label':label,'value':value} for label,value in [('0.5×',1000),('1×',500),('2×',250),('4×',125)]],value=500,clearable=False,searchable=False)),
            dcc.Checklist(id='movie-loop',options=[{'label':'Loop','value':'loop'}],value=[],inline=True,persistence=True,persistence_type='local'),
            dcc.Checklist(id='movie-axis',options=[{'label':'Fixed price axis','value':'fixed'}],value=['fixed'],inline=True,persistence=True,persistence_type='local'),
            html.Strong('Load a curve to begin',id='movie-date-label'),
        ],className='movie-transport'),
        dcc.Slider(id='movie-frame',min=0,max=1,step=1,value=0,marks={},disabled=True,updatemode='drag'),
        dcc.Loading(html.Div([dcc.Store(id='movie-data'),dcc.Graph(id='movie-chart',figure=empty_movie(),config={'displaylogo':False,'scrollZoom':True},responsive=True,style={'height':'900px','width':'100%'})])),
    ],className='movie-app')


@app.callback(Output('movie-product','value'),Output(selector.ids['load'],'data'),
              Output('movie-horizon','value'),Output('movie-link','data'),
              Output('playback-timeframe','value'),Output('movie-link-status','children'),
              Input('movie-url','search'))
def load_playback_link(search):
    try:
        linked = read_playback_link(search)
        if linked is None:
            return (no_update,)*6
        linked = {**linked,'token':uuid4().hex}
        exposure = parse_structure(full_structure(linked['product'],linked['expression'])).exposures()
        timeframe = 'daily' if not np.isclose(sum(exposure.values()),0) else no_update
        return (linked['product'],{**linked,'open_editor':False},linked['contracts'] or no_update,
                linked,timeframe,'')
    except (ValueError,TypeError,KeyError) as error:
        return no_update,no_update,no_update,no_update,no_update,f'Cannot open playback link: {error}'


@app.callback(Output('movie-load','n_clicks'),Output('movie-link-loaded','data'),
              Input(selector.ids['result'],'data'),Input('movie-link','data'),Input('playback-timeframe','value'),
              State('movie-link-loaded','data'),State('movie-load','n_clicks'),prevent_initial_call=True)
def load_linked_curve(selection,linked,timeframe,loaded,clicks):
    if not selection or not linked or loaded==linked['token'] or selection.get('product')!=linked['product']:
        return no_update,no_update
    try:
        actual = parse_structure(full_structure(linked['product'],selection.get('expression',''))).exposures()
        expected = parse_structure(full_structure(linked['product'],linked['expression'])).exposures()
    except (ValueError,TypeError,KeyError):
        return no_update,no_update
    if actual!=expected or (not np.isclose(sum(expected.values()),0) and timeframe!='daily'):
        return no_update,no_update
    return (clicks or 0)+1,linked['token']


@app.callback(Output('movie-data','data'),Output('movie-frame','max'),Output('movie-frame','marks'),Output('movie-status','children'),
              Input('movie-load','n_clicks'),State(selector.ids['result'],'data'),
              State('movie-dates','start_date'),State('movie-dates','end_date'),State('movie-horizon','value'),State('playback-timeframe','value'),
              prevent_initial_call=True,running=[(Output('movie-load','disabled'),True,False)])
def load_movie(clicks,selection,start,end,horizon,timeframe='daily'):
    try:
        if not selection or not selection.get('expression'):
            raise ValueError('Select a contract above first.')
        data = dict(load_curve_movie(selection['product'],'MS',1,start,end,horizon,expression=selection['expression'],timeframe=timeframe,max_quote_age=5))
        data['revision'] = uuid4().hex
        count = len(data['dates'])
        ticks = sorted({round(i*(count-1)/7) for i in range(8)})
        labels = data.get('slider_labels') or [pd.Timestamp(day).strftime('%d %b') for day in data['dates']]
        marks = {i: {'label':labels[i],'style':{'fontSize':'10px'}} for i in ticks}
        return data,count-1,marks,f"{count:,} frames · {data['dates'][0]} to {data['dates'][-1]} · {data.get('timeframe_label','Daily settlement')}"
    except (ValueError,TypeError,OSError,RuntimeError,duckdb.Error) as error:
        return no_update,no_update,no_update,str(error)


app.clientside_callback(
    """function(start,end,saved) {
        const n=window.dash_clientside.no_update;
        const changes=window.dash_clientside.callback_context.triggered||[];
        if (!changes.some(x=>x.prop_id && x.prop_id!=='.') && saved) return [saved.start_date,saved.end_date,n];
        return [n,n,{start_date:start,end_date:end}];
    }""",
    Output('movie-dates','start_date'),Output('movie-dates','end_date'),Output('movie-date-settings','data'),
    Input('movie-dates','start_date'),Input('movie-dates','end_date'),State('movie-date-settings','data'))

app.clientside_callback("function(speed){return Number(speed)||500;}",Output('movie-clock','interval'),Input('movie-speed','value'))

app.clientside_callback(
    """function(play,prev,next,tick,data,index,playing,loop) {
        if (!data || !data.dates.length) return [0,false,'Play',true];
        const changes=window.dash_clientside.callback_context.triggered||[];
        const id=(changes[0]?.prop_id||'').split('.')[0];
        const last=data.dates.length-1;
        index=Math.max(0,Math.min(last,Number(index)||0));
        if (id==='movie-data') {index=0;playing=false;}
        else if (id==='movie-play') {playing=!playing;if(playing&&index===last)index=0;}
        else if (id==='movie-prev') {index=Math.max(0,index-1);playing=false;}
        else if (id==='movie-next') {index=Math.min(last,index+1);playing=false;}
        else if (id==='movie-frame') playing=false;
        else if (id==='movie-clock' && playing) {
            if(index<last) index++;
            else if((loop||[]).includes('loop'))index=0;
            else playing=false;
            if(index===last && !(loop||[]).includes('loop'))playing=false;
        }
        if(last===0)playing=false;
        return [index,Boolean(playing),playing?'Pause':'Play',!playing];
    }""",
    Output('movie-frame','value'),Output('movie-playing','data'),Output('movie-play','children'),Output('movie-clock','disabled'),
    Input('movie-play','n_clicks'),Input('movie-prev','n_clicks'),Input('movie-next','n_clicks'),Input('movie-clock','n_intervals'),
    Input('movie-data','data'),Input('movie-frame','value'),State('movie-playing','data'),State('movie-loop','value'))

app.clientside_callback(
    """function(data,index,axis,speed) {
        const n=window.dash_clientside.no_update;
        if(!data || !data.dates.length)return [n,'Load a curve to begin',true,true,true,true,false,n];
        index=Math.max(0,Math.min(data.dates.length-1,Number(index)||0));
        const row=data.frame_rows[index],front=data.fronts[index],end=front+data.horizon;
        const labels=data.labels.slice(front,end),x=labels.map((_,i)=>i);
        const intraday=data.timeframe && data.timeframe!=='daily';
        const quoteFormat=new Intl.DateTimeFormat('en-GB',{timeZone:'Europe/London',year:'numeric',month:'short',day:'2-digit',hour:'2-digit',minute:'2-digit',timeZoneName:'short'});
        const colors=['rgba(203,213,225,.35)','rgba(148,163,184,.80)','#38bdf8'];
        const traces=[2,1,0].map((ago,j)=>{
            const r=row-ago,date=r>=0?data.history_dates[r]:null;
            return {type:'scatter',uid:'curve-'+ago,mode:'lines+markers',x:x,y:r>=0?data.values[r].slice(front,end):x.map(()=>null),
                name:date||'Earlier settlement unavailable',connectgaps:false,
                customdata:labels.map((label,i)=>{
                    const quote=r>=0?data.quote_times?.[r]?.[front+i]:null;
                    const recorded=r>=0?data.values[r][front+i]:null;
                    const oldest=r>=0?data.oldest_leg_times?.[r]?.[front+i]:null;
                    const reused=r>=0?data.reused_legs?.[r]?.[front+i]:null;
                    const provenance=oldest!=null?'Oldest leg '+quoteFormat.format(new Date(oldest*1000))+'<br>Earlier leg quotes used: '+(reused||0):'';
                    return [label,data.expressions[front+i],date||'Unavailable',quote!=null?quoteFormat.format(new Date(quote*1000)):'Unavailable',recorded,provenance];
                }),
                line:{color:colors[j],width:ago===0?2.5:1.5},marker:{size:ago===0?6:4,color:colors[j]},
                hovertemplate:intraday?'%{customdata[0]}<br>%{customdata[1]}<br>Interval close %{customdata[2]}<br>Quote %{customdata[3]}<br>%{customdata[5]}<br>Price %{customdata[4]:.2f}<extra></extra>':
                    '%{customdata[0]}<br>%{customdata[1]}<br>Date %{customdata[2]}<br>Settlement %{customdata[4]:.2f}<extra></extra>'};
        });
        const fixed=(axis||[]).includes('fixed');
        const revision=data.revision||data.dates.join('|')+data.structure;
        const graph=document.querySelector('#movie-chart .js-plotly-plot');
        const same=graph?._fullLayout && graph.layout.meta?.revision===revision;
        // Tween matching recorded points only. Contract rolls, missing-point
        // changes and large seeks snap directly, avoiding fabricated continuity.
        const adjacent=same && Math.abs(Number(graph.layout.meta.frame)-index)===1;
        const matching=adjacent && graph.data.length===traces.length && traces.every((trace,j)=>{
            const old=graph.data[j];
            return old.y.length===trace.y.length && trace.y.every((value,i)=>
                (value==null)===(old.y[i]==null) && old.customdata?.[i]?.[1]===trace.customdata[i][1]);
        });
        const duration=matching?Math.max(50,Math.round((Number(speed)||500)*.8)):0;
        const animation={mode:'immediate',fromcurrent:true,frame:{duration:duration,redraw:true},
                         transition:{duration:duration,easing:'linear'}};
        const oldX=same?graph._fullLayout.xaxis:null,oldY=same?graph._fullLayout.yaxis:null;
        const xRange=oldX?.range?.slice()||[-.5,Math.max(.5,labels.length-.5)];
        const keepY=same && graph.layout.meta.axis_mode===fixed && oldY?.autorange===false;
        const yRange=keepY?oldY.range.slice():(fixed?data.y_range:null);
        const figure={data:traces,layout:{height:900,paper_bgcolor:'#161616',plot_bgcolor:'#161616',
            font:{color:'#ddd'},title:{text:(data.product==='CL-CO'?'BOX':data.product)+' '+data.structure+' · '+(data.timeframe_label||'Daily settlement')+' · '+data.dates[index]},
            uirevision:revision,margin:{l:65,r:25,t:90,b:85},hovermode:'closest',legend:{orientation:'h',y:1.02},
            xaxis:{title:{text:'Contract expiry'},range:xRange,autorange:false,uirevision:revision,tickmode:'array',
                tickvals:x,ticktext:labels,tickangle:-35,gridcolor:'#303030',fixedrange:false},
            yaxis:{title:{text:intraday?'Price':'Settlement price'},tickformat:'.2f',hoverformat:'.2f',gridcolor:'#303030',
                uirevision:revision+':'+fixed,autorange:yRange===null,...(yRange?{range:yRange}:{})},
            meta:{frame:index,date:data.dates[index],frames:data.dates.length,source:data.source||'SEAC settlements',timeframe:data.timeframe||'daily',revision:revision,axis_mode:fixed}}};
        return [figure,data.dates[index]+' · '+(index+1)+' / '+data.dates.length,false,false,false,false,Boolean(matching),animation];
    }""",
    Output('movie-chart','figure'),Output('movie-date-label','children'),Output('movie-play','disabled'),
    Output('movie-prev','disabled'),Output('movie-next','disabled'),Output('movie-frame','disabled'),
    Output('movie-chart','animate'),Output('movie-chart','animation_options'),
    Input('movie-data','data'),Input('movie-frame','value'),Input('movie-axis','value'),Input('movie-speed','value'))


@app.callback(Output('movie-selection','children'),Input(selector.ids['result'],'data'))
def selected_contract(selection):
    return f"{selection['product']} {selection['expression']}" if selection and selection.get('expression') else 'Select a contract above'


selector.register(app)
app.layout = layout

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port',type=int,default=8063)
    args = parser.parse_args()
    app.run(host='127.0.0.1',port=args.port,debug=False)
