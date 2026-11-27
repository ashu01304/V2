"""Independent SEAC experiment with a configurable today-relative weekday window."""

from functools import lru_cache
from math import isfinite
import logging
from uuid import uuid4

import duckdb
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from dash import ALL, Input, Output, State, ctx, dcc, html, no_update, set_props
from dash.exceptions import PreventUpdate

from analysis.contract_universe import load_expiries
from analysis.expression import MONTH_NAMES, format_contract_label, parse_expression
from analysis.expiry import OfficialExpiryLookup
from analysis.plotting import SeasonalityPlotter
from analysis.seasonality import Seasonality
from analysis.minute_candles import percentile_candles
from analysis.hover import compact_hover
from market_data import MarketData
from market_data.data_client import DataClient
from market_data.config import LIVE_PRODUCTS
from market_data.queries import database_signature
from market_data.workflow_client import WorkflowLiveClient, full_structure
from dashboard_components.dashboard_links import read_chart_link, read_structure_link, structure_query
from dashboard_components.price_alerts import make_alert

def fetch_live_quote(product, expression):
    client=WorkflowLiveClient('seac-experiment')
    try:
        client.replace([full_structure(product,expression)])
        return client.expression(product,expression,include_alternatives=True)
    except Exception as error:
        logging.getLogger(__name__).exception('8057 live quote request failed')
        return dict(error=f'{type(error).__name__}: unable to read the live manager; see terminal details')
    finally:
        client.close()

MONTHS = "FGHJKMNQUVXZ"
PRODUCTS = (*LIVE_PRODUCTS, "CL-CO")
PRESETS = {"spread": (1, -1), "fly": (1, -2, 1), "defly": (1, -3, 3, -1), "outright": (1,)}
STRUCTURE_NAMES = {"outright": "Outright", "spread": "Spread", "fly": "Fly", "defly": "Defly"}


def selection(value):
    return value if isinstance(value, dict) else {"count": value, "structure": "outright"}


def month_cells(row):
    return [html.Div([
                        html.Button(f"{code} ({MONTH_NAMES[code[0]]})", id={"type": "seac-month-clear", "code": code}, n_clicks=0,
                                    className="seac-month-label", title=f"Clear {code}"),
                        html.Button(html.Strong(
                        f"{selection(value)['count']:g} {STRUCTURE_NAMES[selection(value)['structure']]}"
                        if selection(value)["count"] else "0"),
                        id={"type": "seac-month", "code": code}, n_clicks=0,
                        draggable="true" if selection(value)["count"] else "false",
                        className="seac-month-value", title=f"Edit {code}: count and structure")],
                        className="seac-month-cell")
            for code, value in row.items()]


def apply_structure(row, code, count, structure):
    if count is None or not isfinite(float(count)) or float(count) != int(count):
        raise ValueError("Count must be a whole number")
    if structure not in PRESETS:
        raise ValueError("Choose a structure")
    if code not in row:
        raise ValueError("Select a month")
    updated = dict(row)
    updated[code] = {"count": int(count), "structure": structure}
    return updated


def today():
    return pd.Timestamp.now(tz="Europe/London").tz_localize(None).normalize()


def weekday_offset(day, expiry):
    """Monday-Friday distance to expiry, matching the main SEAC dashboard."""
    return -int(np.busday_count(pd.Timestamp(day).date(), pd.Timestamp(expiry).date()))


def contract_chain(product, count=48, skip=0):
    calendars = [dict(load_expiries(symbol)) for symbol in (("CL", "CO") if product == "CL-CO" else (product,))]
    active = [code for code in set.intersection(*(set(items) for items in calendars))
              if min(items[code] for items in calendars) >= today().date()]
    if not active:
        raise ValueError("No unexpired contracts found in the expiry calendar")
    first = min(active, key=lambda code: (int(code[1:]), MONTHS.index(code[0])))
    start = pd.Timestamp(2000 + int(first[1:]), MONTHS.index(first[0]) + 1, 1) + pd.DateOffset(months=skip)
    return [f"{MONTHS[stamp.month-1]}{stamp.year % 100:02d}" for stamp in pd.date_range(start, periods=count, freq="MS")]


def format_legs(legs):
    # Earliest delivery anchors expiry alignment, regardless of the entered order.
    totals = {}
    for weight, code in legs:
        if not isfinite(float(weight)):
            raise ValueError("Contract weights must be finite numbers")
        totals[code] = totals.get(code, 0) + float(weight)
    if not all(isfinite(weight) for weight in totals.values()):
        raise ValueError("Combined contract weights must be finite")
    items = sorted(((code, weight) for code, weight in totals.items() if weight),
                   key=lambda item: (int(item[0][1:]), MONTHS.index(item[0][0])))
    if not items:
        raise ValueError("Enter at least one nonzero contract weight")
    return "".join(("-" if weight < 0 else "+" if index else "")
                   + (f"{abs(weight):g}*" if abs(weight) != 1 else "") + code
                   for index, (code, weight) in enumerate(items))


def expression_from_weights(rows):
    legs = []
    for code, value in (rows[0] if rows else {}).items():
        item = selection(value)
        start = (2000 + int(code[1:])) * 12 + MONTHS.index(code[0])
        for offset, weight in enumerate(PRESETS[item["structure"]]):
            year, month = divmod(start + offset, 12)
            legs.append((float(item["count"] or 0) * weight, f"{MONTHS[month]}{year % 100:02d}"))
    return format_legs(legs)


def latest_years(count, expression):
    # Match the seasonality engine: the first net leg anchors the contract year.
    end = 2000 + int(parse_expression(expression)[0][1][1:])
    maximum = end - 1999
    if count is None or not isfinite(float(count)) or float(count) != int(count) or not 1 <= int(count) <= maximum:
        raise ValueError(f"Years must be a whole number from 1 to {maximum}")
    return set(range(end - int(count) + 1, end + 1))


@lru_cache(maxsize=6)
def history(product, expression, start_year, end_year, window, signature):
    reader = MarketData()
    engine = None
    try:
        engine = Seasonality(reader, include_live=False)
        result = engine.working_day_expression_seasonality(product, expression, start_year, end_year, window)
        month = parse_expression(expression)[0][1][0]
        expiries = {}
        for year in result.get("series", {}):
            code = f"{month}{year % 100:02d}"
            anchor_history = reader.get_contract_history(product, [code]).get(code)
            if anchor_history is not None and not anchor_history.empty:
                expiries[year] = engine.official_or_last_date(product, code, anchor_history)
        return {**result, "expiries": expiries}
    finally:
        if engine is not None:
            engine.close()
        reader.close()


def align_to_today(result, product, expression, reference_day, window=90):
    """Preserve expiry alignment, with the selected contract's today at zero."""
    anchor = parse_expression(expression)[0][1]
    symbol = "CL" if product == "CL-CO" else product
    lookup = OfficialExpiryLookup()
    selected_expiry = lookup.get(symbol, anchor)
    if selected_expiry is None:
        raise ValueError("An official anchor expiry is required for the today-relative experiment")
    distance = -weekday_offset(reference_day, selected_expiry)
    series = {}
    warnings = list(result.get("warnings", []))
    for year, frame in result.get("series", {}).items():
        expiry = lookup.get(symbol, f"{anchor[0]}{year % 100:02d}")
        if expiry is None:
            expiry = result.get("expiries", {}).get(year)
        if expiry is None:
            warnings.append(f"{year}: official expiry unavailable; skipped")
            continue
        frame = frame.loc[pd.to_datetime(frame['date']).dt.dayofweek < 5].copy()
        frame.index = -np.busday_count(pd.to_datetime(frame['date']).values.astype('datetime64[D]'),
                                      np.datetime64(pd.Timestamp(expiry).date()))
        series[year] = frame
    return {**result, "series": series, "warnings": warnings, "window_bounds": [-distance - window, -distance + window]}


def zero_baseline(values, position=None):
    """Use an observed settlement, preferring the earlier one on an equal gap."""
    values = values.dropna().sort_index()
    if values.empty:
        raise ValueError('No settlement is available for the zero reference')
    index = values.index[0] if position is None else min(values.index, key=lambda x: (abs(x-position), x))
    return float(values.loc[index]), int(index)


def zero_reference(position, bounds, default):
    if position is None:
        position = default
    if not isfinite(float(position)):
        raise ValueError('Zero reference must be a finite weekday position')
    return max(int(bounds[0]), min(int(bounds[1]), int(round(float(position)))))


def prepare_result(result, requested, exclude, window, view, flags, zero_at=None):
    selected = (set(result.get("series", {})) & requested) - set(exclude or [])
    low, high = result["window_bounds"]
    series, baselines, baseline_days = {}, {}, {}
    for year in sorted(selected):
        frame = result["series"][year].copy()
        frame = frame.loc[(frame.index >= low) & (frame.index <= high)]
        frame = frame.loc[~frame.index.duplicated(keep="last")].sort_index()
        if view == "change":
            frame["value"] = frame.value.diff()
        frame = frame.dropna(subset=["value"])
        if frame.empty:
            continue
        if "zero" in flags:
            baselines[year], baseline_days[year] = zero_baseline(frame.value, zero_at)
            frame["value"] -= baselines[year]
        series[year] = frame
    if not series:
        raise ValueError("No matching SEAC history for these legs, years and window")
    combined = pd.concat([frame.value.rename(year) for year, frame in series.items()], axis=1).sort_index()
    return {"series": series, "combined": combined, "warnings": [],
            "baselines": baselines, "baseline_days": baseline_days,
            "average": combined.mean(axis=1) if "average" in flags and len(series) > 1 else None,
            "xaxis_title": "Working days to expiry", "window_bounds": [low, high]}


def empty_figure(message="Set contract weights and press Plot"):
    figure = go.Figure()
    figure.update_layout(template="plotly_dark", paper_bgcolor="black", plot_bgcolor="black", height=650,
                         margin=dict(l=55, r=20, t=40, b=45), xaxis=dict(visible=False), yaxis=dict(visible=False))
    figure.add_annotation(text=message, x=.5, y=.5, xref="paper", yref="paper", showarrow=False)
    return figure


def rolling_statistics(source, index, days, *, include_current=True):
    means, deviations = [], []
    for day in index:
        window = ((source.index > day - days) & (source.index <= day) if include_current else
                  (source.index >= day - days) & (source.index < day))
        values = source.loc[window].to_numpy().ravel()
        values = pd.Series(values).dropna()
        means.append(values.mean())
        deviations.append(values.std(ddof=1))
    return pd.Series(means, index=index), pd.Series(deviations, index=index)


def statistics_source(base, result, flags):
    columns = []
    low, high = result["window_bounds"]
    for year, displayed in result["series"].items():
        frame = base["series"][year]
        values = frame.loc[~frame.index.duplicated(keep="last"), "value"].sort_index()
        if "zero" in flags:
            values = values - result.get('baselines', {}).get(year, values.loc[displayed.index[0]])
        columns.append(values.loc[(values.index >= low - 365) & (values.index <= high)].rename(year))
    return pd.concat(columns, axis=1).sort_index()


def add_statistics(figure, combined, visible, multiplier, days, source,
                   current_year=None, current_index=None, current_multiplier=2):
    other_source = source.drop(columns=[current_year], errors="ignore")
    mean, deviation = rolling_statistics(other_source, combined.index, days)
    traces = []
    for index, (name, values, color, dash, show) in enumerate((
        ("Other years rolling mean", mean, "#facc15", "solid", "mean" in visible),
        (f"Other years mean + {multiplier:g} SD", mean + multiplier * deviation, "#38bdf8", "dash", "sd" in visible),
        (f"Other years mean − {multiplier:g} SD", mean - multiplier * deviation, "#38bdf8", "dash", "sd" in visible),
    )):
        traces.append(len(figure.data))
        figure.add_trace(go.Scatter(x=combined.index.tolist(), y=values.tolist(), name=name,
            mode="lines", visible=True if show else 'legendonly', connectgaps=False, line=dict(color=color, dash="solid", width=2 if index == 0 else 0),
            fill="tonexty" if index == 2 else None, fillcolor="rgba(56, 189, 248, 0.24)",
            showlegend=index != 1, legendgroup="sd-band" if index else "rolling-mean",
            hovertemplate="%{fullData.name}<br>Days to expiry: %{x}<br>Value: %{y}<extra></extra>"))
    figure.data[traces[2]].name = f"Other years mean ± {multiplier:g} SD"
    current_x = list(current_index) if current_index is not None else []
    current_source = source[[current_year]] if current_year in source.columns else source.iloc[:, :0]
    current_mean, current_sd = rolling_statistics(current_source, current_x, days, include_current=False)
    current_traces = []
    for index, values in enumerate((current_mean + current_multiplier * current_sd,
                                    current_mean - current_multiplier * current_sd)):
        current_traces.append(len(figure.data))
        figure.add_trace(go.Scatter(x=current_x, y=values.tolist(), mode="lines",
            name=f"Latest {current_year} mean ± {current_multiplier:g} SD",
            line=dict(width=0), fill="tonexty" if index else None,
            fillcolor="rgba(251, 146, 60, 0.25)", visible=True if "current" in visible else 'legendonly',
            showlegend=bool(index), legendgroup="current-sd-band", connectgaps=False))
    def add_zone(name,group,hidden=False,legend=True):
        indices=[]
        for i in range(2):
            indices.append(len(figure.data))
            figure.add_trace(go.Scatter(x=[],y=[],mode='lines',name=name,
                line=dict(color='#a78bfa' if group=='containment-zone' else '#a3a3a3',width=1,dash='dot'),
                fill='tonexty' if i else None,fillcolor='rgba(167,139,250,.12)' if group=='containment-zone' else 'rgba(163,163,163,.04)',
                showlegend=bool(i) and legend,legendgroup=group,visible='legendonly' if hidden else True,
                hovertemplate=name+'<br>Boundary: %{y}<extra></extra>'))
        return indices
    zone_traces=add_zone(f'Rolling historical P5–P95 (excludes {current_year})','containment-zone',True)
    older_columns=[(i,year) for i,year in enumerate(source.columns) if year!=current_year]
    fold_zones=[dict(column=i,year=int(year),traces=add_zone(f'Held-out {year} rolling reference','held-out-zones',True,j==0))
                for j,(i,year) in enumerate(older_columns)]
    return {"x": combined.index.tolist(), "sourceX": source.index.tolist(),
            "sourceValues": [[float(v) if pd.notna(v) else None for v in row] for row in source.to_numpy()], "traces": traces,
            "currentX": current_x, "currentYear": current_year, "currentTraces": current_traces,
            "currentColumn": int(source.columns.get_loc(current_year)) if current_year in source.columns else -1,
            "zoneTraces": zone_traces, "foldZones": fold_zones,
            "currentValues": [[float(v) if pd.notna(v) else None for v in row] for row in current_source.to_numpy()]}


def live_coordinates(config, quote):
    """Map a fresh quote to the plotted expiry axis and price transformation."""
    if not config or not quote:
        return [], []
    try:
        timestamp = pd.Timestamp(quote["timestamp"])
        timestamp = timestamp.tz_localize("UTC") if timestamp.tzinfo is None else timestamp.tz_convert("UTC")
        age = (pd.Timestamp.now(tz="UTC") - timestamp).total_seconds()
        value = float(quote["value"])
        if not isfinite(value) or value == -100 or not -5 <= age <= 120:
            return [], []
        day = timestamp.tz_localize(None).normalize()
        expiry = pd.Timestamp(config["expiry"])
        offset = weekday_offset(day, expiry)
        window = config.get('window', 90)
        if day.weekday() >= 5 or day > expiry or not -window <= weekday_offset(day, config["reference_day"]) <= window:
            return [], []
        points = config["points"]
        if config["view"] == "change":
            earlier = [point for point in points if pd.Timestamp(point[0]) < day]
            if not earlier:
                return [], []
            value -= earlier[-1][1]
        if "zero" in config["flags"]:
            baseline = config.get('zeroBaseline', points[0][1])
            if config["view"] == "change" and 'zeroBaseline' not in config:
                if len(points) < 2:
                    return [], []
                baseline = points[1][1] - points[0][1]
            value -= baseline
        return [offset], [value]
    except (KeyError, ValueError, TypeError, OverflowError):
        return [], []


def complete_alternative(alternative):
    """Price both sides only when every component has a fresh two-sided book."""
    components = alternative.get('components') or []
    if not components or alternative.get('fresh') is False:
        return None
    bid, ask, timestamps = 0., 0., []
    now = pd.Timestamp.now(tz='UTC')
    try:
        for part in components:
            weight = float(part['weight'])
            if not isfinite(weight):
                return None
            if weight == 0:
                continue
            b, a = float(part['bid']), float(part['ask'])
            stamp = pd.Timestamp(part['timestamp'])
            stamp = stamp.tz_localize('UTC') if stamp.tzinfo is None else stamp.tz_convert('UTC')
            if (part.get('fresh') is False or not all(isfinite(v) and v != -100 for v in (b, a))
                    or pd.isna(stamp) or not -5 <= (now - stamp).total_seconds() <= 120):
                return None
            for side in ('bid', 'ask'):
                size = part.get(side + '_size')
                if size is not None and (not isfinite(float(size)) or float(size) <= 0):
                    return None
            bid += weight * (b if weight > 0 else a)
            ask += weight * (a if weight > 0 else b)
            timestamps.append(stamp)
    except (KeyError, ValueError, TypeError, OverflowError):
        return None
    if not timestamps or not all(isfinite(v) for v in (bid, ask)):
        return None
    stamp = min(timestamps).isoformat()
    return {**alternative, 'bid': bid, 'ask': ask, 'timestamp': stamp,
            'bid_timestamp': stamp, 'ask_timestamp': stamp}


def side_point(config, quote, side):
    """A narrow price band across fresh, available constructions for this side."""
    decimals = {"HO": 4, "NG": 3, "RB": 4}.get((config or {}).get("product"), 2)
    candidates=[]
    for alternative in (quote or {}).get('alternatives') or []:
        alternative = complete_alternative(alternative)
        if alternative is None:
            continue
        x,y=live_coordinates(config,dict(value=alternative.get(side),
            timestamp=alternative.get(side+'_timestamp') or alternative.get('timestamp')))
        if x:
            candidates.append((x[0],y[0],alternative))
    if not candidates:
        return dict(x=[],y=[],text=[],hover=[])
    day=max(item[0] for item in candidates)
    candidates=[item for item in candidates if item[0]==day]
    low,high=min(item[1] for item in candidates),max(item[1] for item in candidates)
    prices=[item[2][side] for item in candidates]
    label=f"{side.title()} {min(prices):.{decimals}f} – {max(prices):.{decimals}f}"
    hover=f"{label}<br>{len(candidates)} constructions"
    center=day+(-.65 if side=='bid' else .65)
    return dict(x=[center-.3,center+.3,center+.3,center-.3,center-.3],
                y=[low,low,high,high,low],text=['','',label,'',''],hover=[hover]*5)


def live_status(config, quote):
    """Explain hidden points instead of silently leaving an empty live overlay."""
    if not config:
        return 'Live paused: the selected contract year is excluded or has no usable history/expiry in this window.'
    if not quote:
        return 'Live unavailable: check that the shared manager is running on 8071.'
    if quote.get('error'):
        return 'Live unavailable: '+quote['error']
    if all(quote.get(field) is None for field in ('value','bid','ask')) and not quote.get('alternatives'):
        return 'Live pending: '+(quote.get('message') or 'waiting for fresh subscribed quotes from 8071')
    try:
        stamp=pd.Timestamp(quote.get('timestamp'))
        stamp=stamp.tz_localize('UTC') if stamp.tzinfo is None else stamp.tz_convert('UTC')
        age=(pd.Timestamp.now(tz='UTC')-stamp).total_seconds()
        if pd.notna(stamp) and age>120 and not quote.get('alternatives'):
            return f'Live hidden: quote is {age:.0f}s old; maximum age is 120s.'
    except (ValueError,TypeError,OverflowError):
        pass
    x,_=live_coordinates(config,quote)
    bid,ask=side_point(config,quote,'bid'),side_point(config,quote,'ask')
    if not x and not bid['x'] and not ask['x']:
        return 'Live hidden: no fresh price inside the selected expiry window. '+(quote.get('message') or '')
    decimals={"HO":4,"NG":3,"RB":4}.get(config['product'],2)
    value=quote.get('value')
    reference=f'{value:.{decimals}f}' if value is not None else 'pending'
    return (f"Live · {config['product']} {config['expression']} · reference {reference} · "
            f"{bid['text'][2] if bid['text'] else 'Bid range unavailable'} · "
            f"{ask['text'][2] if ask['text'] else 'Ask range unavailable'}"+
            (' · alternatives not supplied: restart the live manager' if quote.get('alternatives') is None else ''))


@lru_cache(maxsize=16)
def daily_minute_bars(product, expression, reference_day, expiry, signature, window=90):
    """Daily UTC bars from aligned minute observations; never substitute settlements."""
    start = pd.Timestamp(reference_day, tz="UTC") - pd.offsets.BDay(window)
    end = min(pd.Timestamp(reference_day, tz="UTC") + pd.offsets.BDay(window) + pd.Timedelta(days=1),
              pd.Timestamp(expiry).tz_localize("UTC").normalize() + pd.Timedelta(days=1))
    if end <= start:
        return pd.DataFrame(), "Contract expired before the displayed window."
    with DataClient() as client:
        response = client.minute(full_structure(product, expression), start=start, end=end, interval=None,
                                 fetched_only=True, fill_live_gaps=True)
    minutes = response["data"].set_index("timestamp")["price"]
    minutes = minutes.loc[minutes.index.dayofweek < 5]
    bars, retained_count = percentile_candles(minutes, "1d")
    message = response.get("message", "")
    if not bars.empty:
        first, last = pd.to_datetime(bars.timestamp, utc=True).agg(["min", "max"])
        message = (f"Minute coverage: {len(bars)} daily candles, {first:%Y-%m-%d} to {last:%Y-%m-%d}. "
                   "Stored spreads: " + ", ".join(response["recipe"]))
        message += f". Isolated minute spikes dropped: {response['diagnostics'].get('dropped_spikes', 0)}"
        message += f". P10–P90 per day: {retained_count:,} points used, {len(minutes) - retained_count:,} excluded"
        if len(bars) == 1:
            message += " Only one day has aligned minute data; a longer candle history cannot be drawn from it."
    elif not minutes.empty:
        message = "No daily candles remain after P10–P90 filtering."
    return bars, message


def add_seac_overlay(figure, frame, year):
    """Use the prepared settlement series, before any live-point insertion."""
    if frame is None or frame.empty:
        return False
    figure.add_trace(go.Scatter(
        x=frame.index, y=frame['value'], mode='lines', name=f'{year} SEAC',
        visible=True, showlegend=True,
        line=dict(color='white', width=2), connectgaps=False,
        customdata=pd.to_datetime(frame['date']).dt.strftime('%Y-%m-%d'),
        hovertemplate='SEAC settlement<br>Date: %{customdata}<br>Value: %{y}<extra></extra>'))
    return True


def live_config(base, result, product, expression, window, view, flags):
    anchor = parse_expression(expression)[0][1]
    year = 2000 + int(anchor[1:])
    expiry = OfficialExpiryLookup().get("CL" if product == "CL-CO" else product, anchor)
    if year not in result["series"] or expiry is None:
        return None
    frame = base["series"][year].sort_index()
    low, high = result["window_bounds"]
    frame = frame.loc[(frame.index >= low) & (frame.index <= high)]
    frame = frame.loc[~frame.index.duplicated(keep="last")].dropna(subset=["value"])
    if frame.empty:
        return None
    return {"product": product, "expression": expression, "expiry": str(expiry),
            "window": window, "view": view, "flags": flags, "reference_day": today().isoformat(),
            "zeroBaseline": result.get('baselines', {}).get(year, 0),
            "points": [[pd.Timestamp(row.date).isoformat(), float(row.value)] for row in frame.itertuples()]}


def builder_layout():
    codes = contract_chain("CL")
    weights = {code: {"count": 0, "structure": "outright"} for code in codes}
    return html.Div([
        dcc.Location(id='seac-url', refresh=False),
        dcc.Store(id='seac-link-load'),
        dcc.Store(id='seac-link-plotted'),
        dcc.Store(id='seac-zero-reference'),
        dcc.Store(id='seac-plot-settings'),
        html.Div([
            html.Label([html.Span("Years"), dcc.Input(id="seac-years", type="number",
                min=1, max=100, step=1, value=8, debounce=True)],
                title="Latest N contract years, ending with the selected expression's anchor year"),
            html.Details([html.Summary("Exclude years"),
                dcc.Checklist(options=[],
                    value=[], id="seac-exclude", className="seac-exclude-options")], className="seac-exclude-menu"),
            dcc.Checklist([{"label": "Other mean", "value": "mean"}, {"label": "Other SD", "value": "sd"},
                {"label": "Latest SD", "value": "current"}],
                [], id="seac-stat-visible", inline=True),
            html.Label([html.Span("Roll days"), dcc.Input(id="seac-rolling-days", type="number", min=1, max=365,
                step=1, value=20, debounce=True, style={"width": "50px"})]),
            html.Label([html.Span("Other SD ×"), dcc.Input(id="seac-sd-multiplier", type="number", min=0, step=.25,
                value=2, debounce=True, style={"width": "50px"})]),
            html.Label([html.Span("Latest SD ×"), dcc.Input(id="seac-current-sd", type="number", min=0, step=.25,
                value=2, debounce=True, style={"width": "50px"})]),
            dcc.Checklist([{"label": "Zero base", "value": "zero"}], [], id="seac-flags", inline=True),
            html.Label([html.Span("Product"), dcc.Dropdown(list(PRODUCTS), "CL", id="seac-product", clearable=False)]),
            html.Label([html.Span("Today ± weekdays"), dcc.Input(id="seac-window", type="number",
                min=1, max=2000, step=1, value=90, debounce=True, style={"width": "65px"})],
                title="Number of weekdays before and after today; press Plot to apply"),
            html.Button("Plot", id="seac-plot", n_clicks=0, className="seac-plot-button"),
            html.Button('Add alert', id='seac-add-alert', n_clicks=0,
                        title='Add a price alert for this structure'),
            html.A('Open in 8050', id='seac-open-main', target='_blank', rel='noopener noreferrer',
                   title='Select a structure to open in the main dashboard'),
        ], className="seac-toolbar seac-controls seac-control-bar"),
        dcc.Store(id='seac-alert-draft'),
        dcc.Store(id='seac-alert-request'),
        html.Div([
            html.Strong(id='seac-alert-structure'),
            html.Label(['Target price', dcc.Input(id='seac-alert-target', type='text', inputMode='decimal',
                                                   placeholder='0.00')]),
            html.Label(['Condition', dcc.Dropdown([
                {'label': 'At / above \u2265', 'value': 'above'},
                {'label': 'At / below \u2264', 'value': 'below'}],
                'above', id='seac-alert-direction', clearable=False, searchable=False)]),
            html.Button('Save alert', id='seac-alert-save', n_clicks=0),
            html.Button('Cancel', id='seac-alert-cancel', n_clicks=0),
        ], id='seac-alert-form', className='seac-alert-form seac-controls', style={'display': 'none'}),
        html.Div(id='seac-alert-error', className='seac-error', role='alert'),
        html.Div(id='seac-alert-result', role='status'),
        html.Div([
            dcc.Store(id="seac-weights", data=[weights]),
            html.Div(month_cells(weights), id="seac-months", className="seac-months"),
            dcc.Store(id="seac-selected-month"),
            dcc.Store(id="seac-month-move"),
            dcc.Store(id="seac-structure-wheel"),
            html.Div([
                html.Strong(id="seac-editor-title"),
                html.Label(["Count", dcc.Input(id="seac-leg-count", type="number", value=1, step=1)]),
                html.Label(["St.", dcc.Dropdown([
                    {"label": "Outright", "value": "outright"},
                    {"label": "Spread", "value": "spread"},
                    {"label": "Fly", "value": "fly"},
                    {"label": "Defly", "value": "defly"}], "outright", id="seac-structure", clearable=False, searchable=False)]),
                html.Button("×", id="seac-close-month", n_clicks=0, title="Close", **{"aria-label": "Close month editor"}),
                html.Span(id="seac-editor-error", className="seac-error"),
            ], id="seac-month-editor", className="seac-month-editor", style={"display": "none"}),
            html.Div(id="seac-chain-note", className="seac-chain-note"),
        ], id="seac-chain"),
        html.Div(id="seac-expression", className="seac-expression"),
        dcc.Store(id="seac-live-config"),
        dcc.Store(id="seac-statistics"),
        dcc.Store(id="seac-stat-rendered"),
        dcc.Store(id="seac-live-point"),
        dcc.Store(id="seac-live-rendered"),
        dcc.Interval(id="seac-live-tick", interval=10_000),
        html.Div('Live: select a structure and press Plot.',id='seac-live-status',
            style={'display': 'none'}),
        dcc.Loading([html.Div(id="seac-status", className="seac-status"),
                     dcc.Graph(id="seac-chart", figure=empty_figure(), config={"displaylogo": False, "scrollZoom": False,
                         "edits": {"shapePosition": True},
                         "responsive": True, "toImageButtonOptions": {"filename": "seac_seasonality", "scale": 2}}, className="seac-chart")]),
        html.Details([html.Summary("Chart notes"), html.Div(id="seac-notes", children="Edit weights, then press Plot. "
            "All years align to expiry. White marks the latest displayed year. "
            "Volume and open interest are not stored in the settlement database.")], className="seac-notes"),
    ], className="seac-builder")


def register_seac_callbacks(app):
    @app.callback(Output('seac-open-main', 'href'), Output('seac-open-main', 'title'),
                  Input('seac-product', 'value'), Input('seac-weights', 'data'),
                  Input('seac-selected-month', 'data'), Input('seac-leg-count', 'value'),
                  Input('seac-structure', 'value'))
    def main_dashboard_link(product, rows, selected, count, structure):
        try:
            if selected:
                rows = [apply_structure((rows or [{}])[0], selected, count, structure)]
            expression = expression_from_weights(rows)
            query = structure_query(product, expression)
            read_chart_link(query)
        except (ValueError, TypeError, KeyError) as error:
            return None, str(error)
        return 'http://127.0.0.1:8050/' + query, f'Open {product} {expression} in the main dashboard'

    @app.callback(Output('seac-product', 'value'), Output('seac-link-load', 'data'),
                  Input('seac-url', 'search'))
    def load_structure_link(search):
        try:
            linked = read_structure_link(search)
        except (ValueError, TypeError, KeyError):
            return no_update, no_update
        if not linked:
            return no_update, no_update
        return linked['product'], {**linked, 'token': uuid4().hex}

    @app.callback(Output('seac-alert-form', 'style'), Output('seac-alert-draft', 'data'),
                  Output('seac-alert-structure', 'children'), Output('seac-alert-target', 'value'),
                  Output('seac-alert-error', 'children'),
                  Input('seac-add-alert', 'n_clicks'), Input('seac-alert-cancel', 'n_clicks'),
                  State('seac-product', 'value'), State('seac-weights', 'data'),
                  State('seac-selected-month', 'data'), State('seac-leg-count', 'value'),
                  State('seac-structure', 'value'), prevent_initial_call=True)
    def open_alert_form(add, cancel, product, rows, selected, count, structure):
        set_props('seac-alert-result', {'children': ''})
        if ctx.triggered_id == 'seac-alert-cancel':
            return {'display': 'none'}, None, '', None, ''
        try:
            if selected:
                rows = [apply_structure((rows or [{}])[0], selected, count, structure)]
            expression = expression_from_weights(rows)
            checked = make_alert(product, expression, 0, 'above')
        except (ValueError, TypeError, KeyError) as error:
            return {'display': 'none'}, None, '', None, str(error)
        return {'display': 'flex'}, checked, f'{product} {expression}', None, ''

    @app.callback(Output('seac-alert-request', 'data'),
                  Input('seac-alert-save', 'n_clicks'), State('seac-alert-draft', 'data'),
                  State('seac-alert-target', 'value'), State('seac-alert-direction', 'value'),
                  prevent_initial_call=True)
    def prepare_alert_save(clicks, draft, target, direction):
        if not clicks or not draft:
            return no_update
        try:
            alert = make_alert(draft['product'], draft['structure'], target, direction, alert_id=draft['id'])
        except (ValueError, TypeError, KeyError) as error:
            set_props('seac-alert-result', {'children': str(error)})
            return no_update
        return {**alert, 'request': uuid4().hex}

    app.clientside_callback(
        """async function(alert) {
            if (!alert) return window.dash_clientside.no_update;
            window.dash_clientside.set_props('seac-alert-save', {disabled:true});
            try {
                const result = await window.saveSeacAlert(alert);
                window.dash_clientside.set_props('seac-alert-form', {style:{display:'none'}});
                return result.updated ? 'Alert updated.' : 'Alert added.';
            } catch (error) {
                return error.message;
            } finally {
                window.dash_clientside.set_props('seac-alert-save', {disabled:false});
            }
        }""", Output('seac-alert-result', 'children'), Input('seac-alert-request', 'data'),
        prevent_initial_call=True)

    @app.callback(Output('seac-plot', 'n_clicks'), Output('seac-link-plotted', 'data'),
                  Input('seac-weights', 'data'), State('seac-product', 'value'),
                  State('seac-link-load', 'data'), State('seac-link-plotted', 'data'),
                  State('seac-plot', 'n_clicks'), prevent_initial_call=True)
    def plot_link(rows, product, linked, plotted, clicks):
        if not linked or linked['token'] == plotted or linked['product'] != product:
            return no_update, no_update
        try:
            if expression_from_weights(rows) != linked['expression']:
                return no_update, no_update
        except (ValueError, TypeError, KeyError):
            return no_update, no_update
        return (clicks or 0) + 1, linked['token']

    app.clientside_callback(
        """function(visible, multiplier, days, currentMultiplier, stats) {
            const skip = window.dash_clientside.no_update;
            if (!stats) return skip;
            if (multiplier === null || !Number.isFinite(multiplier) || multiplier < 0 ||
                !Number.isInteger(days) || days < 1 || days > 365 || currentMultiplier === null ||
                !Number.isFinite(currentMultiplier) || currentMultiplier < 0) return skip;
            const graph = document.querySelector('#seac-chart .js-plotly-plot');
            if (!graph || !graph.layout || !graph.layout.meta || graph.layout.meta.stats !== stats.revision) return skip;
            visible = visible || [];
            function calculate(xs, values, excludeCurrent=false) {
              const mean=[], sd=[];
              for (const x of xs) {
                let count=0, average=0, m2=0;
                for (let i=0; i<stats.sourceX.length; i++) {
                    const day = stats.sourceX[i];
                    if (excludeCurrent ? (day < x-days || day >= x) : (day <= x-days || day > x)) continue;
                    for (const value of values[i]) {
                        if (value === null || !Number.isFinite(value)) continue;
                        count++;
                        const delta=value-average;
                        average+=delta/count;
                        m2+=delta*(value-average);
                    }
                }
                mean.push(count ? average : null);
                sd.push(count>1 ? Math.sqrt(Math.max(0,m2/(count-1))) : null);
              }
              return {mean, sd};
            }
            const otherValues = stats.sourceValues.map(row => row.filter((_,i) => i !== stats.currentColumn));
            const {mean, sd} = calculate(stats.x, otherValues);
            const current = calculate(stats.currentX, stats.currentValues, true);
            const finite = value => value !== null && Number.isFinite(value);
            const visibleX = new Set(stats.x);
            const visibleRows = stats.sourceValues.filter((_,i) => visibleX.has(stats.sourceX[i]));
            const columnCount = stats.sourceValues.length ? stats.sourceValues[0].length : 0;
            const olderEntries = Array.from({length:columnCount},(_,i)=>i).filter(i=>i!==stats.currentColumn)
                .map(i=>({column:i,values:visibleRows.map(row=>row[i]).filter(finite)})).filter(entry=>entry.values.length);
            const older = olderEntries.map(entry=>entry.values);
            const historical = older.flat();
            const ready = older.length >= 3 && historical.length >= 20;
            function quantile(values,p) {
                const sorted=values.slice().sort((a,b)=>a-b), at=(sorted.length-1)*p;
                const low=Math.floor(at), high=Math.ceil(at);
                return sorted[low]+(sorted[high]-sorted[low])*(at-low);
            }
            const otherColumns=olderEntries.map(entry=>entry.column);
            const windowRows=stats.x.map(x=>stats.sourceValues.filter((_,i)=>stats.sourceX[i]>x-days && stats.sourceX[i]<=x));
            function rollingZone(columns) {
                const low=[],high=[],counts=[];
                for (const rows of windowRows) {
                    const values=[],years=new Set();
                    for (const row of rows) for (const column of columns) {
                        if (finite(row[column])) {values.push(row[column]);years.add(column);}
                    }
                    const valid=values.length>=20 && years.size>=2;
                    low.push(valid ? quantile(values,.05) : null);
                    high.push(valid ? quantile(values,.95) : null);
                    counts.push(values.length);
                }
                return {low,high,counts};
            }
            const zone=ready ? rollingZone(otherColumns) : null;
            const foldZones=ready ? olderEntries.filter(entry=>entry.values.length>=5).map(entry=>({
                column:entry.column,...rollingZone(otherColumns.filter(column=>column!==entry.column))
            })) : [];
            const upper = mean.map((m,i) => sd[i] === null ? null : m + multiplier*sd[i]);
            const lower = mean.map((m,i) => sd[i] === null ? null : m - multiplier*sd[i]);
            const currentUpper = current.mean.map((m,i) => current.sd[i] === null ? null : m + currentMultiplier*current.sd[i]);
            const currentLower = current.mean.map((m,i) => current.sd[i] === null ? null : m - currentMultiplier*current.sd[i]);
            const visibilityKey=stats.revision+':'+JSON.stringify(visible);
            const bandIndices=stats.traces.concat(stats.currentTraces);
            const update = {
                x: [stats.x, stats.x, stats.x, stats.currentX, stats.currentX], y: [mean, upper, lower, currentUpper, currentLower],
                visible: ['mean','sd','sd','current','current'].map((key,i)=>
                    graph._seacVisibilityControls===visibilityKey ? graph.data[bandIndices[i]].visible :
                    visible.includes(key) ? true : 'legendonly'),
                name: ['Other years rolling mean', 'Other years mean + '+multiplier+' SD', 'Other years mean ± '+multiplier+' SD',
                    'Latest '+stats.currentYear+' mean + '+currentMultiplier+' SD', 'Latest '+stats.currentYear+' mean ± '+currentMultiplier+' SD']
            };
            const indices=stats.traces.concat(stats.currentTraces);
            function zoneUpdate(traces,bounds,name,hidden) {
                traces.forEach((trace,i)=>{
                    indices.push(trace);
                    const values=bounds ? (i ? bounds.high : bounds.low) : [];
                    const available=values.some(finite);
                    update.x.push(available ? stats.x : []);
                    update.y.push(available ? values : []);
                    const old=graph.data[trace].visible;
                    update.visible.push(available ? (old==='legendonly' || hidden && old===false ? 'legendonly' : true) : false);
                    update.name.push(name);
                });
            }
            zoneUpdate(stats.zoneTraces || [],zone,'Rolling historical P5–P95 (excludes '+stats.currentYear+')',false);
            (stats.foldZones || []).forEach(fold=>{
                const bounds=foldZones.find(item=>item.column===fold.column);
                zoneUpdate(fold.traces,bounds || null,'Held-out historical zones',true);
            });
            return Plotly.restyle(graph, update, indices).then(() => {
                graph._seacVisibilityControls=visibilityKey;
                return stats.revision;
            });
        }""",
        Output("seac-stat-rendered", "data"), Input("seac-stat-visible", "value"),
        Input("seac-sd-multiplier", "value"), Input("seac-rolling-days", "value"),
        Input("seac-current-sd", "value"), Input("seac-statistics", "data"))

    app.clientside_callback(
        """function(point, config) {
            const skip = window.dash_clientside.no_update;
            if (!point || !config || !point.bid || !point.ask || point.revision !== config.revision) return skip;
            const graph = document.querySelector('#seac-chart .js-plotly-plot');
            if (!graph || !graph.data || !graph.data[point.trace] ||
                graph.data[point.trace].name !== 'Live price') return skip;
            if (!graph.data[config.bidTrace] || graph.data[config.bidTrace].name !== 'Bid range' ||
                !graph.data[config.askTrace] || graph.data[config.askTrace].name !== 'Ask range') return skip;
            const stats = JSON.parse(JSON.stringify(config.baseStats));
            if (point.x.length) {
                const x=point.x[0], y=point.y[0];
                let i=stats.sourceX.indexOf(x);
                if(i<0) {
                    i=stats.sourceX.findIndex(value=>value>x);
                    if(i<0) i=stats.sourceX.length;
                    stats.sourceX.splice(i,0,x);
                    stats.sourceValues.splice(i,0,new Array(config.sourceColumns).fill(null));
                }
                stats.sourceValues[i][config.currentColumn]=y;
                stats.x=[...new Set(stats.x.concat(x))].sort((a,b)=>a-b);
                stats.currentX=[...new Set(stats.currentX.concat(x))].sort((a,b)=>a-b);
            }
            stats.currentValues=stats.sourceValues.map(row=>[row[config.currentColumn]]);
            return Plotly.restyle(graph, {
                x: [point.x,point.bid.x,point.ask.x],
                y: [point.y,point.bid.y,point.ask.y],
                text: [point.x.map(()=>null),point.bid.text,point.ask.text],
                hovertext: [point.x.map(()=>null),point.bid.hover,point.ask.hover]
            }, [point.trace,config.bidTrace,config.askTrace]).then(function() {
                window.dash_clientside.set_props('seac-statistics',{data:stats});
                return point.revision;
            });
        }""",
        Output("seac-live-rendered", "data"), Input("seac-live-point", "data"),
        State("seac-live-config", "data"))

    app.clientside_callback(
        "function(value) { window.seacMonthStructure = value; return value; }",
        Output("seac-structure-wheel", "data"), Input("seac-structure", "value"))

    @app.callback(Output("seac-exclude", "options"), Output("seac-exclude", "value"),
                  Input("seac-years", "value"), Input("seac-weights", "data"), State("seac-exclude", "value"))
    def exclusion_years(count, rows, excluded):
        try:
            years = latest_years(count, expression_from_weights(rows))
        except (ValueError, TypeError):
            return [], []
        return ([{"label": str(year), "value": year} for year in sorted(years, reverse=True)],
                [year for year in (excluded or []) if year in years])

    @app.callback(Output("seac-months", "children"), Input("seac-weights", "data"))
    def render_months(rows):
        return month_cells((rows or [{}])[0])

    @app.callback(Output("seac-weights", "data"), Output("seac-chain-note", "children"),
                  Output("seac-editor-error", "children"),
                  Output("seac-selected-month", "data"), Output("seac-month-editor", "style"),
                  Output("seac-editor-title", "children"), Output("seac-leg-count", "value"),
                  Output("seac-structure", "value"),
                  Input({"type": "seac-month", "code": ALL}, "n_clicks"),
                  Input({"type": "seac-month-clear", "code": ALL}, "n_clicks"),
                  Input("seac-close-month", "n_clicks"), Input("seac-product", "value"),
                  Input("seac-month-move", "data"),
                  Input('seac-link-load', 'data'),
                  State("seac-weights", "data"), State("seac-selected-month", "data"),
                  State("seac-leg-count", "value"), State("seac-structure", "value"))
    def edit_month(clicks, clear_clicks, _, product, move, linked, rows, selected, leg_count, structure):
        trigger = ctx.triggered_id
        if isinstance(trigger, dict) and not ctx.triggered[0].get("value"):
            return (no_update,) * 8
        row = (rows or [{}])[0]
        try:
            if 'seac-link-load.data' in ctx.triggered_prop_ids and linked:
                legs = parse_expression(linked['expression'])
                codes = set(contract_chain(product)) | {code for _, code in legs}
                row = {code: {'count': 0, 'structure': 'outright'} for code in sorted(
                    codes, key=lambda code: (int(code[1:]), MONTHS.index(code[0])))}
                for count, code in legs:
                    row[code] = {'count': count, 'structure': 'outright'}
                return [row], 'Loaded from alert', '', None, {'display': 'none'}, '', 0, 'outright'
            clearing = isinstance(trigger, dict) and trigger["type"] == "seac-month-clear"
            if selected and trigger != "seac-product" and not (clearing and trigger["code"] == selected):
                row = apply_structure(row, selected, leg_count, structure)
            if trigger == "seac-month-move":
                source, target = move["source"], move["target"]
                if source == target or source not in row or target not in row or not selection(row[source])["count"]:
                    return (no_update,) * 8
                row = {**row, target: dict(selection(row[source])), source: {"count": 0, "structure": "outright"}}
                return [row], f"Moved {source} to {target} · press Plot to update chart", "", None, {"display": "none"}, "", 0, "outright"
            if clearing:
                row = apply_structure(row, trigger["code"], 0, "outright")
                return [row], f"Cleared {trigger['code']} · press Plot to update chart", "", None, {"display": "none"}, "", 0, "outright"
            if isinstance(trigger, dict):
                code = trigger["code"]
                item = selection(row[code])
                # Do not rebuild buttons while opening: their reset click counts would close the popup.
                data = [row] if selected and selected != code else no_update
                return data, no_update, "", code, {"display": "flex"}, code, item["count"], item["structure"]
            if trigger == "seac-close-month":
                return [row], "Saved · press Plot to update chart", "", None, {"display": "none"}, "", 0, "outright"
            codes = contract_chain(product)
            row = {code: {"count": 0, "structure": "outright"} for code in codes}
            return [row], "Click a month · edits save when the popup closes · press Plot to update chart", "", None, {"display": "none"}, "", 0, "outright"
        except (ValueError, TypeError, KeyError, OSError) as error:
            return no_update, no_update, str(error), no_update, {"display": "flex"}, no_update, no_update, no_update

    @app.callback(Output("seac-expression", "children"),
                  Input("seac-weights", "data"), Input("seac-product", "value"))
    def expression_preview(rows, product):
        try:
            expression = f"{product} · {expression_from_weights(rows)}"
        except (ValueError, TypeError) as error:
            expression = str(error)
        return "Expression preview: " + expression

    @app.callback(Output("seac-chart", "figure"), Output("seac-status", "children"),
                  Output("seac-notes", "children"), Output("seac-live-config", "data"), Output("seac-statistics", "data"), Input("seac-plot", "n_clicks"),
                  Input('seac-zero-reference', 'data'), Input('seac-flags', 'value'),
                  *[State(name, "value") for name in ("seac-product", "seac-years", "seac-exclude",
                    "seac-window")],
                  State("seac-weights", "data"), State("seac-selected-month", "data"),
                  State("seac-leg-count", "value"), State("seac-structure", "value"),
                  State("seac-stat-visible", "value"), State("seac-sd-multiplier", "value"),
                  State("seac-rolling-days", "value"), State("seac-current-sd", "value"),
                  State('seac-plot-settings', 'data'), prevent_initial_call=True)
    def plot(_, zero_at, flags, product, years, exclude, window, rows, selected, leg_count, structure,
             stat_visible, multiplier, days, current_multiplier, plotted):
        view = "overlay"
        if ctx.triggered_id in ('seac-zero-reference', 'seac-flags'):
            if not plotted:
                raise PreventUpdate
            product, years, exclude, window, rows = (plotted[key] for key in ('product', 'years', 'exclude', 'window', 'rows'))
            selected = None
        try:
            if selected:
                rows = [apply_structure((rows or [{}])[0], selected, leg_count, structure)]
            expression = expression_from_weights(rows)
            if multiplier is None or not isfinite(float(multiplier)) or float(multiplier) < 0:
                raise ValueError("SD multiplier must be a nonnegative number")
            multiplier = float(multiplier)
            if current_multiplier is None or not isfinite(float(current_multiplier)) or float(current_multiplier) < 0:
                raise ValueError("Current-year SD multiplier must be a nonnegative number")
            current_multiplier = float(current_multiplier)
            if days is None or not isfinite(float(days)) or int(days) != float(days) or not 1 <= int(days) <= 365:
                raise ValueError("Rolling days must be a whole number from 1 to 365")
            days = int(days)
            requested = latest_years(years, expression)
            if window is None or not 1 <= float(window) <= 2000 or float(window) != int(window):
                raise ValueError("Lookback must be a whole number from 1 to 2000 working days")
            window, flags = int(window), flags or []
            if product not in PRODUCTS:
                raise ValueError("Select a supported product")
            signature = database_signature()
            if signature is None:
                raise ValueError("Master database unavailable")
            reference_day = today()
            anchor = parse_expression(expression)[0][1]
            expiry = OfficialExpiryLookup().get("CL" if product == "CL-CO" else product, anchor)
            if expiry is None:
                raise ValueError("An official anchor expiry is required for the today-relative experiment")
            # Fetch the weekday display window plus rolling-statistics warmup.
            fetch_window = max(1, -weekday_offset(reference_day, expiry) + window + 365)
            base = history(product, expression, min(requested), max(requested), fetch_window, tuple(signature))
            base = align_to_today(base, product, expression, reference_day, window)
            zero_at = zero_reference(zero_at, base['window_bounds'], weekday_offset(reference_day, expiry))
            result = prepare_result(base, requested, exclude, window, view, flags, zero_at)
            source = statistics_source(base, result, flags)
            year = max(requested)
            config = live_config(base, result, product, expression, window, view, flags)
            quote = fetch_live_quote(product, expression) if config else None
            set_props('seac-live-status',{'children':live_status(config,quote)})
            x, y = live_coordinates(config, quote)
            original_stats = {"x": result["combined"].index.tolist(), "sourceX": source.index.tolist(),
                "sourceValues": [[float(v) if pd.notna(v) else None for v in row] for row in source.to_numpy()],
                "currentX": result["series"][year].index.tolist() if year in result["series"] else []}
            if config:
                config["currentColumn"] = list(source.columns).index(year)
                config["sourceColumns"] = len(source.columns)
            settlement_frame = result['series'][year].copy() if year in result['series'] else None
            if x:
                day = pd.Timestamp(expiry) + pd.offsets.BDay(x[0])
                frame = result["series"][year]
                frame.loc[x[0], ["value", "date", "is_live"]] = [y[0], day, False]
                result["series"][year] = frame.sort_index()
                result["combined"].loc[x[0], year] = y[0]
                result["combined"] = result["combined"].sort_index()
                source.loc[x[0], year] = y[0]
                source = source.sort_index()
            title = f"{product} · {format_contract_label(expression)}"
            figure = SeasonalityPlotter().build_seasonality_figure(result, title, height=690)
            # Display all settlement years alongside the latest-year candles.
            figure.data = tuple(trace for trace in figure.data if trace.name != str(year))
            latest_seac_year = max(result["series"], default=None)
            for trace in figure.data:
                if trace.name in {str(value) for value in result["series"]}:
                    trace.visible = True
                    if trace.name == str(latest_seac_year):
                        trace.line.color = "white"
                        trace.line.width = 2
            bars, minute_message = pd.DataFrame(), "Latest year is excluded."
            if year not in set(exclude or []):
                add_seac_overlay(figure, settlement_frame, year)
                try:
                    bars, minute_message = daily_minute_bars(product, expression, reference_day.isoformat(),
                                                             str(expiry), tuple(signature), window)
                except (ValueError, OSError, RuntimeError, duckdb.Error) as error:
                    minute_message = f"Minute bars unavailable: {error}"
                if not bars.empty:
                    dates = pd.to_datetime(bars["timestamp"], utc=True).dt.tz_localize(None)
                    offsets = -np.busday_count(dates.values.astype('datetime64[D]'),
                                                np.datetime64(pd.Timestamp(expiry).date()))
                    baseline = result['baselines'].get(year, 0)
                    figure.add_trace(go.Candlestick(x=offsets, open=bars.open-baseline, high=bars.high-baseline,
                        low=bars.low-baseline, close=bars.close-baseline, name=f"{year} daily candles",
                        text=dates.dt.strftime("%Y-%m-%d"),
                        increasing=dict(line=dict(color="#22c55e", width=1), fillcolor="#22c55e"),
                        decreasing=dict(line=dict(color="#ef4444", width=1), fillcolor="#ef4444"),
                        hovertemplate="%{text}<br>O %{open:.4g} · C %{close:.4g}<br>L %{low:.4g} · H %{high:.4g}<extra></extra>"))
            statistics = add_statistics(figure, result["combined"], stat_visible or [], multiplier, days,
                                        source, max(requested),
                                        result["series"][max(requested)].index if max(requested) in result["series"] else [],
                                        current_multiplier)
            statistics["revision"] = uuid4().hex
            if config:
                config["baseStats"] = {**statistics, **original_stats}
            figure.update_layout(meta={"stats": statistics["revision"],
                'zeroReference': dict(x=zero_at, low=result['window_bounds'][0], high=result['window_bounds'][1])
                                 if 'zero' in flags else None})
            if 'zero' in flags:
                figure.add_shape(type='line', x0=zero_at, x1=zero_at, y0=0, y1=1,
                    xref='x', yref='paper', editable=True, name='zero-reference',
                    line=dict(color='#facc15', width=2, dash='dash'))
                figure.add_annotation(x=zero_at, y=1, xref='x', yref='paper', text='Zero reference',
                    showarrow=False, yshift=10, font=dict(color='#facc15', size=11))
            figure.update_layout(font=dict(family="Arial, sans-serif", size=12, color="#e5e7eb"),
                margin=dict(l=60, r=22, t=100, b=48), title=dict(x=.5, y=.98, xanchor="center", yanchor="top", font=dict(size=14)),
                yaxis_title="Price change from zero reference" if "zero" in flags else "Price",
                uirevision=f"seac:{product}:{expression}:{sorted(requested)}:{window}:{view}:{flags}",
                legend=dict(orientation="h", x=.5, xanchor="center", y=1.03))
            compact_hover(figure)
            figure.update_xaxes(range=result["window_bounds"], autorange=False, zeroline=True, zerolinecolor="#737373", showspikes=True)
            figure.update_layout(xaxis_rangeslider_visible=False)
            figure.update_yaxes(zeroline=True, zerolinecolor="#d4d4d4", gridcolor="#232323")
            figure.add_trace(go.Scatter(x=x, y=y, mode="markers", name="Live price", showlegend=False,
                marker=dict(size=7, color="#22c55e", line=dict(color="white", width=1)),
                hovertemplate="Live price<br>Value: %{y}<extra></extra>"))
            if config:
                config["trace"] = len(figure.data) - 1
                config["revision"] = uuid4().hex
            for side, color, fill, position in (("bid", "#60a5fa", "rgba(96,165,250,.3)", "top left"),
                                               ("ask", "#fbbf24", "rgba(251,191,36,.3)", "bottom right")):
                point = side_point(config, quote, side)
                figure.add_trace(go.Scatter(x=point["x"], y=point["y"], text=point["text"],
                    mode="lines+text", name=side.title() + " range", cliponaxis=False, showlegend=False,
                    line=dict(color=color,width=2),fill="toself",fillcolor=fill,
                    hovertext=point["hover"],hoveron="points+fills",
                    textposition=position, textfont=dict(color=color, size=12),
                    hovertemplate="%{hovertext}<extra></extra>"))
                if config:
                    config[side + "Trace"] = len(figure.data) - 1
            observations = sum(len(frame) for frame in result["series"].values())
            status = f"{len(bars):,} daily minute-based bars · {len(result['series'])} settlement years · {observations:,} settlement observations · Today −{window} to +{window} weekdays"
            notes = [html.P("Latest-year bars use only aligned minute prices within each UTC day's 10th–90th percentile range. "
                            "Open/close are the first/last retained prices; high/low are the retained extremes. "
                            "These filtered bars are not exchange trade OHLC. "
                            "Settlement lines start visible. Other SD and Latest SD bands start hidden; use their controls or legend entries to show them. "
                            "Press Plot to refresh stored bars after a database update or changing Today ± weekdays. "
                            "The other-years rolling mean, historical P5–P95 zone and held-out zones start hidden; use their legend entries to show them. "
                            "All years align to expiry. Gaps are not filled. The green dot uses the local live-price server "
                            "and refreshes every 10 seconds. Blue/yellow bands show the lowest-to-highest available bid/ask "
                            "across discovered constructions, with raw price labels. Hover shows the range and construction count. "
                            "Only constructions with fresh bid and ask prices for every required component are included. "
                            "Each construction has its own paired sides; band endpoints can come from different constructions. "
                            "These are discovered alternatives, not an exhaustive market range. The green reference midpoint "
                            "continues to drive the current-year statistics without changing the stored OHLC bars. "
                            "Quotes older than 2 minutes are hidden. No volume/OI data is included.")]
            if 'zero' in flags:
                notes.append(html.P('Drag the yellow zero-reference line, or scroll over it to move one weekday. '
                    'Each year uses its nearest observed settlement within the plotted window; ties use the earlier day. '
                    'The line starts at today. No missing settlements are interpolated for rebasing.'))
            if minute_message:
                notes.append(html.P(minute_message))
            notes += [html.Div(warning) for warning in base.get("warnings", [])[:25]]
            notes.append(html.P("Other-years rolling mean and sample SD exclude the latest selected contract year. "
                                "The latest-year rolling mean and SD use the preceding N weekdays, excluding the day being evaluated "
                                "and therefore excluding today's live observation from today's band. Other-years windows include the current point. Missing values are not filled. "
                                "SD requires at least two observations. Earlier history warms up the visible window."))
            set_props('seac-plot-settings', {'data': dict(product=product, years=years, exclude=exclude,
                                                        window=window, rows=rows)})
            return figure, html.Span(status, style={'display': 'none'}), notes, config, statistics
        except (ValueError, TypeError, KeyError, OSError, RuntimeError, duckdb.Error) as error:
            set_props('seac-live-status',{'children':'Live paused: correct the plot settings and press Plot.'})
            return empty_figure("Unable to plot these settings"), html.Span(str(error), className="seac-error"), str(error), None, None

    @app.callback(Output("seac-live-point", "data"), Output('seac-live-status','children'),
                  Input("seac-live-tick", "n_intervals"), State("seac-live-config", "data"), prevent_initial_call=True)
    def refresh_live_dot(_, config):
        if not config:
            raise PreventUpdate
        quote = fetch_live_quote(config["product"], config["expression"])
        x, y = live_coordinates(config, quote)
        return ({"revision": config["revision"], "trace": config["trace"], "x": x, "y": y,
                 "bid": side_point(config, quote, "bid"), "ask": side_point(config, quote, "ask")},live_status(config,quote))

