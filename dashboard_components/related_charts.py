"""Optional four-chart section using the shared analysis modules."""

import logging
from uuid import uuid4

from dash import Input, Output, State, ctx, dcc, html, no_update

from analysis.forward_curve import ForwardCurve
from analysis.plotting import SeasonalityPlotter
from analysis.rollover import StrategyRollover
from market_data import MarketData
from market_data.workflow_client import WorkflowLiveClient
from .chart_updates import preserve_live_charts
from .minute_charts import chart_error, minute_charts_layout, register_minute_chart_callbacks


def related_charts_layout():
    minute_panels = minute_charts_layout().children
    for panel, title in zip(minute_panels, ('Intraday candlesticks', 'Daily session overlay')):
        panel.children.insert(0, html.H4(title))
        if title == 'Daily session overlay':
            # Background marker stores must not trigger the chart's loading spinner.
            container = panel.children[2]
            container.children[1] = dcc.Loading(container.children[1])
        else:
            panel.children[2] = dcc.Loading(panel.children[2])
    return html.Section([
        dcc.Store(id='selected-cell'),
        dcc.Store(id='seac-forward-config'),
        dcc.Store(id='seac-forward-live'),
        dcc.Store(id='seac-forward-live-ack'),
        dcc.Interval(id='live-chart-refresh', interval=10_000, disabled=True),
        html.H3(id='seac-related-title'),
        html.Div([
            html.Div([html.H4('Strategy rollover'), dcc.Loading(dcc.Graph(
                id='rollover-chart', figure={}, responsive=True,
                config={'displaylogo': False}, style={'height': '610px'}))], className='seac-related-panel'),
            html.Div([html.Div([
                html.H4('Forward curve'),
                html.A('Open playback',id='seac-forward-playback',target='_blank',rel='noopener noreferrer',
                       role='button',**{'aria-disabled':'true'}),
            ],className='seac-forward-header'), dcc.Loading(dcc.Graph(
                id='forward-curve-chart', figure={}, responsive=True,
                config={'displaylogo': False}, style={'height': '610px'}))], className='seac-related-panel'),
            *minute_panels,
        ], className='seac-related-grid'),
    ], id='seac-related-section', style={'display': 'none'})


def register_related_charts(app, selector_result_id, expression_from_weights):
    @app.callback(
        Output('selected-cell', 'data'), Output('seac-related-section', 'style'),
        Output('seac-related-toggle', 'children'), Output('live-chart-refresh', 'disabled'),
        Output('seac-related-error', 'children'), Output('seac-related-title', 'children'),
        Input('seac-related-toggle', 'n_clicks'), Input('seac-plot-settings', 'data'),
        State(selector_result_id, 'data'), State('selected-cell', 'data'),
        prevent_initial_call=True,
    )
    def toggle_related(clicks, plotted, draft, current):
        clicked = ctx.triggered_id == 'seac-related-toggle'
        if clicked and current:
            return None, {'display': 'none'}, 'Show related charts', True, '', ''
        if not clicked and not current:
            return (no_update,) * 6
        try:
            if plotted:
                product, expression = plotted['product'], expression_from_weights(plotted['rows'])
            else:
                product, expression = (draft or {}).get('product'), (draft or {}).get('expression')
            if not product or not expression:
                raise ValueError('Select a contract and press Plot first.')
            selection = dict(symbol=product, expression=expression, strategy=expression)
        except (ValueError, TypeError, KeyError) as error:
            return no_update, no_update, no_update, no_update, str(error), no_update
        return selection, {}, 'Hide related charts', False, '', f'{product} {expression}'

    plotter = SeasonalityPlotter()

    @app.callback(Output('rollover-chart', 'figure'), Input('selected-cell', 'data'),
                  State('rollover-chart', 'figure'), prevent_initial_call=True)
    @preserve_live_charts([0])
    def rollover_chart(selection):
        if not selection:
            return no_update
        database, rollover = None, None
        try:
            database = MarketData()
            rollover = StrategyRollover(database)
            result = rollover.calculate(selection['symbol'], selection['expression'])
            return plotter.build_rollover_figure(result, 'Strategy rollover', height=610)
        except Exception:
            logging.getLogger(__name__).exception('8060 related rollover chart failed')
            return chart_error('Rollover data unavailable for this selection.')
        finally:
            if rollover is not None:
                rollover.close()
            if database is not None:
                database.close()

    @app.callback(Output('forward-curve-chart', 'figure'), Output('seac-forward-config', 'data'),
                  Input('selected-cell', 'data'), State('forward-curve-chart', 'figure'),
                  prevent_initial_call=True)
    @preserve_live_charts([0])
    def forward_chart(selection):
        if not selection:
            return no_update, None
        curve = None
        try:
            curve = ForwardCurve()
            result = curve.calculate(selection['symbol'], selection['expression'])
            figure = plotter.build_forward_curve_figure(result, selection['symbol'], selection['expression'], height=610)
            trace = next((i for i, item in enumerate(figure.data) if item.name == 'Live'), None)
            config = None
            if trace is not None:
                config = dict(selection=selection, revision=uuid4().hex, trace=trace,
                              contracts=list(figure.data[trace].customdata))
                figure.update_layout(meta={**(figure.layout.meta or {}), 'forward_revision': config['revision']})
            return figure, config
        except Exception:
            logging.getLogger(__name__).exception('8060 related forward curve failed')
            return chart_error('Forward curve unavailable for this selection.'), None
        finally:
            if curve is not None:
                curve.close()

    @app.callback(Output('seac-forward-live', 'data'), Input('live-chart-refresh', 'n_intervals'),
                  State('seac-forward-config', 'data'), State('selected-cell', 'data'),
                  prevent_initial_call=True)
    def forward_prices(tick, config, selection):
        if not selection or not config or config['selection'] != selection:
            return no_update
        client = WorkflowLiveClient('curve')
        try:
            quotes = client.quotes(selection['symbol'], config['contracts'])
            return dict(revision=config['revision'], trace=config['trace'],
                        y=[quotes.get(contract, {}).get('value') for contract in config['contracts']])
        except Exception:
            logging.getLogger(__name__).exception('8060 forward live prices unavailable')
            return no_update
        finally:
            client.close()

    app.clientside_callback(
        """function(config) {
            if(!config)return [null,'true'];
            const url=new URL(window.location.href);
            url.port='8063';url.pathname='/';url.search='';url.hash='';
            url.searchParams.set('product',config.selection.symbol);
            url.searchParams.set('structure',config.selection.expression);
            url.searchParams.set('contracts',String(config.contracts.length));
            return [url.toString(),'false'];
        }""",
        Output('seac-forward-playback','href'),Output('seac-forward-playback','aria-disabled'),
        Input('seac-forward-config','data'),
    )

    app.clientside_callback(
        """function(data,selection) {
            const n=window.dash_clientside.no_update;
            if(!data || !selection)return n;
            const graph=document.querySelector('#forward-curve-chart .js-plotly-plot');
            if(!graph || graph.layout.meta?.forward_revision!==data.revision || graph._dragging)return n;
            // Update only the live trace; keep layout, settlements, legend and viewport.
            return window.Plotly.restyle(graph,{y:[data.y]},[data.trace]).then(()=>data.revision);
        }""",
        Output('seac-forward-live-ack', 'data'), Input('seac-forward-live', 'data'),
        Input('selected-cell', 'data'), prevent_initial_call=True,
    )

    register_minute_chart_callbacks(app)
