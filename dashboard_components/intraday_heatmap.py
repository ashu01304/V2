"""Date-by-window heatmap shared rendering and explicit snapshot loading."""

import pandas as pd
from dash import ClientsideFunction, Input, Output, State, ctx, dcc, html

from analysis.intraday_heatmap import TIMEFRAMES, bounds, build_heatmap
from analysis.intraday_patterns import DEFAULT_TICKS, whole
from market_data.intraday_heatmap import load_stored
from .minute_charts import DATA_ERRORS

SETTINGS = ('tick',)


def control(label, component, **kwargs):
    return html.Label([html.Span(label), component], className='research-field', **kwargs)


def tab(label, value):
    return dcc.Tab(label=label, value=value, className='research-tab', selected_className='research-tab-selected',
        style={'backgroundColor': '#191919', 'color': '#999999', 'border': '1px solid #363636'},
        selected_style={'backgroundColor': '#292929', 'color': '#e5e5e5', 'border': '1px solid #454545', 'borderTop': '2px solid #5caa74'})


def heatmap_layout():
    return html.Div([
        dcc.Store(id='heatmap-snapshot'),
        dcc.Store(id='heatmap-load-request', data=0),
        dcc.Interval(id='heatmap-clock', interval=15_000),
        html.Div([
            control('Time window', dcc.Dropdown([{'label': '1 hour' if m == 60 else f'{m} minutes', 'value': m} for m in TIMEFRAMES],
                30, id='heatmap-interval', clearable=False)),
            control('Tick size', dcc.Input(id='heatmap-tick', type='number', min=.000001, value=.01, debounce=True)),
        ], className='research-controls'),
        html.Div([
            html.Div(['Time range ', html.Span(id='heatmap-time-label')], className='heatmap-range-label'),
            dcc.RangeSlider(id='heatmap-time-range', min=0, max=1440, step=30, value=[0, 1440],
                allowCross=False, pushable=30, updatemode='mouseup',
                marks={0: '00:00', 360: '06:00', 720: '12:00', 1080: '18:00', 1440: '24:00'}),
        ], className='heatmap-time-control'),
        dcc.Loading(html.Div(id='heatmap-status', role='status')),
        html.Div(id='heatmap-matrix', title='Middle-click to load or refresh'),
        html.Section([
            html.H4('Time Window Bias'),
            html.Div([
                control('Max completed trading days', dcc.Input(id='heatmap-bias-days', type='number', min=1, max=30,
                    step=1, value=10, debounce=True), title='Search lookbacks from half this limit up to the full limit. At least half this limit must be valid days.'),
            ], className='research-controls'),
            html.Div(id='heatmap-next-table'),
            html.H4('Best 3 per timeframe'),
            html.Div(id='heatmap-bias-table'),
        ], className='heatmap-bias-panel'),
    ], id='intraday-heatmap-panel', style={'display': 'none'}, className='research-panel', **{'aria-busy': 'false'})


def chart_views(charts):
    return html.Div([
        dcc.Tabs(id='intraday-chart-view', value='prices', children=[tab('Price charts', 'prices'), tab('Date heatmap', 'heatmap')]),
        html.Div(charts, id='intraday-price-charts'), heatmap_layout(),
    ], id='intraday-charts-panel')


def register_heatmap_callbacks(app):
    @app.callback(Output('intraday-price-charts', 'style'), Output('intraday-heatmap-panel', 'style'), Input('intraday-chart-view', 'value'))
    def switch(view):
        return ({'display': 'none'} if view == 'heatmap' else {}, {} if view == 'heatmap' else {'display': 'none'})

    @app.callback(Output('heatmap-tick', 'value'), Input('selected-cell', 'data'))
    def defaults(selection):
        return DEFAULT_TICKS.get((selection or {}).get('symbol'), .01)

    settings = [Input('intraday-days', 'value')] + [Input(f'heatmap-{name}', 'value') for name in SETTINGS]

    @app.callback(Output('heatmap-snapshot', 'data'), Output('heatmap-status', 'children'),
        Input('heatmap-load-request', 'data'), Input('selected-cell', 'data'), *settings,
        Input('heatmap-bias-days', 'value'), State('heatmap-snapshot', 'data'),
        running=[(Output('intraday-heatmap-panel', 'aria-busy'), 'true', 'false')], prevent_initial_call=True)
    def load(clicks, selection, days, tick, bias_days, current):
        if ctx.triggered_id not in ('heatmap-load-request', 'heatmap-bias-days'):
            return None, ''
        if ctx.triggered_id == 'heatmap-bias-days' and not current:
            return None, ''
        if not selection:
            return None, 'Select a contract above first.'
        try:
            days = whole(days, 'Last N days', 1, 30)
            bias_days = whole(bias_days, 'Completed trading days', 1, 30)
            today = pd.Timestamp.now(tz='Europe/London').date()
            params = dict(start_date=str(today-pd.Timedelta(days=days-1)), end_date=str(today),
                          start_time='00:00', end_time='24:00', timezone='Europe/London', max_dates=days)
            _, _, _, _, begin, finish = bounds(**{k: v for k, v in params.items() if k != 'max_dates'})
            history_days = max(days, (bias_days*7+4)//5+10)
            while True:
                history_start = pd.Timestamp(today-pd.Timedelta(days=history_days-1)).tz_localize('Europe/London').tz_convert('UTC')
                frame, info = load_stored(selection, history_start, finish, allow_empty=True)
                local = frame.index.tz_convert('Europe/London')
                completed = frame[(local.date < today) & (local.dayofweek < 5)]
                if len(set(completed.index.tz_convert('Europe/London').date)) >= bias_days or history_days >= 366:
                    break
                history_days = min(366, history_days*2) if len(completed) else 366
            report = build_heatmap(frame, start_date=str(history_start.tz_convert('Europe/London').date()),
                end_date=str(today), interval=5, tick=tick, base_minutes=info['base_minutes'], max_dates=max(days,bias_days+1))
            # Keep endpoints to reaggregate candles, rather than summing tick moves.
            report['rows'] = [dict(date=row['date'], label=row['label'], range_ticks=row['range_ticks'], cells=[
                {key: cell[key] for key in ('open','close','move','state','observed','expected')} for cell in row['cells']])
                for row in report['rows']]
            report.update(today=str(today), source=info['source'], instrument=f"{selection['symbol']} {selection['expression']}")
            report['metadata']['display_start'] = params['start_date']
            report['metadata']['start_date'] = params['start_date']
            visible = [row for row in report['rows'] if row['date'] >= params['start_date']]
            return report, '' if visible else 'No stored prices in this date range.'
        except DATA_ERRORS as error:
            return None, f'Could not load heatmap: {error}'

    app.clientside_callback(
        ClientsideFunction(namespace='intraday_heatmap', function_name='renderNext'),
        Output('heatmap-next-table', 'children'), Input('heatmap-snapshot', 'data'),
        Input('heatmap-bias-days', 'value'), Input('heatmap-time-range', 'value'), Input('heatmap-clock', 'n_intervals'),
    )
    app.clientside_callback(
        ClientsideFunction(namespace='intraday_heatmap', function_name='renderBias'),
        Output('heatmap-bias-table', 'children'), Input('heatmap-snapshot', 'data'),
        Input('heatmap-bias-days', 'value'), Input('heatmap-time-range', 'value'),
    )
    app.clientside_callback(
        ClientsideFunction(namespace='intraday_heatmap', function_name='render'),
        Output('heatmap-matrix', 'children'),
        Input('heatmap-snapshot', 'data'), Input('heatmap-time-range', 'value'), Input('heatmap-interval', 'value'),
    )

    app.clientside_callback(
        ClientsideFunction(namespace='intraday_heatmap', function_name='snapRange'),
        Output('heatmap-time-range', 'step'), Output('heatmap-time-range', 'pushable'),
        Output('heatmap-time-range', 'value'), Input('heatmap-interval', 'value'),
        State('heatmap-time-range', 'value'),
    )
    app.clientside_callback(
        ClientsideFunction(namespace='intraday_heatmap', function_name='rangeLabel'),
        Output('heatmap-time-label', 'children'), Input('heatmap-time-range', 'value'),
    )
