"""Analysis and prediction tabs for the local intraday dashboard."""

from collections import OrderedDict
from threading import Lock
from uuid import uuid4

from dash import Input, Output, State, ctx, dash_table, dcc, html

from analysis.intraday_patterns import DEFAULT_TICKS, HORIZONS, METHODS, TIMEFRAMES, WINDOWS, build_report, whole
from analysis.intraday_pattern_plots import chart, distribution_figure, method_figure, outcome_figure
from dashboard_components.minute_charts import DATA_ERRORS, GRAPH_CONFIG
from market_data.workflow_client import load_session_minutes

_reports = OrderedDict()
_lock = Lock()
SETTINGS = ('research-days', 'research-timeframe', 'research-tick', 'research-lag', 'research-slot',
            'research-movement', 'research-streak', 'research-similarity')
NOTES = {
    'autocorrelation': 'Correlation of candle close-to-close changes. Lag 1 means one candle, lag 20 means twenty candles of the selected timeframe. Green indicates continuation; red indicates reversal. '
                       'The grey pointwise band is descriptive; use the corrected validation evidence in Prediction to assess a rule.',
    'time': 'Each cell measures future candles from a candle close at that clock slot. Chicago clock; Monday–Friday refer to trading-session dates. '
            'Blank cells have no usable held-out samples. Click a cell for outcomes.',
    'matching': 'Four shape templates per window are learned on discovery data only. Matches use start-normalised, scale-normalised shapes. '
                'Grey lines are held-out historical matches. White shows the latest matching pattern, or a labelled discovery reference when there is no latest match.',
    'conditional': 'Thresholds mean at least that many ticks, upwards or downwards, over the displayed number of candles. '
                   'Colour shows the held-out reversal rate, with unchanged outcomes retained in the denominator. Click a cell to inspect its distribution.',
    'consecutive': 'A signal occurs when a run first reaches the exact number of rising or falling candle closes. An unchanged close resets the run. '
                   'Outcomes are reversal, continuation or unchanged; the selected horizon determines what happens next.',
}


def control(label, component, **kwargs):
    return html.Label([html.Span(label), component], className='research-field', **kwargs)


def tab(label, value):
    return dcc.Tab(label=label, value=value, className='research-tab', selected_className='research-tab-selected',
                   style={'backgroundColor': '#191919', 'color': '#999999', 'border': '1px solid #363636'},
                   selected_style={'backgroundColor': '#292929', 'color': '#e5e5e5', 'border': '1px solid #454545', 'borderTop': '2px solid #5caa74'})


def dashboard_tabs():
    return dcc.Tabs(id='intraday-tabs', value='charts', children=[tab('Charts', 'charts'), tab('Analysis', 'analysis'),
                                                                tab('Prediction', 'prediction')], className='research-tabs')


def controls_layout():
    return html.Div([
        dcc.Store(id='research-report'),
        html.Div([
            control('History (calendar days)', dcc.Input(id='research-days', type='number', min=8, max=365, step=1, value=90, debounce=True)),
            control('Analysis timeframe', dcc.Dropdown([{'label': f'{m} minutes', 'value': m} for m in TIMEFRAMES], 5,
                id='research-timeframe', clearable=False, searchable=False)),
            control('Tick size', dcc.Input(id='research-tick', type='number', min=.000001, value=.01, debounce=True)),
            control('Maximum lag (candles)', dcc.Input(id='research-lag', type='number', min=1, max=120, step=1, value=20, debounce=True)),
            control('Time slots (clock minutes)', dcc.Dropdown([{'label': f'{m} minutes', 'value': m} for m in TIMEFRAMES], 30,
                                             id='research-slot', clearable=False, searchable=False)),
            control('Movement grid, max ticks', dcc.Input(id='research-movement', type='number', min=2, max=40, step=2, value=12, debounce=True)),
            control('Maximum streak (candles)', dcc.Input(id='research-streak', type='number', min=2, max=10, step=1, value=10, debounce=True)),
            control('Shape similarity', dcc.Input(id='research-similarity', type='number', min=.5, max=.99, step=.01, value=.85, debounce=True)),
            html.Button('Run analysis', id='research-run', n_clicks=0, className='research-run'),
        ], className='research-controls'),
        html.P(id='research-timeframe-note', className='research-explanation'),
        dcc.Loading(html.Div('Select a contract, then run analysis.', id='research-status', role='status'), type='dot'),
        html.Details([
            html.Summary('How results are validated'),
            html.P('Earlier 70% of trading sessions discover rules and select their predicted direction. Later sessions validate them. '
                   'Only complete, closed OHLC candles are analysed. Each rule uses non-overlapping input/outcome windows. '
                   'Scheduled session/weekend breaks may join consecutive trading candles; missing candles and the validation split are never bridged. '
                   'Hit rates include unchanged outcomes as misses. Evidence compares session hit rates with that session’s unconditional direction rate, '
                   'using a one-sided t approximation for mean session lift, then corrects across all screened rule/horizon pairs. '
                   'Supported requires at least 20 held-out events across 10 sessions and adjusted p ≤ 0.05. This approximation treats sessions as independent.'),
            html.P('All results describe the displayed data snapshot. Filtering and ranking spend the validation period: '
                   'confirm discoveries on later, untouched data before relying on them. Average movement is a price change in ticks, with no costs or execution assumptions.'),
        ], className='research-notes'),
    ], id='research-controls-panel', style={'display': 'none'}, className='research-panel')


def analysis_layout():
    return html.Div([
        dcc.Tabs(id='research-method', value='autocorrelation', children=[
            tab(label, key)
            for key, label in METHODS.items()
        ], className='research-tabs'),
        html.Div([
            control('Outcome horizon (candles)', dcc.Dropdown([{'label': f'{m} candles', 'value': m} for m in HORIZONS], 3,
                                                   id='research-analysis-horizon', clearable=False, searchable=False)),
            control('Initial direction', dcc.Dropdown([{'label': 'Upward', 'value': 1}, {'label': 'Downward', 'value': -1}],
                                                     1, id='research-side', clearable=False, searchable=False), id='research-side-field'),
            control('Heatmap colour', dcc.Dropdown([{'label': 'Average movement', 'value': 'mean'},
                {'label': 'Upward probability', 'value': 'up'}, {'label': 'Volatility (SD)', 'value': 'std'}], 'mean',
                id='research-metric', clearable=False, searchable=False), id='research-metric-field'),
            control('Reference window (candles)', dcc.Dropdown([{'label': f'{m} candles', 'value': m} for m in WINDOWS], 5,
                id='research-match-window', clearable=False, searchable=False), id='research-window-field'),
        ], className='research-controls'),
        html.Div(dcc.Loading(dcc.Graph(id='research-analysis-chart', figure=chart(message='Run analysis to explore the five methods.'),
                              config=GRAPH_CONFIG, responsive=True, style={'height': '510px', 'width': '100%'})), className='research-chart-card'),
        html.P(id='research-method-note', className='research-explanation research-chart-note'),
        html.Div(id='research-inspector'),
    ], id='intraday-analysis-panel', style={'display': 'none'}, className='research-panel')


TABLE_COLUMNS = [('Method', 'method_name'), ('Detected pattern', 'pattern'), ('Prediction', 'direction'),
                 ('Horizon (candles)', 'horizon'), ('Accuracy %', 'accuracy'), ('Avg move (ticks)', 'mean'), ('Samples', 'samples')]


def prediction_layout():
    return html.Div([
        html.Div([
            control('Method', dcc.Dropdown([{'label': 'All methods', 'value': 'all'}] +
                [{'label': label, 'value': key} for key, label in METHODS.items()], 'all', id='research-filter-method', clearable=False)),
            control('Prediction horizon (candles)', dcc.Dropdown([{'label': f'{m} candles', 'value': m} for m in HORIZONS], 3,
                id='research-filter-horizon', clearable=False, searchable=False)),
            control('Minimum accuracy %', dcc.Input(id='research-filter-accuracy', type='number', min=0, max=100, value=0, debounce=True)),
            control('Minimum holdout samples', dcc.Input(id='research-filter-samples', type='number', min=0, step=1, value=5, debounce=True)),
            dcc.Checklist([{'label': ' Latest matching patterns only', 'value': 'active'},
                           {'label': ' Supported evidence only', 'value': 'supported'}], ['active'], id='research-filter-flags'),
        ], className='research-controls'),
        html.P(id='research-prediction-summary', className='research-explanation'),
        dash_table.DataTable(id='research-pattern-table', columns=[
            {'name': label, 'id': key, 'type': 'numeric' if key in ('horizon', 'accuracy', 'mean', 'samples', 'q') else 'text',
             **({'format': {'specifier': '.3g'}} if key == 'q' else {})}
            for label, key in TABLE_COLUMNS], data=[], row_selectable='single', selected_row_ids=[], selected_rows=[],
            sort_action='native', page_action='native', page_size=8, style_as_list_view=True,
            style_table={'overflowX': 'auto'}, style_header={'backgroundColor': '#171717', 'color': '#dedede', 'fontWeight': '600'},
            style_cell={'backgroundColor': '#171717', 'color': '#cccccc', 'border': 'none', 'borderBottom': '1px solid #303030',
                        'fontFamily': 'Segoe UI, sans-serif', 'fontSize': 12, 'padding': '10px 8px', 'textAlign': 'left',
                        'whiteSpace': 'normal', 'minWidth': 85, 'maxWidth': 280},
            style_data_conditional=[{'if': {'column_id': 'direction', 'filter_query': '{direction} = "Up"'}, 'color': '#70ba87'},
                                    {'if': {'column_id': 'direction', 'filter_query': '{direction} = "Down"'}, 'color': '#db8177'},
                                    {'if': {'state': 'selected'}, 'backgroundColor': '#292929', 'border': '1px solid #555555'}]),
        html.Div(id='research-pattern-status', className='research-pattern-status'),
        html.Div(dcc.Loading(dcc.Graph(id='research-outcome-chart', figure=chart(message='Select a pattern to inspect its outcomes.'),
                              config=GRAPH_CONFIG, responsive=True, style={'height': '510px', 'width': '100%'})), className='research-chart-card'),
        html.Details([html.Summary('Pattern statistics and validation'),
            html.Div(id='research-pattern-stats', className='research-stat-grid'),
            html.Div(id='research-pattern-periods', className='research-explanation')], className='research-details'),
    ], id='intraday-prediction-panel', style={'display': 'none'}, className='research-panel')


def _report(store, selection):
    if not store or store.get('selection') != selection:
        return None
    with _lock:
        return _reports.get(store.get('token'))


def metric_cards(row):
    def value(key, suffix='', digits=1):
        return f"{row[key]:.{digits}f}{suffix}" if row.get(key) is not None else '—'
    pairs = [('Held-out occurrences', str(row['samples'])), ('Up / Down / Unchanged',
              f"{value('up', '%')} / {value('down', '%')} / {value('flat', '%')}"),
             ('Average / Median ticks', f"{value('mean', digits=2)} / {value('median', digits=2)}"),
             ('Standard deviation (ticks)', value('std', digits=2)),
             ('Discovery / Holdout accuracy', f"{value('train_accuracy', '%')} / {value('accuracy', '%')}"),
             ('Session hit-rate lift', value('lift', ' pp'))]
    return [html.Div([html.Small(label), html.Strong(text)], className='research-stat') for label, text in pairs]


def clicked_pattern(report, method, horizon, side, point):
    """Heatmap clickData may omit customdata; identify cells by displayed axes."""
    rows = [r for r in report.rows if r['method'] == method and r['horizon'] == horizon]
    try:
        if method == 'conditional':
            duration, threshold = int(str(point['x']).split()[0]), int(str(point['y']).split()[0])
            return next((r for r in rows if r['side'] == side and r['duration'] == duration and r['threshold'] == threshold), None)
        if method == 'time':
            hour, minute = map(int, point['x'].split(':'))
            slot = (hour * 60 + minute - 17 * 60) % 1440
            day = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri'].index(point['y'])
            return next((r for r in rows if r['slot'] == slot and r['day'] == day), None)
        if method == 'consecutive':
            return next((r for r in rows if r['side'] == side and r['streak'] == int(point['x'])), None)
    except (KeyError, ValueError, TypeError):
        return None
    return None


def register_research_callbacks(app):
    @app.callback(Output('research-slot', 'options'), Output('research-slot', 'value'),
                  Input('research-timeframe', 'value'), State('research-slot', 'value'))
    def compatible_slots(timeframe, current):
        if timeframe not in TIMEFRAMES:
            return [], None
        values = [m for m in TIMEFRAMES if m >= timeframe and m % timeframe == 0]
        return [{'label': f'{m} minutes', 'value': m} for m in values], current if current in values else values[0]

    @app.callback(Output('research-timeframe-note', 'children'), Input('research-timeframe', 'value'), Input('research-lag', 'value'))
    def timeframe_note(timeframe, lag):
        if timeframe not in TIMEFRAMES:
            return 'Choose a 5, 15, 30, 60 or 120-minute candle timeframe.'
        span = f'{lag} candles = {lag * timeframe:g} trading minutes' if lag is not None else 'Lag is counted in candles'
        return (f'{timeframe}-minute OHLC candles · {span}. All analysis uses candle closes. '
                'Only complete, closed candles are included; scheduled session breaks can extend elapsed time.')

    @app.callback(Output('intraday-charts-panel', 'style'), Output('intraday-analysis-panel', 'style'),
                  Output('intraday-prediction-panel', 'style'), Output('research-controls-panel', 'style'),
                  Input('intraday-tabs', 'value'))
    def switch_tab(tab):
        return tuple({'display': 'block' if tab == name else 'none'} for name in ('charts', 'analysis', 'prediction')) + (
            {'display': 'none' if tab == 'charts' else 'block'},)

    @app.callback(Output('research-tick', 'value'), Input('selected-cell', 'data'))
    def product_tick(selection):
        return DEFAULT_TICKS.get((selection or {}).get('symbol'), .01)

    @app.callback(Output('research-report', 'data'), Output('research-status', 'children'),
                  Input('research-run', 'n_clicks'), Input('selected-cell', 'data'),
                  *[Input(name, 'value') for name in SETTINGS], prevent_initial_call=True,
                  running=[(Output('research-run', 'disabled'), True, False)])
    def run_analysis(clicks, selection, days, timeframe, tick, lag, slot, movement, streak, similarity):
        if ctx.triggered_id != 'research-run':
            return None, 'Select a contract and run analysis.' if not selection else 'Run analysis to apply this contract and these settings.'
        if not selection:
            return None, 'Select a contract first.'
        try:
            days = whole(days, 'History days', 8, 365)
            minutes = load_session_minutes(selection['symbol'], selection['expression'], days)
            report = build_report(minutes, timeframe=timeframe, tick=tick, max_lag=lag, slot=slot,
                                  max_ticks=movement, max_streak=streak, similarity=similarity)
        except DATA_ERRORS as error:
            return None, str(error)
        token = uuid4().hex
        with _lock:
            _reports[token] = report
            while len(_reports) > 4:
                _reports.popitem(last=False)
        meta = report.metadata
        status = (f"{selection['symbol']} {selection['expression']} · {meta['observations']:,} complete {meta['timeframe']}-minute candles "
                  f"from {meta['source_minutes']:,} source minutes · {meta['discarded_candles']:,} incomplete/partial candles excluded · "
                  f"{meta['train_sessions']} discovery / {meta['test_sessions']} validation sessions · "
                  f"{meta['hypotheses']:,} rule/horizon pairs · snapshot {meta['last']} · {meta['supported']} supported.")
        if meta['longest_run'] < lag + max(HORIZONS) + 1:
            status += (f" Longest uninterrupted run: {meta['longest_run']} candles; "
                       'longer lags/windows may have no usable samples.')
        return {'token': token, 'selection': selection, 'metadata': meta}, status

    @app.callback(Output('research-analysis-chart', 'figure'), Output('research-method-note', 'children'),
                  Output('research-side-field', 'style'), Output('research-metric-field', 'style'), Output('research-window-field', 'style'),
                  Input('research-report', 'data'), Input('selected-cell', 'data'), Input('research-method', 'value'),
                  Input('research-analysis-horizon', 'value'), Input('research-side', 'value'),
                  Input('research-metric', 'value'), Input('research-match-window', 'value'))
    def draw_method(store, selection, method, horizon, side, metric, window):
        report = _report(store, selection)
        return (method_figure(report, method, horizon, side, metric, window), NOTES[method],
                {'display': 'flex' if method in ('conditional', 'consecutive') else 'none'},
                {'display': 'flex' if method == 'time' else 'none'},
                {'display': 'flex' if method == 'matching' else 'none'})

    @app.callback(Output('research-inspector', 'children'), Input('research-analysis-chart', 'clickData'),
                  Input('research-report', 'data'), Input('research-method', 'value'), Input('research-analysis-horizon', 'value'),
                  Input('research-side', 'value'), Input('research-metric', 'value'), Input('selected-cell', 'data'))
    def inspect(click, store, method, horizon, side, metric, selection):
        if ctx.triggered_id != 'research-analysis-chart' or not click or method not in ('conditional', 'time', 'consecutive'):
            return ''
        report = _report(store, selection)
        row = clicked_pattern(report, method, horizon, side, click.get('points', [{}])[0]) if report else None
        if row is None:
            return ''
        return [html.H4(f"{row['pattern']} · discovery-selected direction: {row['direction']}"),
                html.Div(metric_cards(row), className='research-stat-grid'),
                html.Div(dcc.Graph(figure=distribution_figure(report, row), config=GRAPH_CONFIG,
                                  style={'height': '300px', 'width': '100%'}), className='research-chart-card'),
                html.P(f"{row['status']} · adjusted p {row['q']:.4f}. Validation blocks: {row['consistency']}", className='research-explanation')]

    @app.callback(Output('research-pattern-table', 'data'), Output('research-pattern-table', 'selected_row_ids'),
                  Output('research-pattern-table', 'selected_rows'), Output('research-pattern-table', 'active_cell'),
                  Output('research-prediction-summary', 'children'), Input('research-report', 'data'),
                  Input('selected-cell', 'data'), Input('research-filter-method', 'value'), Input('research-filter-horizon', 'value'),
                  Input('research-filter-accuracy', 'value'), Input('research-filter-samples', 'value'), Input('research-filter-flags', 'value'))
    def filter_patterns(store, selection, method, horizon, accuracy, samples, flags):
        report = _report(store, selection)
        if report is None:
            return [], [], [], None, 'Run analysis for the selected contract. If a stored report expired, run it again.'
        rows = [r for r in report.rows if r['horizon'] == horizon and (method == 'all' or r['method'] == method)
                and (r['accuracy'] or 0) >= (accuracy or 0) and r['samples'] >= (samples or 0)
                and ('active' not in (flags or []) or r['active']) and ('supported' not in (flags or []) or r['supported'])]
        rows.sort(key=lambda r: (not r['supported'], r['q'], -(r['lift'] or 0), -r['samples']))
        data = [{**{key: row.get(key) for _, key in TABLE_COLUMNS}, 'id': row['id'],
                 'method_name': METHODS[row['method']], 'active_label': 'Yes' if row['active'] else 'No',
                 'accuracy': round(row['accuracy'], 1) if row['accuracy'] is not None else None,
                 'mean': round(row['mean'], 3) if row['mean'] is not None else None} for row in rows]
        supported = sum(r['supported'] and r['active'] for r in rows)
        text = f"{len(rows)} patterns shown · ranked by corrected validation evidence. "
        text += f'{supported} supported patterns match the latest closed candle.' if supported else 'No supported current signal at this horizon; exploratory rows are historical tendencies.'
        if not rows:
            text += ' Lower the sample/accuracy filters or switch off “Latest matching patterns only” to inspect history.'
        return data, [data[0]['id']] if data else [], [0] if data else [], None, text

    app.clientside_callback(
        """function(cell, data) {
            const skip = window.dash_clientside.no_update;
            if (!cell || !cell.row_id) return [skip, skip];
            const index = (data || []).findIndex(row => row.id === cell.row_id);
            return index < 0 ? [skip, skip] : [[cell.row_id], [index]];
        }""",
        Output('research-pattern-table', 'selected_row_ids', allow_duplicate=True),
        Output('research-pattern-table', 'selected_rows', allow_duplicate=True),
        Input('research-pattern-table', 'active_cell'), State('research-pattern-table', 'data'),
        prevent_initial_call=True,
    )

    @app.callback(Output('research-outcome-chart', 'figure'), Output('research-pattern-stats', 'children'),
                  Output('research-pattern-periods', 'children'), Output('research-pattern-status', 'children'),
                  Input('research-pattern-table', 'selected_row_ids'),
                  Input('research-pattern-table', 'data'), Input('research-report', 'data'), Input('selected-cell', 'data'))
    def draw_outcome(selected, table, store, selection):
        report = _report(store, selection)
        key = (selected or [None])[0]
        visible = {r['id'] for r in table or []}
        row = next((r for r in report.rows if r['id'] == key), None) if report and key in visible else None
        if row is None:
            return chart(message='Select a pattern to inspect its held-out outcomes.'), [], '', ''
        periods = (f"{row['status']} · adjusted p {row['q']:.4f} · {row['sessions']} validation sessions. "
                   f"Early / middle / late validation hit rates (samples): {row['consistency']}. "
                   'The shaded range shows the 10th–90th percentile of outcomes, not certainty about the next move.')
        status = html.Span(f"{row['status']} · {row['samples']} held-out occurrences · {row['horizon']} candles ahead",
                           className='research-supported' if row['supported'] else 'research-exploratory')
        return outcome_figure(report, row), metric_cards(row), periods, status
