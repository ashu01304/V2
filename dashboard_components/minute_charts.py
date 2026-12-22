"""Reusable on-demand intraday candles and daily session overlays."""

import duckdb
import pandas as pd
import plotly.graph_objects as go
from dash import Input, Output, State, ctx, dcc, html, no_update

from analysis.intraday_chart import make_intraday_figure, make_intraday_live_trace
from analysis.session_overlay import make_session_overlay, make_session_live_trace, zero_reference_minute
from market_data.workflow_client import fetch_live_quote,load_candles,load_session_minutes
from market_data.workflow_client import TIMEFRAMES
from market_data.queries import database_signature

GRAPH_CONFIG = {"displaylogo": False, "displayModeBar": False, "scrollZoom": False}
DATA_ERRORS = (ValueError, TypeError, OSError, RuntimeError, duckdb.Error)


def minute_charts_layout(*, shared_days=False):
    return html.Div([
        html.Div([
            html.Div(dcc.Dropdown(
                id="popup-candle-timeframe",
                options=[{"label": f"{minutes} minutes", "value": minutes} for minutes in TIMEFRAMES],
                value=15, clearable=False, persistence=True, persistence_type="local",
                className="popup-timeframe",
            ), className="popup-minute-controls"),
            html.Div(dcc.Graph(
                id="popup-candle-chart", figure=go.Figure(), config=GRAPH_CONFIG,
                responsive=True, style={"height": "610px", "width": "100%"},
            )),
        ], className="popup-minute-panel"),
        html.Div([
            html.Div([
                html.Label(["Past N days", dcc.Input(
                    id="popup-overlay-days", type="number", min=1, step=1, value=16,
                    debounce=True, persistence=True, persistence_type="local",
                    className="popup-day-count",
                )], title="Calendar days including the current session; weekends are omitted.") if not shared_days else None,
                dcc.Checklist(
                    id="popup-overlay-zero-base",
                    options=[{"label": html.Span(" Zero base", title="Drag the yellow reference line, or scroll over it, to choose the zero-base time (Chicago). Uses each session's nearest observation."),
                              "value": "yes"}], value=["yes"],
                    persistence=True, persistence_type="local",
                ),
            ], className="popup-minute-controls"),
            html.Div([
                dcc.Store(id="popup-overlay-data"),
                dcc.Graph(
                    id="popup-overlay-chart", figure=go.Figure(),
                    config={**GRAPH_CONFIG, "edits": {"shapePosition": True}},
                    responsive=True, style={"height": "610px", "width": "100%"},
                ),
                dcc.Store(id="popup-minute-publication"),
                dcc.Store(id="popup-minute-live"),
                dcc.Store(id="popup-minute-live-ack"),
                dcc.Store(id="popup-overlay-reference-ack"),
            ]),
        ], className="popup-minute-panel"),
    ], id="popup-minute-charts", className="popup-minute-charts")


def chart_error(message):
    figure = go.Figure().update_layout(
        template="plotly_dark", height=610, paper_bgcolor="#111827", plot_bgcolor="#111827",
        xaxis={"visible": False}, yaxis={"visible": False},
    )
    figure.add_annotation(text=str(message), x=0.5, y=0.5,
                          xref="paper", yref="paper", showarrow=False)
    return figure


def update_candle_chart(selection, timeframe, _publication=None, past_days=None, calendar_timezone=None):
    if not selection:
        return no_update
    product, expression = selection["symbol"], selection["expression"]
    signature = database_signature()
    try:
        options = dict(past_days=past_days, calendar_timezone=calendar_timezone) if past_days is not None else {}
        candles = load_candles(product, expression, int(timeframe), **options)
    except DATA_ERRORS as error:
        return chart_error(error)
    quote = fetch_live_quote(product, expression)
    figure = make_intraday_figure(candles, product, expression, int(timeframe), quote)
    figure.update_layout(title=None, showlegend=False, height=610,
                         meta={"minute_database_signature": signature, "selection": selection},
                         margin={"l": 55, "r": 20, "t": 15, "b": 50})
    return figure


def load_overlay_data(selection, past_days, _publication=None, calendar_timezone=None):
    if not selection:
        return None
    signature = database_signature()
    try:
        options = dict(calendar_timezone=calendar_timezone) if calendar_timezone else {}
        minutes = load_session_minutes(selection["symbol"], selection["expression"], past_days, **options)
        return {"selection": selection, "past_days": past_days, "database_signature": signature,
                "timestamps": [timestamp.isoformat() for timestamp in minutes.index],
                "prices": minutes["price"].tolist(),
                "live_quote": fetch_live_quote(selection["symbol"], selection["expression"])}
    except DATA_ERRORS as error:
        return {"error": str(error), "selection": selection, "past_days": past_days,
                "database_signature": signature}


def update_overlay_chart(data, zero_base, zero_at=None):
    if not data:
        return no_update
    try:
        if "error" in data:
            return chart_error(data["error"])
        selection = data["selection"]
        minutes = pd.DataFrame({"price": data["prices"]},
                               index=pd.to_datetime(data["timestamps"], utc=True))
        figure = make_session_overlay(
            minutes, selection["symbol"], selection["expression"], bool(zero_base),
            live_quote=data.get("live_quote"),
            zero_at=zero_at,
        )
        figure.update_layout(
            height=610, uirevision=f"{figure.layout.uirevision}:{data['past_days']}",
            meta={**figure.layout.meta, "selection": selection},
        )
        return figure
    except (ValueError, TypeError, KeyError) as error:
        return chart_error(error)


def redraw_overlay_chart(data, zero_base, relayout, current):
    """Keep the reference on refresh; only shape edits rebase on relayout events."""
    meta = (current or {}).get("layout", {}).get("meta") or {}
    same_selection = data and meta.get("selection") == data.get("selection")
    reference = meta.get("zeroAt") if same_selection else None
    # Opening a hidden section can resize the chart at the same time its first
    # data arrives. A resize must not suppress that newly loaded selection.
    if ctx.triggered_id == "popup-overlay-chart" and "popup-overlay-data.data" not in ctx.triggered_prop_ids:
        if not zero_base or not same_selection or not meta.get("zeroReference"):
            return no_update
        shapes = (current or {}).get("layout", {}).get("shapes", [])
        index = next((i for i, shape in enumerate(shapes) if shape.get("name") == "zero-reference"), None)
        if index is None:
            return no_update
        changes = relayout or {}
        value = changes.get(f"shapes[{index}].x0", changes.get(f"shapes[{index}].x1"))
        if value is None and isinstance(changes.get("shapes"), list) and index < len(changes["shapes"]):
            value = changes["shapes"][index].get("x0")
        if value is None:
            return no_update  # Zooms and legend clicks must not redraw the figure.
        try:
            reference = zero_reference_minute(value)
        except (ValueError, TypeError, OverflowError):
            return no_update
        if reference == meta.get("zeroAt"):
            return no_update
    return update_overlay_chart(data, zero_base, reference)


def refresh_minute_live_markers(_tick, selection, data, zero_base, candle_figure, overlay_figure):
    if not selection:
        return None, no_update
    signature = database_signature()
    meta = (candle_figure or {}).get("layout", {}).get("meta") or {}
    overlay_changed = (data and data.get("selection") == selection
                       and data.get("database_signature") is not None
                       and data["database_signature"] != signature)
    candle_changed = (meta.get("selection") == selection
                      and meta.get("minute_database_signature") is not None
                      and meta["minute_database_signature"] != signature)
    publication = signature if signature and (overlay_changed or candle_changed) else no_update
    quote = fetch_live_quote(selection["symbol"], selection["expression"])
    candle_trace = make_intraday_live_trace(selection["symbol"], quote)
    payload = {
        "selection": selection, "zero_base": bool(zero_base),
        "candle": candle_trace.to_plotly_json() if (candle_figure or {}).get("data") else None,
    }
    # A slow response for a previously selected cell must not mark the new series.
    if not data or data.get("selection") != selection or "error" in data:
        return payload, publication
    minutes = pd.DataFrame({"price": data["prices"]},
                           index=pd.to_datetime(data["timestamps"], utc=True))
    overlay_meta = (overlay_figure or {}).get("layout", {}).get("meta") or {}
    reference = overlay_meta.get("zeroAt", 0) if overlay_meta.get("selection") == selection else 0
    payload["zero_at"] = reference
    overlay_trace = make_session_live_trace(minutes, selection["symbol"], bool(zero_base), quote, reference)
    if (overlay_figure or {}).get("data"):
        payload["overlay"] = overlay_trace.to_plotly_json()
    return payload, publication


def register_minute_chart_callbacks(app, *, days_id=None, calendar_timezone=None):
    # History loads after selection, control changes, or a database publication.
    candle_inputs = [Input('selected-cell', 'data'), Input('popup-candle-timeframe', 'value'),
                     Input('popup-minute-publication', 'data')]
    candle_callback = update_candle_chart
    if days_id:
        candle_inputs.append(Input(days_id, 'value'))
        def candle_callback(selection, timeframe, publication, days):
            if days is None:
                return chart_error('Last N days must be a positive whole number.') if selection else no_update
            return update_candle_chart(selection, timeframe, publication, days, calendar_timezone)
    app.callback(
        Output("popup-candle-chart", "figure"),
        *candle_inputs,
        prevent_initial_call=True,
    )(candle_callback)
    overlay_callback = load_overlay_data
    if calendar_timezone:
        def overlay_callback(selection, days, publication):
            return load_overlay_data(selection, days, publication, calendar_timezone)
    app.callback(
        Output("popup-overlay-data", "data"),
        Input("selected-cell", "data"), Input(days_id or "popup-overlay-days", "value"),
        Input("popup-minute-publication", "data"),
        prevent_initial_call=True,
    )(overlay_callback)
    # Zero-base reuses the browser's loaded minutes and never touches the database.
    app.callback(
        Output("popup-overlay-chart", "figure"),
        Input("popup-overlay-data", "data"), Input("popup-overlay-zero-base", "value"),
        Input("popup-overlay-chart", "relayoutData"), State("popup-overlay-chart", "figure"),
        prevent_initial_call=True,
    )(redraw_overlay_chart)

    # Attach to this component wherever it is mounted; no dashboard-specific JS is needed.
    app.clientside_callback(
        """
        function(figure) {
            requestAnimationFrame(function() {
                const root = document.getElementById('popup-overlay-chart');
                const graph = root && root.querySelector('.js-plotly-plot');
                if (!graph || graph._sessionReferenceWheel) return;
                graph._sessionReferenceWheel = true;
                graph.addEventListener('wheel', function(event) {
                    const ref = graph.layout && graph.layout.meta && graph.layout.meta.zeroReference;
                    if (!event.deltaY || !ref || !graph._fullLayout) return;
                    const index = (graph.layout.shapes || []).findIndex(s => s.name === 'zero-reference');
                    if (index < 0) return;
                    const axis = graph._fullLayout.xaxis;
                    const current = Number(graph.layout.shapes[index].x0);
                    const pixel = graph.getBoundingClientRect().left + axis._offset + axis.l2p(current);
                    const top = graph.getBoundingClientRect().top + graph._fullLayout.yaxis._offset;
                    if (Math.abs(event.clientX - pixel) > 24 || event.clientY < top ||
                        event.clientY > top + graph._fullLayout.yaxis._length) return;
                    event.preventDefault();
                    const next = Math.max(ref.low, Math.min(ref.high,
                        Math.round(current) + (event.deltaY < 0 ? 1 : -1)));
                    const update = {};
                    update['shapes[' + index + '].x0'] = next;
                    update['shapes[' + index + '].x1'] = next;
                    window.Plotly.relayout(graph, update);
                }, {passive: false});
            });
            return window.dash_clientside.no_update;
        }
        """,
        Output("popup-overlay-reference-ack", "data"), Input("popup-overlay-chart", "figure"),
        prevent_initial_call=True,
    )

    # Check only the file signature each tick; reload history only after publication.
    app.callback(
        Output("popup-minute-live", "data"),
        Output("popup-minute-publication", "data"),
        Input("live-chart-refresh", "n_intervals"),
        State("selected-cell", "data"), State("popup-overlay-data", "data"),
        State("popup-overlay-zero-base", "value"),
        State("popup-candle-chart", "figure"), State("popup-overlay-chart", "figure"),
        prevent_initial_call=True,
    )(refresh_minute_live_markers)

    # Restyle only the marker in Plotly; do not send Graph.figure updates on ticks.
    app.clientside_callback(
        """
        function(data, selection, zeroBase) {
            return window.marketCurveMinuteMarkers.update(data, selection, zeroBase);
        }
        """,
        Output("popup-minute-live-ack", "data"),
        Input("popup-minute-live", "data"), Input("selected-cell", "data"),
        Input("popup-overlay-zero-base", "value"),
        prevent_initial_call=True,
    )
