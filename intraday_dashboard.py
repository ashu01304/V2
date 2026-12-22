"""Intraday contract backtest dashboard (port 8062)."""

import argparse
import hashlib
import itertools
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from threading import Event, Lock

import numpy as np
from pathlib import Path

import duckdb
import pandas as pd
import plotly.graph_objects as go
from dash import ALL, Dash, Input, Output, State, ctx, no_update, dash_table, dcc, html
from flask import send_file

from dashboard_components.contract_selector import ContractSelector
from dashboard_components.price_alerts import PRODUCTS


ROOT = Path(__file__).resolve().parent
app = Dash(
    __name__, title="Intraday backtests", update_title=None,
    assets_folder="intraday_dashboard_assets",
    assets_ignore=r"^(?!intraday\.css$).*",
    external_stylesheets=["/shared/alerts.css"],
)


@app.server.get("/shared/<name>")
def shared_asset(name):
    paths = {
        "alerts.css": ROOT / "alerts_dashboard_assets" / "alerts.css",
    }
    if name not in paths:
        return "Not found", 404
    return send_file(paths[name])


class RememberedContractSelector(ContractSelector):
    def change(self, product, kind, count, state, trigger, **kwargs):
        if trigger is None and state and state.get('product') == product:
            cell = (state.get('cells') or {}).get(state.get('selected'))
            if cell:
                kind, count = cell['kind'], cell['count']
        return super().change(product, kind, count, state, trigger, **kwargs)


selector = RememberedContractSelector("intraday", product_id="alerts-product")


def remember_dashboard_settings(component):
    """Persist editable preferences, excluding transient jobs, results and prices."""
    if isinstance(component, (list, tuple)):
        for child in component:
            remember_dashboard_settings(child)
        return component
    if not hasattr(component, '_prop_names'):
        return component
    component_id = getattr(component, 'id', None)
    if isinstance(component, (dcc.Input, dcc.Dropdown, dcc.Checklist)) and component_id not in (
            'bt-trade', selector.ids['kind'], selector.ids['count']):
        component.persistence = 'intraday-settings-v1'
        component.persistence_type = 'local'
        component.persisted_props = ['value']
    if isinstance(component, dcc.Store) and component_id == selector.ids['state']:
        component.storage_type = 'local'
    remember_dashboard_settings(getattr(component, 'children', None))
    return component


def layout():
    return remember_dashboard_settings(html.Main([
        html.Section([
            html.Div([
                html.Label(["Product", dcc.Dropdown(PRODUCTS, "CL", id="alerts-product",
                                             clearable=False, searchable=False)], className="field"),
                html.Code(id="alerts-expression"),
            ], className="contract-heading"),
            selector.layout(),
        ], className="contract-panel"),
        backtest_layout(),
    ], className="intraday-app"))


def empty_chart(message):
    figure = go.Figure().update_layout(
        template="plotly_dark", height=610, paper_bgcolor="#191919", plot_bgcolor="#191919",
        margin={"l": 65, "r": 25, "t": 55, "b": 55},
        xaxis={"title": "Available observations (London time)", "type": "linear"}, yaxis={"title": "Price", "tickformat": ".2f", "hoverformat": ".2f"},
    )
    if message:
        figure.add_annotation(text=message, x=0.5, y=0.5, xref="paper", yref="paper", showarrow=False)
    return figure


# Scheduled-entry research engine: copied as source, never executes notebook cells.
MONTHS = 'FGHJKMNQUVXZ'
KINDS = {'spread': (1, -1), 'fly': (1, -2, 1)}

@dataclass
class ExperimentConfig:
    start_date: str = '2026-11-02'
    end_date: str = '2026-12-07'
    test_start: str | None = None
    timezone: str = 'Europe/London'
    entry_times: tuple = ('09:00', '12:00', '15:00')
    kinds_by_product: dict = field(default_factory=lambda: {
        'CL': ('spread', 'fly'), 'CO': ('spread', 'fly'), 'BOX': ('spread', 'fly')})
    front_ranks: tuple = (1, 2, 3)
    roll_business_days: int = 2
    exit_modes: tuple = ('hybrid',)
    holding_minutes: tuple = (30, 60)
    tp_ticks: tuple = (5, 10)
    sl_ticks: tuple = (5, 10)
    barrier_max_minutes: int = 240
    side_modes: tuple = ('long', 'short')
    session_flat_time: str | None = '21:00'
    entry_tolerance_minutes: int = 1
    exit_tolerance_minutes: int = 1
    max_path_gap_minutes: int = 2
    minimum_ranking_trades: int = 5
    max_planned_entries: int = 250_000
    allow_large_run: bool = False
    tick_sizes: dict = field(default_factory=lambda: {'CL': .01, 'CO': .01, 'BOX': .01})
    price_multipliers_usd: dict = field(default_factory=lambda: {'CL': 1000., 'CO': 1000., 'BOX': 1000.})
    # Illustrative fees, not broker/exchange rates. Replace before interpreting net P&L.
    commission_usd_per_leg_side: float = 1.
    slippage_ticks_per_leg_side: float = .5
    round_trip_cost_ticks: float = 0.
    box_underlying_legs: int = 2

    def validate(self):
        start, end = map(pd.Timestamp, (self.start_date, self.end_date))
        if not start < end:
            raise ValueError('Use start_date before end_date')
        if self.test_start is not None and not start <= pd.Timestamp(self.test_start) <= end:
            raise ValueError('Test split must be inside the date range')
        pd.Timestamp(self.start_date).tz_localize(self.timezone)
        for value in self.entry_times:
            datetime.strptime(value, '%H:%M')
        if not self.entry_times or len(set(self.entry_times)) != len(self.entry_times):
            raise ValueError('Provide distinct HH:MM entry times')
        if self.session_flat_time:
            datetime.strptime(self.session_flat_time, '%H:%M')
        if not self.kinds_by_product or set(self.kinds_by_product) - {'CL', 'CO', 'BOX'}:
            raise ValueError('Products must be CL, CO and/or BOX')
        for product, kinds in self.kinds_by_product.items():
            if not kinds or set(kinds) - set(KINDS):
                raise ValueError('CL, CO and BOX support spreads and flies')
            for mapping in (self.tick_sizes, self.price_multipliers_usd):
                value = mapping.get(product)
                if value is None or not np.isfinite(value) or value <= 0:
                    raise ValueError(f'Provide positive tick size / price multiplier for {product}')
        if self.exit_modes != ('hybrid',):
            raise ValueError('Exit rule is always TP / SL / deadline, whichever comes first')
        if self.side_modes != ('long', 'short'):
            raise ValueError('Every scan runs Long-only and Short-only separately')
        for name in ('barrier_max_minutes', 'max_path_gap_minutes',
                     'minimum_ranking_trades', 'max_planned_entries', 'box_underlying_legs'):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f'{name} must be a positive integer')
        for name in ('roll_business_days', 'entry_tolerance_minutes', 'exit_tolerance_minutes'):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f'{name} must be a non-negative integer')
        if any(not isinstance(value, int) or isinstance(value, bool) or value < 1 for value in self.front_ranks):
            raise ValueError('Front ranks must be positive integers')
        for name in ('holding_minutes', 'tp_ticks', 'sl_ticks'):
            values = getattr(self, name)
            if not values or any(isinstance(x, bool) or not np.isfinite(x) or x <= 0 for x in values):
                raise ValueError(f'{name} must contain positive values')
        for name in ('commission_usd_per_leg_side', 'slippage_ticks_per_leg_side'):
            if not np.isfinite(getattr(self, name)) or getattr(self, name) < 0:
                raise ValueError(f'{name} must be non-negative')

def _ordinal(code):
    return (2000 + int(code[1:])) * 12 + MONTHS.index(code[0])

def _month(ordinal):
    return MONTHS[ordinal % 12] + f'{ordinal // 12 % 100:02d}'

def load_expiry_calendar(path):
    frame = pd.read_csv(path, usecols=['symbol', 'contract_code', 'expiry_date'], dtype=str)
    frame['symbol'] = frame['symbol'].str.upper()
    frame['contract_code'] = frame['contract_code'].str.upper()
    frame['expiry_date'] = pd.to_datetime(frame['expiry_date'], errors='raise').dt.normalize()
    frame = frame[frame['symbol'].isin(['CL', 'CO'])].copy()
    if frame.duplicated(['symbol', 'contract_code']).any():
        raise ValueError('Expiry calendar has duplicate product/month entries')
    return frame

def build_plan(config, expiries):
    """Point-in-time front ranking from the calendar; never choose by price coverage."""
    config.validate()
    frame = expiries.copy()
    frame['expiry_date'] = pd.to_datetime(frame['expiry_date']).dt.normalize()
    frame['roll_date'] = frame['expiry_date'] - pd.offsets.BDay(config.roll_business_days)
    calendar = {symbol: {row.contract_code: row for row in group.itertuples()}
                for symbol, group in frame.groupby('symbol')}
    rows, audit = [], []
    for day in pd.bdate_range(config.start_date, config.end_date):
        active = {symbol: {month for month, row in calendar.get(symbol, {}).items() if day < row.roll_date}
                  for symbol in ('CL', 'CO')}
        for product, kinds in config.kinds_by_product.items():
            eligible = active['CL'] & active['CO'] if product == 'BOX' else active[product]
            if not eligible:
                audit.append(dict(date=str(day.date()), product=product, reason='no_eligible_expiries'))
                continue
            front = min(map(_ordinal, eligible))
            for kind, rank in itertools.product(kinds, config.front_ranks):
                weights = KINDS[kind]
                months = [_month(front + rank - 1 + i) for i in range(len(weights))]
                instrument = f'{product}_{kind.upper()}_F{rank}'
                if not set(months).issubset(eligible):
                    audit.append(dict(date=str(day.date()), product=product, instrument=instrument,
                                      reason='missing_or_rolled_calendar_month'))
                    continue
                suffix = {'spread': '1MS', 'fly': '1MF'}[kind]
                source_product = 'CL-CO' if product == 'BOX' else product
                rows.append(dict(date=str(day.date()), product=product, kind=kind, rank=rank,
                                 instrument=instrument, structure=f'{source_product} {months[0]} {suffix}',
                                 months=json.dumps(months), weights=json.dumps(weights),
                                 leg_units=sum(abs(x) for x in weights) * (config.box_underlying_legs if product == 'BOX' else 1)))
    columns = ['date', 'product', 'kind', 'rank', 'instrument', 'structure', 'months', 'weights', 'leg_units']
    return pd.DataFrame(rows, columns=columns), pd.DataFrame(audit)

def scenarios(config):
    return [dict(exit_mode='hybrid', hold_minutes=float(hold), tp_ticks=tp, sl_ticks=sl)
            for tp, sl, hold in itertools.product(config.tp_ticks, config.sl_ticks, config.holding_minutes)]


def grid_size(plan, config):
    return dict(plan_rows=len(plan), instruments=plan['instrument'].nunique(),
                parameter_sets=len(scenarios(config)), sides=len(config.side_modes),
                planned_entries=len(plan) * len(config.entry_times) * len(scenarios(config)) * len(config.side_modes))

def _local(day, clock, zone):
    return pd.Timestamp(f'{day} {clock}').tz_localize(zone, ambiguous='raise', nonexistent='raise').tz_convert('UTC')

def _clean_series(frame):
    frame = frame[['timestamp', 'price']].copy()
    frame['timestamp'] = pd.to_datetime(frame['timestamp'], utc=True)
    frame['price'] = pd.to_numeric(frame['price'], errors='coerce')
    frame = frame[np.isfinite(frame['price']) & frame['timestamp'].notna()]
    return frame.drop_duplicates('timestamp', keep='last').sort_values('timestamp').set_index('timestamp')['price']

def load_histories(plan, config, database_path, cache=None, refresh=False, progress=None, database=None,
                   cancel_check=None, on_reader=None):
    """Observed historical prices; optional in-memory reuse only, no file cache/export."""
    database_path=Path(database_path)
    stat=database_path.stat()
    signature=f'{stat.st_size}:{stat.st_mtime_ns}'
    cache={} if cache is None else cache
    histories,coverage={},[]
    reader,owns_reader=database,False
    grouped=list(plan.groupby('structure',sort=True))
    try:
        for number,(structure,rows) in enumerate(grouped,1):
            if cancel_check:
                cancel_check()
            row=rows.iloc[0]
            first_day = config.start_date if rows['date'].min() == plan['date'].min() else rows['date'].min()
            last_day = config.end_date if rows['date'].max() == plan['date'].max() else rows['date'].max()
            start=_local(first_day,'00:00',config.timezone)
            end_day=str((pd.Timestamp(last_day)+pd.Timedelta(days=1)).date())
            end=_local(end_day,'00:00',config.timezone)+pd.Timedelta(minutes=max(config.barrier_max_minutes,*config.holding_minutes)+config.exit_tolerance_minutes)
            fetched_only = row['product'] != 'BOX'
            identity=dict(signature=signature,structure=structure,months=row['months'],weights=row['weights'],
                          start=start.isoformat(),end=end.isoformat(),fetched_only=fetched_only,
                          fill_live_gaps=False,normalize_spikes=False,
                          box_source='shared_CL_CO_calendar_resolver' if row['product']=='BOX' else None)
            key=hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()
            try:
                if key in cache and not refresh:
                    series,metadata=cache[key]
                    origin='memory'
                else:
                    if reader is None:
                        from market_data.queries import MarketData
                        reader,owns_reader=MarketData(database_path),True
                    if on_reader:
                        on_reader(reader)
                    if cancel_check:
                        cancel_check()
                    if row['product']=='BOX':
                        # Same DataClient + CL-CO structure used by the price plot.
                        # Retain observed quotes: the plot's optional centred spike
                        # filter looks ahead and must not affect historical fills.
                        from market_data.data_client import DataClient
                        with DataClient(database=reader) as client:
                            response=client.minute(structure,start=start,end=end,interval=None,
                                                   fetched_only=False,fill_live_gaps=False,normalize_spikes=False)
                        prices,recipe=response['data'],response['recipe']
                    else:
                        from market_data.minute_resolver import resolve
                        response=resolve(structure,reader,start=start,end=end,interval=None,
                                         fetched_only=True,fill_live_gaps=False,normalize_spikes=False)
                        prices,recipe=response['data'],response['recipe']
                    if cancel_check:
                        cancel_check()
                    series=_clean_series(prices)
                    if series.empty:
                        raise ValueError('No aligned observed prices in this range')
                    metadata=dict(**identity,recipe=recipe)
                    cache[key]=(series,metadata)
                    origin='database'
                histories[structure]=series
                coverage.append(dict(structure=structure,rows=len(series),first=series.index.min(),
                                     last=series.index.max(),status='ok',source=origin,
                                     database_signature=metadata.get('signature',signature),
                                     recipe=json.dumps(metadata.get('recipe',{})),message=''))
            except (ValueError,RuntimeError,OSError) as error:
                coverage.append(dict(structure=structure,rows=0,status='unavailable',source='none',
                                     recipe='',message=str(error)[:300]))
            if progress and (number==len(grouped) or number%10==0):
                progress(f'History {number}/{len(grouped)} requests; {len(histories)} available')
    finally:
        if on_reader:
            on_reader(None)
        if owns_reader:
            reader.close()
    return histories,pd.DataFrame(coverage)

def _quote(series, timestamp, tolerance, before=False):
    if series is None or series.empty:
        return None
    i = series.index.searchsorted(timestamp, side='right') - 1 if before else series.index.searchsorted(timestamp, side='left')
    if i < 0 or i >= len(series):
        return None
    actual = series.index[i]
    lag = timestamp - actual if before else actual - timestamp
    if lag > pd.Timedelta(minutes=tolerance):
        return None
    return actual, float(series.iloc[i])

def _direction(side):
    if side not in ('long', 'short'):
        raise ValueError('Trade direction must be long or short')
    return 1 if side == 'long' else -1


def _deadline(entry_time, date, spec, config):
    end = entry_time + pd.Timedelta(minutes=spec['hold_minutes'])
    reason = 'TIME_HOLD'
    if config.session_flat_time:
        flat = _local(date, config.session_flat_time, config.timezone)
        if flat <= entry_time:
            return None, 'entry_after_session_flat'
        if flat <= end:
            end, reason = flat, 'SESSION_CLOSE'
    return end, reason

def simulate_trade(series, date, entry_clock, product, side, spec, leg_units, config):
    """First observed TP/SL hit, otherwise a deadline fill at the last known price."""
    scheduled = _local(date, entry_clock, config.timezone)
    quote = _quote(series, scheduled, config.entry_tolerance_minutes)
    if quote is None:
        return None, 'missing_entry'
    sign = _direction(side)
    entry_time, entry_price = quote
    deadline, timed_reason = _deadline(entry_time, date, spec, config)
    if deadline is None:
        return None, timed_reason
    # No price after the deadline may trigger a barrier or supply the exit fill.
    path = series.iloc[series.index.searchsorted(entry_time, side='right'):
                       series.index.searchsorted(deadline, side='right')]
    tick, multiplier = config.tick_sizes[product], config.price_multipliers_usd[product]
    changes = sign * (path.to_numpy(dtype=float) - entry_price) / tick
    exit_index = None
    reason = timed_reason
    if len(path):
        hits = np.flatnonzero((changes >= spec['tp_ticks'] - 1e-8) | (changes <= -spec['sl_ticks'] + 1e-8))
        if len(hits):
            exit_index = int(hits[0])
            reason = 'TP' if changes[exit_index] >= spec['tp_ticks'] - 1e-8 else 'SL'
    if exit_index is not None:
        exit_time = price_time = path.index[exit_index]
        exit_price = float(path.iloc[exit_index])
        fill_method = 'observed'
    else:
        exit_time = deadline
        price_time, exit_price = (path.index[-1], float(path.iloc[-1])) if len(path) else (entry_time, entry_price)
        fill_method = 'observed' if price_time == deadline else 'last_observed_at_deadline'
    gross_ticks = float(sign * (exit_price-entry_price) / tick)
    cost_ticks = float(config.round_trip_cost_ticks)
    cost = cost_ticks * tick * multiplier
    gross_usd = gross_ticks * tick * multiplier
    return dict(scheduled_time=scheduled, entry_time=entry_time, entry_price=entry_price,
                direction='long' if sign > 0 else 'short', deadline=deadline,
                tp_price=(entry_price + sign * spec['tp_ticks'] * tick) if spec['tp_ticks'] is not None else np.nan,
                sl_price=(entry_price - sign * spec['sl_ticks'] * tick) if spec['sl_ticks'] is not None else np.nan,
                leg_units=int(leg_units), status='closed', exit_reason=reason,
                exit_time=exit_time, exit_price=exit_price, exit_price_time=price_time,
                exit_price_age_minutes=float((exit_time-price_time) / pd.Timedelta(minutes=1)),
                exit_fill_method=fill_method, gross_ticks=gross_ticks, net_ticks=gross_ticks-cost_ticks,
                gross_usd=gross_usd, net_usd=gross_usd-cost, cost_usd=cost, cost_ticks=cost_ticks,
                r_multiple=(gross_ticks-cost_ticks)/spec['sl_ticks'] if spec['sl_ticks'] else np.nan,
                holding_actual_minutes=float((exit_time-entry_time) / pd.Timedelta(minutes=1))), None


def _period(entry_time, terminal, config):
    if config.test_start is None:
        return 'all'
    split = _local(config.test_start, '00:00', config.timezone)
    if entry_time >= split:
        return 'test'
    return 'train' if terminal < split else 'boundary'

def run_grid(plan, histories, config, progress=None, cancel_check=None):
    config.validate()
    size = grid_size(plan, config)
    if size['planned_entries'] > config.max_planned_entries and not config.allow_large_run:
        raise ValueError(f"{size['planned_entries']:,} planned entries exceed the safety limit; reduce the grid or explicitly allow_large_run")
    trades, audit, strategies = [], [], []
    groups = list(plan.groupby('instrument', sort=True))
    for number, (instrument, rows) in enumerate(groups, 1):
        rows = rows.sort_values('date')
        first = rows.iloc[0]
        contract_name = contract_display_name(rows)
        for clock, side, spec in itertools.product(config.entry_times, config.side_modes, scenarios(config)):
            if cancel_check:
                cancel_check()
            parameters = dict(instrument=instrument, contract_name=contract_name, product=first['product'], kind=first['kind'], rank=int(first['rank']),
                              entry_clock=clock, side_mode=side, **spec)
            strategy_id = hashlib.sha256(json.dumps(parameters, sort_keys=True).encode()).hexdigest()[:16]
            strategies.append(dict(strategy_id=strategy_id, **parameters))
            busy_until = None
            for _, row in rows.iterrows():
                if cancel_check:
                    cancel_check()
                scheduled = _local(row['date'], clock, config.timezone)
                base = dict(strategy_id=strategy_id, date=row['date'], structure=row['structure'], **parameters)
                if busy_until is not None and scheduled <= busy_until:
                    audit.append(dict(**base, period=_period(scheduled, scheduled, config), reason='position_open'))
                    continue
                series = histories.get(row['structure'])
                if series is None or series.empty:
                    audit.append(dict(**base, period=_period(scheduled, scheduled, config), reason='missing_history'))
                    continue
                trade, error = simulate_trade(series, row['date'], clock, row['product'], side, spec, row['leg_units'], config)
                if error:
                    audit.append(dict(**base, period=_period(scheduled, scheduled, config), reason=error))
                    continue
                terminal = trade['exit_time'] if trade['status'] == 'closed' else trade['deadline']
                busy_until = terminal
                period = _period(trade['entry_time'], terminal, config)
                trades.append(dict(**base, period=period, **trade))
                audit.append(dict(**base, period=period, reason='entered' if trade['status'] == 'closed' else 'unresolved_' + trade['exit_reason']))
        if progress and (number == len(groups) or number % 5 == 0):
            progress(f"Backtest {number}/{len(groups)} instrument families; {len(trades):,} entries")
    return dict(trades=pd.DataFrame(trades), audit=pd.DataFrame(audit), strategies=pd.DataFrame(strategies), estimate=size)

def _metrics(trades):
    closed = trades[trades['status'].eq('closed')].sort_values('exit_time') if len(trades) else trades
    n = len(closed)
    ticks = closed['net_ticks'].to_numpy() if n else np.array([])
    usd = closed['net_usd'].to_numpy() if n else np.array([])
    gains, losses = float(usd[usd > 1e-8].sum()), float(-usd[usd < -1e-8].sum())
    curve = np.r_[0., np.cumsum(usd)]
    return dict(trades=n, unresolved=int(trades['status'].ne('closed').sum()) if len(trades) else 0,
                net_ticks=float(ticks.sum()), net_usd=float(usd.sum()),
                gross_usd=float(closed['gross_usd'].sum()) if n else 0.,
                costs_usd=float(closed['cost_usd'].sum()) if n else 0.,
                expectancy_ticks=float(ticks.mean()) if n else np.nan,
                expectancy_usd=float(usd.mean()) if n else np.nan,
                win_rate=float((usd > 1e-8).mean() * 100) if n else np.nan,
                average_win_usd=float(usd[usd > 1e-8].mean()) if (usd > 1e-8).any() else np.nan,
                average_loss_usd=float(usd[usd < -1e-8].mean()) if (usd < -1e-8).any() else np.nan,
                profit_factor=gains / losses if losses else np.inf if gains else np.nan,
                max_closed_drawdown_usd=float((np.maximum.accumulate(curve) - curve).max()),
                average_r=float(closed['r_multiple'].mean()) if n else np.nan,
                average_holding_minutes=float(closed['holding_actual_minutes'].mean()) if n else np.nan)

def score_results(results, config, cancel_check=None):
    rows = []
    trades, audit = results['trades'], results['audit']
    trade_groups = {key: value for key, value in trades.groupby('strategy_id')} if len(trades) else {}
    audit_groups = {key: value for key, value in audit.groupby('strategy_id')} if len(audit) else {}
    for parameters in results['strategies'].to_dict('records'):
        if cancel_check:
            cancel_check()
        selected = trade_groups.get(parameters['strategy_id'], pd.DataFrame())
        checks = audit_groups.get(parameters['strategy_id'], pd.DataFrame())
        for period in (('train', 'test', 'all') if config.test_start is not None else ('all',)):
            subset = selected if period == 'all' or not len(selected) else selected[selected['period'].eq(period)]
            scheduled = checks if period == 'all' or not len(checks) else checks[checks['period'].eq(period)]
            metrics = _metrics(subset)
            planned = len(scheduled)
            eligible = metrics['trades'] >= config.minimum_ranking_trades
            rows.append(dict(**parameters, period=period, **metrics, planned_entries=planned,
                             skipped_entries=sum(not str(reason).startswith(('entered', 'unresolved_')) for reason in scheduled.get('reason', [])),
                             closed_coverage_pct=100 * metrics['trades'] / planned if planned else np.nan,
                             eligible=eligible, score=metrics['expectancy_ticks'] if eligible else np.nan))
    return pd.DataFrame(rows)

def heatmap_figure(scores, instrument, period='train', mode='hybrid', tp=None, sl=None):
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots
    if scores.empty:
        return go.Figure().add_annotation(text='No scored strategies', showarrow=False)
    selected = scores[scores['instrument'].eq(instrument) & scores['period'].eq(period) & scores['exit_mode'].eq(mode)].copy()
    if mode != 'fixed':
        selected = selected[selected['tp_ticks'].eq(tp) & selected['sl_ticks'].eq(sl)]
    figure = make_subplots(rows=1, cols=2, subplot_titles=['Long only', 'Short only'])
    finite = selected['expectancy_ticks'].dropna() if len(selected) else pd.Series(dtype=float)
    limit = max(float(finite.abs().max()), .01) if len(finite) else 1.
    for col, side in enumerate(('long', 'short'), 1):
        subset = selected[selected['side_mode'].eq(side)]
        if subset.empty:
            continue
        matrix = subset.pivot(index='entry_clock', columns='hold_minutes', values='expectancy_ticks').sort_index()
        counts = subset.pivot(index='entry_clock', columns='hold_minutes', values='trades').reindex_like(matrix)
        figure.add_trace(go.Heatmap(z=matrix.to_numpy(), x=matrix.columns.tolist(), y=matrix.index.tolist(),
                                   customdata=counts.to_numpy(), colorscale='RdYlGn', zmin=-limit, zmax=limit,
                                   showscale=col == 2, colorbar={'title': 'Net ticks/trade'},
                                   hovertemplate='Hold %{x} min<br>Entry %{y}<br>Net expectancy %{z:.2f} ticks<br>Trades %{customdata}<extra></extra>'), row=1, col=col)
        figure.update_xaxes(title_text='Holding limit (minutes)', row=1, col=col)
    figure.update_layout(title=f'{instrument} · {period} · {mode} · net expectancy', template='plotly_dark', height=440)
    return figure

def training_selections(scores):
    """Choose one configuration per instrument/side using training data only."""
    if scores.empty:
        return pd.DataFrame()
    train = scores[scores['period'].eq('train') & scores['eligible']].sort_values(
        ['score', 'trades', 'max_closed_drawdown_usd', 'strategy_id'], ascending=[False, False, True, True])
    picks = train.groupby(['instrument', 'side_mode'], sort=False).head(1)
    selected = picks[['strategy_id', 'instrument', 'side_mode', 'entry_clock', 'exit_mode', 'hold_minutes', 'tp_ticks', 'sl_ticks',
                      'trades', 'expectancy_ticks', 'net_usd']].rename(columns={
                          'trades': 'train_trades', 'expectancy_ticks': 'train_expectancy_ticks', 'net_usd': 'train_net_usd'})
    test = scores[scores['period'].eq('test')][['strategy_id', 'trades', 'expectancy_ticks', 'net_usd', 'win_rate', 'max_closed_drawdown_usd']]
    return selected.merge(test.rename(columns={key: 'test_' + key for key in test.columns if key != 'strategy_id'}), on='strategy_id', how='left')

def equity_figure(trades, strategy_id, timezone='Europe/London'):
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots
    figure = make_subplots(rows=2, cols=1, shared_xaxes=True, subplot_titles=['Cumulative net P&L', 'Closed-trade drawdown'])
    subset = trades[(trades['strategy_id'].eq(strategy_id)) & trades['status'].eq('closed')].copy() if len(trades) else trades
    if len(subset):
        subset = subset.sort_values('exit_time')
        dates = pd.to_datetime(subset['exit_time'], utc=True).dt.tz_convert(timezone).dt.date
        daily = subset.groupby(dates)['net_usd'].sum()
        equity = daily.cumsum()
        # Drawdown includes a starting equity of zero.
        peaks = np.maximum.accumulate(np.r_[0., equity.to_numpy()])[1:]
        figure.add_trace(go.Scatter(x=daily.index, y=equity, name='Net USD'), row=1, col=1)
        figure.add_trace(go.Scatter(x=daily.index, y=equity.to_numpy() - peaks, name='Drawdown USD', fill='tozeroy'), row=2, col=1)
    figure.update_layout(template='plotly_dark', height=580, title=f'Strategy {strategy_id} · daily closed P&L')
    return figure

def distribution_figure(trades, strategy_id, timezone='Europe/London'):
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots
    figure = make_subplots(rows=1, cols=2, subplot_titles=['Monthly net P&L', 'Trade P&L distribution'])
    subset = trades[trades['strategy_id'].eq(strategy_id) & trades['status'].eq('closed')].copy() if len(trades) else trades
    if len(subset):
        months = pd.to_datetime(subset['exit_time'], utc=True).dt.tz_convert(timezone).dt.strftime('%Y-%m')
        monthly = subset.groupby(months)['net_usd'].sum()
        figure.add_trace(go.Bar(x=monthly.index, y=monthly, name='Monthly net USD'), row=1, col=1)
        counts, edges = np.histogram(subset['net_ticks'], bins=min(30, max(1, int(np.sqrt(len(subset))))))
        figure.add_trace(go.Bar(x=(edges[:-1] + edges[1:]) / 2, y=counts, name='Trade counts'), row=1, col=2)
        figure.update_xaxes(title_text='Net ticks per trade', row=1, col=2)
    figure.update_layout(template='plotly_dark', height=400, title=f'Strategy {strategy_id}')
    return figure

BACKTEST_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix='intraday-backtest')
BACKTEST_JOBS = {}
BACKTEST_LOCK = Lock()


class BacktestCancelled(Exception):
    """A newer request superseded this job."""



def contract_display_name(rows):
    """Name the actual contract months while preserving rolling strategy identities."""
    rows = rows.sort_values('date')
    first = rows.iloc[0]
    kind = first['kind']
    if kind == 'selected':
        weights = json.loads(first['weights'])
        normalized = np.array(weights) / weights[0] if weights and weights[0] else []
        kind = next((name for name, values in KINDS.items()
                     if len(values) == len(normalized) and np.allclose(values, normalized)), None)
        if kind is None:
            from analysis.expression import format_contract_label
            return format_contract_label(first['instrument'])
    months = list(dict.fromkeys(json.loads(value)[0] for value in rows['months']))
    def month_name(code):
        abbreviation = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()[MONTHS.index(code[0])]
        return f'{abbreviation} {2000 + int(code[1:])}'
    expiry = month_name(months[0])
    if len(months) > 1:
        expiry += f' → {month_name(months[-1])}'
    return f"{first['product']} {expiry} {kind}"


def contract_catalog():
    calendar = load_expiry_calendar(ROOT / 'data' / 'expiry_dates.csv')
    available = {p: set(calendar.loc[calendar['symbol'].eq(p), 'contract_code']) for p in ('CL', 'CO')}
    available['BOX'] = available['CL'] & available['CO']
    catalog = {}
    for product, anchors in available.items():
        for kind, weights in KINDS.items():
            for anchor in sorted(anchors, key=_ordinal):
                months = [_month(_ordinal(anchor)+i) for i in range(len(weights))]
                if not set(months).issubset(anchors):
                    continue
                key = f'{product}:{kind}:{anchor}'
                month = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()[MONTHS.index(anchor[0])]
                label = f'{product} {month} {2000+int(anchor[1:])} {kind}'
                source = 'CL-CO' if product == 'BOX' else product
                catalog[key] = dict(product=product, kind=kind, anchor=anchor, months=months, weights=weights,
                                    label=label, structure=f"{source} {anchor} {'1MS' if kind=='spread' else '1MF'}")
    return catalog


def initial_fixed_contracts(catalog, day):
    calendar = load_expiry_calendar(ROOT / 'data' / 'expiry_dates.csv')
    active = {p: set(calendar.loc[calendar['symbol'].eq(p) & calendar['expiry_date'].ge(pd.Timestamp(pd.Timestamp(day).date())),
                                 'contract_code']) for p in ('CL','CO')}
    active['BOX'] = active['CL'] & active['CO']
    return [key for p in ('CL','CO','BOX') for kind in KINDS
            for key in sorted((k for k,row in catalog.items() if row['product']==p and row['kind']==kind
                               and row['anchor'] in active[p]), key=lambda k:_ordinal(catalog[k]['anchor']))[:3]]


def fixed_contract_plan(config, contracts, catalog=None):
    catalog = contract_catalog() if catalog is None else catalog
    if not isinstance(contracts,list) or not contracts:
        raise ValueError('Choose at least one expiry month in the contract picker.')
    if set(contracts)-set(catalog):
        raise ValueError('Choose actual expiry months from the contract picker.')
    rows = []
    for key in dict.fromkeys(contracts):
        contract = catalog[key]
        for day in pd.bdate_range(config.start_date, config.end_date):
            rows.append(dict(date=str(day.date()), product=contract['product'], kind=contract['kind'], rank=0,
                             instrument=key, structure=contract['structure'], months=json.dumps(contract['months']),
                             weights=json.dumps(contract['weights']),
                             leg_units=sum(abs(w) for w in contract['weights'])*(2 if contract['product']=='BOX' else 1)))
    return pd.DataFrame(rows), pd.DataFrame()


def contract_picker_layout(end):
    catalog = contract_catalog()
    years = sorted({2000+int(row['anchor'][1:]) for row in catalog.values()})
    defaults = initial_fixed_contracts(catalog, end)
    year = min(2000+int(catalog[key]['anchor'][1:]) for key in defaults) if defaults else end.year
    return html.Div([
        dcc.Store(id='bt-contracts', storage_type='local'),
        html.Div([
            html.Label(['Products', dcc.Checklist(id='bt-picker-products', options=['CL','CO','BOX'],
                                                value=['CL','CO','BOX'], inline=True)]),
            html.Label(['Structures', dcc.Checklist(id='bt-picker-kinds', options=[{'label':'Spreads','value':'spread'},
                {'label':'Flies','value':'fly'}], value=['spread','fly'], inline=True)]),
            html.Label(['Year', dcc.Dropdown(id='bt-picker-year', options=years, value=year, clearable=False)]),
            html.Button('Select visible months', id='bt-picker-select', n_clicks=0),
            html.Button('Clear all', id='bt-picker-clear', n_clicks=0),
        ], className='bt-picker-toolbar'),
        html.Div(id='bt-contract-grid'), html.Div(id='bt-contract-summary'),
    ], id='bt-contract-controls', className='bt-month-picker')


def backtest_layout():
    end = pd.Timestamp.now(tz='Europe/London').normalize() - pd.Timedelta(days=1)
    def field(label, component):
        return html.Label([label, component], className='research-field')
    def number(id, value, minimum=0, step=1):
        return dcc.Input(id=id, type='number', value=value, min=minimum, step=step)
    return html.Section([
        html.H3('Find best entry times'),
        dcc.Store(id='bt-session', data=uuid.uuid4().hex), dcc.Store(id='bt-job'),
        dcc.Store(id='intraday-date-settings', storage_type='local'),
        dcc.Interval(id='bt-poll', interval=1000),
        html.Div([
            field('Contract source', dcc.Dropdown(id='bt-scope', options=[
                {'label': 'Month picker', 'value': 'front'},
                {'label': 'Custom selection above', 'value': 'selected'}], value='front', clearable=False)),
            field('Date range', dcc.DatePickerRange(id='bt-dates', start_date=(end-pd.Timedelta(days=7)).date(),
                                                  end_date=end.date(), display_format='DD MMM YY')),
            field('Scan from · London', dcc.Input(id='bt-scan-start', value='08:00', type='time', step=60)),
            field('Scan until · London', dcc.Input(id='bt-scan-end', value='18:00', type='time', step=60)),
            field('Scan every · minutes', number('bt-scan-step', 15, 1)),
            field('Hold / deadline · minutes', dcc.Input(id='bt-holds', value='30, 60', type='text')),
            field('TP · ticks', dcc.Input(id='bt-tp', value='5, 10', type='text')),
            field('SL · ticks', dcc.Input(id='bt-sl', value='5, 10', type='text')),
            field('Round-trip cost · ticks / contract', number('backtest-cost-ticks', 0, step=.1)),
            field('Show', dcc.Dropdown(id='bt-result-view', options=[
                {'label': 'Best 3 times per contract / side', 'value': 'best'},
                {'label': 'Best trades', 'value': 'qualified'},
                {'label': 'All scanned strategies', 'value': 'all'}], value='best', clearable=False)),
            html.Button('Find best times', id='bt-run', n_clicks=0, className='research-run'),
            html.Span('Choose settings, then run.', id='bt-status', role='status', className='bt-inline-status'),
        ], className='research-controls'),
        contract_picker_layout(end),
        html.Div([
            html.P('Ranked by average net ticks per trade. Best trades: win rate ≥65%, net P&L >0, profit factor >1.5. '
                   'Click a row to replay.', className='research-explanation'),
            dash_table.DataTable(id='bt-table', data=[], columns=[], row_selectable='single',
                selected_row_ids=[], page_size=12, sort_action='native', filter_action='native',
                style_table={'overflowX': 'auto'},
                style_header={'backgroundColor': '#303030', 'color': '#eee', 'fontWeight': 'bold'},
                style_cell={'backgroundColor': '#202020', 'color': '#ddd', 'border': '1px solid #383838',
                            'fontSize': 12, 'padding': 9, 'textAlign': 'right', 'minWidth': 85},
                style_data_conditional=[{'if': {'state': 'selected'}, 'backgroundColor': '#30463b'}]),
            html.Div(id='bt-focus-stats', className='backtest-stats'),
            html.H4('Trade replay'),
            dcc.Dropdown(id='bt-trade', options=[{'label': 'All trades', 'value': 'all'}],
                         value='all', clearable=False, placeholder='Inspect a trade'),
            html.P('Green ▲ = long entry; red ▼ = short entry; diamonds = exits. '
                   'TP / SL levels run from entry to exit. Hover for prices, times and outcome. '
                   'Choose one trade to zoom in.', className='research-explanation'),
            dcc.Loading(dcc.Graph(id='bt-trade-chart', figure=empty_chart('Run a backtest and select a row'),
                                 config={'displaylogo': False, 'scrollZoom': True})),
            dcc.Graph(id='bt-equity', config={'displaylogo': False}),
            dcc.Graph(id='bt-heatmap', config={'displaylogo': False}),
            html.Details([html.Summary('Data coverage and skipped entries'), html.Div(id='bt-diagnostics')],
                         className='research-notes'),
        ], id='bt-results', style={'display': 'none'}),
    ], className='backtest-panel research-panel', id='scheduled-backtest')


def _csv_values(value, convert=float):
    values = [convert(x.strip()) for x in (value or '').split(',') if x.strip()]
    if not values or len(set(values)) != len(values):
        raise ValueError('Enter distinct comma-separated values in each grid field.')
    return tuple(values)


def scanned_entry_times(start, end, step):
    if step is None or isinstance(step, bool) or not float(step).is_integer() or not 1 <= float(step) <= 1440:
        raise ValueError('Scan interval must be a whole number from 1 to 1440 minutes.')
    try:
        first, last = [datetime.strptime(clock, '%H:%M') for clock in (start, end)]
    except (TypeError, ValueError):
        raise ValueError('Set both scan times in HH:MM format.') from None
    first_minute, last_minute = first.hour*60+first.minute, last.hour*60+last.minute
    if first_minute > last_minute:
        raise ValueError('Scan start must be at or before scan end on the same day.')
    return tuple(f'{minute//60:02d}:{minute%60:02d}'
                 for minute in range(first_minute, last_minute+1, int(step)))


def dashboard_backtest_config(values):
    (start, end, scan_start, scan_end, scan_step, holds, tp, sl, costs) = values
    def integer(value):
        if value is None or not float(value).is_integer():
            raise ValueError('Minute, roll and trade-count settings must be whole numbers.')
        return int(value)
    if costs is None or not np.isfinite(costs) or costs < 0:
        raise ValueError('Round-trip cost must be zero or greater.')
    config = ExperimentConfig(
        start_date=start, end_date=end, test_start=None,
        entry_times=scanned_entry_times(scan_start, scan_end, scan_step),
        holding_minutes=_csv_values(holds, integer),
        tp_ticks=_csv_values(tp),
        sl_ticks=_csv_values(sl),
        session_flat_time=None, minimum_ranking_trades=1, round_trip_cost_ticks=float(costs))
    config.validate()
    if (pd.Timestamp(end)-pd.Timestamp(start)).days > 366:
        raise ValueError('Choose a date range of at most 366 days.')
    return config


def dashboard_backtest_plan(config, scope, fronts, selection):
    if scope == 'front':
        return fixed_contract_plan(config, fronts)
    if not selection or not selection.get('expression'):
        raise ValueError('Select a contract in the selector above first.')
    from analysis.expression import parse_expression
    from market_data.workflow_client import full_structure
    product = {'CL-CO': 'BOX'}.get(selection['product'], selection['product'])
    if product not in ('CL', 'CO', 'BOX'):
        raise ValueError('This backtest supports CL, CO and BOX (CL-CO).')
    terms = parse_expression(selection['expression'])
    if not terms:
        raise ValueError('The selected expression has no contract legs.')
    if product == 'BOX' and (len({month for _, month in terms}) < 2 or not np.isclose(sum(weight for weight, _ in terms), 0)):
        raise ValueError('Select a BOX spread or fly across months; single-month BOX contracts are not traded.')
    config.kinds_by_product = {product: ('spread',)}
    structure = full_structure('CL-CO' if product == 'BOX' else product, selection['expression'])
    rows = [dict(date=str(day.date()), product=product, kind='selected', rank=0,
                 instrument=f"{product} {selection['expression']}", structure=structure,
                 months=json.dumps([m for _, m in terms]), weights=json.dumps([w for w, _ in terms]),
                 leg_units=sum(abs(w) for w, _ in terms)*(2 if product == 'BOX' else 1))
            for day in pd.bdate_range(config.start_date, config.end_date)]
    return pd.DataFrame(rows), pd.DataFrame()


def execute_dashboard_backtest(job_id, config, plan, plan_audit):
    from market_data.config import DATABASE_PATH
    with BACKTEST_LOCK:
        job = BACKTEST_JOBS.get(job_id)
    if job is None:
        return
    def cancel_check():
        if job['cancel_event'].is_set():
            raise BacktestCancelled()
    def on_reader(reader):
        with BACKTEST_LOCK:
            if reader is None:
                job.pop('reader', None)
            else:
                cancel_check()
                job['reader'] = reader
    def progress(message):
        with BACKTEST_LOCK:
            cancel_check()
            job['message'] = message
    try:
        cancel_check()
        histories, coverage = load_histories(plan, config, DATABASE_PATH, progress=progress,
                                             cancel_check=cancel_check, on_reader=on_reader)
        progress('Simulating trades…')
        results = run_grid(plan, histories, config, progress=progress, cancel_check=cancel_check)
        scores = score_results(results, config, cancel_check=cancel_check)
        with BACKTEST_LOCK:
            cancel_check()
            if BACKTEST_JOBS.get(job_id) is not job:
                return
            job.update(status='done', message=f"Done · {len(results['strategies']):,} strategies · "
                f"{len(results['trades']):,} entries", results=results, scores=scores,
                coverage=coverage, plan_audit=plan_audit, config=config, histories=histories, plan=plan)
    except BacktestCancelled:
        with BACKTEST_LOCK:
            job.update(status='cancelled', message='Replaced by a newer run.')
    except Exception as error:
        with BACKTEST_LOCK:
            if job['cancel_event'].is_set():
                job.update(status='cancelled', message='Replaced by a newer run.')
            else:
                app.server.logger.exception('Scheduled backtest failed')
                job.update(status='error', message=f'Backtest failed: {error}')


def start_dashboard_backtest(owner, config, plan, plan_audit, request_number=None):
    job_id = uuid.uuid4().hex
    with BACKTEST_LOCK:
        # An earlier click may finish validating after a later click's request.
        if request_number is not None:
            latest = next(((id, job) for id, job in reversed(list(BACKTEST_JOBS.items()))
                           if job['owner'] == owner and job.get('request_number') is not None), None)
            if latest and latest[1]['request_number'] >= request_number:
                return latest[0]
        for old in BACKTEST_JOBS.values():
            if old['status'] != 'running':
                continue
            old['cancel_event'].set()
            old.update(status='cancelled', message='Replaced by a newer run.')
            future = old.get('future')
            if future:
                future.cancel()
            reader = old.get('reader')
            if reader is not None:
                # Reader unregistration uses this same lock, so it cannot close
                # while its in-flight DuckDB query is being interrupted.
                try:
                    reader._connection.interrupt()
                except (duckdb.Error, RuntimeError):
                    pass
        while len(BACKTEST_JOBS) >= 8:
            del BACKTEST_JOBS[next(iter(BACKTEST_JOBS))]
        job = dict(owner=owner, status='running', message='Loading observed prices…', cancel_event=Event(),
                   request_number=request_number)
        BACKTEST_JOBS[job_id] = job
        job['future'] = BACKTEST_POOL.submit(execute_dashboard_backtest, job_id, config, plan, plan_audit)
    return job_id


def completed_backtest(job_id, owner):
    with BACKTEST_LOCK:
        job = BACKTEST_JOBS.get(job_id)
        return job if job and job['owner'] == owner and job['status'] == 'done' else None


@app.callback(Output('bt-contract-controls', 'style'), Input('bt-scope', 'value'))
def backtest_control_visibility(scope):
    return {'display': 'none'} if scope == 'selected' else {}


def visible_contracts(catalog, products, kinds, year):
    return [key for key,row in catalog.items() if row['product'] in (products or [])
            and row['kind'] in (kinds or []) and 2000+int(row['anchor'][1:]) == year]


def render_contract_picker(catalog, selected, products, kinds, year):
    chosen = set(selected)
    rows = []
    for product in ('CL','CO','BOX'):
        if product not in (products or []):
            continue
        for kind in KINDS:
            if kind not in (kinds or []):
                continue
            buttons = []
            for index, month in enumerate('Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()):
                anchor = MONTHS[index]+f'{int(year)%100:02d}'
                key = f'{product}:{kind}:{anchor}'
                contract = catalog.get(key)
                description = f"{contract['label']}: {', '.join(contract['months'])}" if contract else f'{month} unavailable'
                buttons.append(html.Button(month, id={'type':'bt-contract-tile','contract':key},
                    n_clicks=0, disabled=contract is None, title=description,
                    className='bt-contract-tile'+(' selected' if key in chosen else ''),
                    **{'aria-pressed':key in chosen, 'aria-label':f'Select {contract["label"]}' if contract else description}))
            rows.append(html.Div([html.Strong(f'{product} {kind}'),*buttons],className='bt-picker-row'))
    grid = html.Div(rows,className='bt-picker-rows') if rows else html.Small('Choose products and structures above.')
    summary = html.Details([html.Summary(f'{len(selected)} contracts selected'),
        html.Div([html.Button(catalog[key]['label']+' ×', id={'type':'bt-contract-remove','contract':key}, n_clicks=0,
                             title='Remove '+catalog[key]['label']) for key in selected],className='bt-picked-contracts')])
    return grid, summary


@app.callback(Output('bt-contracts','data'), Output('bt-contract-grid','children'), Output('bt-contract-summary','children'),
              Input('bt-picker-products','value'), Input('bt-picker-kinds','value'), Input('bt-picker-year','value'),
              Input({'type':'bt-contract-tile','contract':ALL},'n_clicks'),
              Input({'type':'bt-contract-remove','contract':ALL},'n_clicks'),
              Input('bt-picker-select','n_clicks'), Input('bt-picker-clear','n_clicks'),
              Input('bt-contracts','modified_timestamp'), State('bt-contracts','data'), State('bt-dates','end_date'))
def update_contract_picker(products, kinds, year, clicks, removes, select_clicks, clear_clicks, timestamp, saved, end):
    trigger = ctx.triggered_id
    if isinstance(trigger,dict) and not ctx.triggered[0].get('value'):
        return no_update, no_update, no_update
    catalog = contract_catalog()
    selected = set(initial_fixed_contracts(catalog,end) if saved is None else
                   [key for key in saved if key in catalog])
    if isinstance(trigger,dict):
        key = trigger.get('contract')
        if key in catalog:
            if trigger['type'] == 'bt-contract-remove' or key in selected:
                selected.discard(key)
            else:
                selected.add(key)
    elif trigger == 'bt-picker-select':
        selected.update(visible_contracts(catalog,products,kinds,year))
    elif trigger == 'bt-picker-clear':
        selected.clear()
    ordered = sorted(selected,key=lambda key:(('CL','CO','BOX').index(catalog[key]['product']),
                                              list(KINDS).index(catalog[key]['kind']),_ordinal(catalog[key]['anchor'])))
    grid, summary = render_contract_picker(catalog,ordered,products,kinds,year)
    return ordered if ordered != saved else no_update, grid, summary




BT_STATES = [('bt-dates', 'start_date'), ('bt-dates', 'end_date'),
             ('bt-scan-start', 'value'), ('bt-scan-end', 'value'), ('bt-scan-step', 'value'),
             ('bt-holds', 'value'), ('bt-tp', 'value'), ('bt-sl', 'value'),
             ('backtest-cost-ticks', 'value')]


@app.callback(Output('bt-job', 'data'), Output('bt-status', 'children'), Output('bt-run', 'disabled'),
              Input('bt-run', 'n_clicks'), Input('bt-poll', 'n_intervals'),
              State('bt-job', 'data'), State('bt-session', 'data'), State('bt-scope', 'value'),
              State('bt-contracts', 'data'), State(selector.ids['result'], 'data'),
              *[State(id, prop) for id, prop in BT_STATES], prevent_initial_call=True)
def manage_dashboard_backtest(clicks, polls, current, owner, scope, fronts, selection, *values):
    if ctx.triggered_id != 'bt-run':
        with BACKTEST_LOCK:
            latest = next(((id, job) for id, job in reversed(list(BACKTEST_JOBS.items()))
                           if job['owner'] == owner and job['status'] != 'cancelled'), None)
            if latest is None:
                if current:
                    return None, 'Results expired after restart. Run again.', False
                return no_update, no_update, False
            job_id, job = latest
            status, message = job['status'], job['message']
        next_state = {'id': job_id, 'status': status}
        return (next_state if current != next_state else no_update), message, False
    try:
        config = dashboard_backtest_config(values)
        plan, plan_audit = dashboard_backtest_plan(config, scope, fronts, selection)
        if plan.empty:
            raise ValueError('No eligible contracts in these dates. Check the expiry calendar.')
        size = grid_size(plan, config)
        if size['planned_entries'] > config.max_planned_entries:
            raise ValueError(f"{size['planned_entries']:,} entries: increase the scan interval or reduce dates, contracts or parameter combinations (limit 250,000).")
        job_id = start_dashboard_backtest(owner, config, plan, plan_audit, request_number=clicks)
        return {'id': job_id, 'status': 'running'}, f"Scanning {len(config.entry_times)} times · {size['planned_entries']:,} planned entries", False
    except (ValueError, TypeError, OverflowError) as error:
        return no_update, str(error), False


def _display_number(value):
    if value is None or pd.isna(value):
        return '—'
    return f'{value:,.2f}' if np.isfinite(value) else '∞'


def stat_card(label, value, detail=None):
    return html.Div([html.Small(label), html.Strong(value), html.Small(detail or '')], className='backtest-stat')


def best_entry_slots(scores, top=3):
    """Pick distinct times per contract/side; compare each time's best exit parameters."""
    if scores.empty:
        return scores.copy()
    eligible = scores[scores['eligible'] & scores['score'].notna()].sort_values(
        ['score', 'trades', 'max_closed_drawdown_usd', 'entry_clock', 'strategy_id'],
        ascending=[False, False, True, True, True])
    unique = eligible.drop_duplicates(['instrument', 'side_mode', 'entry_clock'])
    winners = unique.groupby(['instrument', 'side_mode'], sort=False).head(top).copy()
    winners['slot_rank'] = winners.groupby(['instrument', 'side_mode'], sort=False).cumcount()+1
    return winners


def qualifying_trade_strategies(scores):
    if scores.empty:
        return scores.copy()
    return scores[scores['win_rate'].ge(65) & scores['net_usd'].gt(0) & scores['profit_factor'].gt(1.5)].copy()


@app.callback(Output('bt-results', 'style'), Output('bt-table', 'data'), Output('bt-table', 'columns'),
              Output('bt-table', 'selected_row_ids'),
              Output('bt-diagnostics', 'children'), Input('bt-job', 'data'),
              Input('bt-result-view', 'value'),
              State('bt-session', 'data'))
def show_dashboard_backtest(current, view, owner):
    period = 'all'
    job = completed_backtest((current or {}).get('id'), owner)
    if not job:
        return {'display': 'none'}, [], [], [], ''
    scores = job['scores']
    scores = scores[scores['period'].eq(period)].sort_values(['score', 'trades'], ascending=False, na_position='last')
    keys = [('instrument', 'Contract'), ('side_mode', 'Side'), ('entry_clock', 'Entry'),
            ('hold_minutes', 'Hold min'), ('tp_ticks', 'TP'), ('sl_ticks', 'SL'), ('trades', 'Trades'),
            ('score', 'Score · ticks'), ('net_usd', 'Net $'), ('win_rate', 'Win %'),
            ('max_closed_drawdown_usd', 'Max DD $'), ('profit_factor', 'Profit factor'), ('closed_coverage_pct', 'Coverage %')]
    data = []
    filtered = qualifying_trade_strategies(scores) if view == 'qualified' else scores
    ranked = best_entry_slots(filtered)
    shown = ranked if view == 'best' else filtered
    if view == 'best':
        keys.insert(0, ('slot_rank', 'Time rank'))
    for row in shown.to_dict('records'):
        row['instrument'] = row.get('contract_name', row['instrument'])
        if np.isposinf(row['profit_factor']):
            row['profit_factor'] = '∞'
        data.append(dict(id=row['strategy_id'], **{key: (round(float(row[key]), 2) if np.isfinite(row[key]) else None)
            if isinstance(row[key], (float, np.floating)) else row[key] for key, _ in keys}))
    columns = [{'id': key, 'name': label, 'type': 'numeric' if key not in ('instrument', 'side_mode', 'entry_clock', 'exit_mode') else 'text'}
               for key, label in keys]
    for column in columns:
        if column['id'] == 'profit_factor':
            column['type'] = 'any'
    coverage = job['coverage']
    audit = job['results']['audit']
    if len(audit) and period != 'all':
        audit = audit[audit['period'].eq(period)]
    reasons = audit['reason'].value_counts().to_dict() if len(audit) else {}
    diagnostics = [html.P(f"History: {int(coverage['status'].eq('ok').sum()) if len(coverage) else 0}/{len(coverage)} available. "
                         f"Calendar exclusions: {len(job['plan_audit'])}."),
                   html.P(' · '.join(f'{k}: {v:,}' for k, v in reasons.items()))]
    trades = job['results']['trades']
    if len(trades):
        if period != 'all':
            trades = trades[trades['period'].eq(period)]
        fallback_count = int(trades['exit_fill_method'].eq('last_observed_at_deadline').sum())
        diagnostics.append(html.P(f'Deadline exits using an earlier observed price: {fallback_count:,}.'))
    diagnostics += [html.P(f"{row.structure}: {row.message}") for row in coverage.itertuples() if row.status != 'ok']
    return {}, data, columns, [data[0]['id']] if data else [], diagnostics


@app.callback(Output('bt-focus-stats', 'children'), Output('bt-equity', 'figure'), Output('bt-heatmap', 'figure'),
              Input('bt-table', 'selected_row_ids'), Input('bt-job', 'data'),
              State('bt-session', 'data'))
def inspect_dashboard_strategy(selected, current, owner):
    period = 'all'
    job = completed_backtest((current or {}).get('id'), owner)
    if not job or not selected:
        return [], empty_chart('Select a strategy row'), empty_chart('Select a strategy row')
    candidates = job['scores']
    row = candidates[candidates['strategy_id'].eq(selected[0]) & candidates['period'].eq(period)]
    if row.empty:
        return [], empty_chart('Select a strategy row'), empty_chart('Select a strategy row')
    row = row.iloc[0]
    trades = job['results']['trades']
    if len(trades) and period != 'all':
        trades = trades[trades['period'].eq(period)]
    cards = [stat_card(label, _display_number(row[key])) for label, key in [
        ('Selected · net P&L $', 'net_usd'), ('Net ticks / trade', 'expectancy_ticks'),
        ('Win rate %', 'win_rate'), ('Max closed drawdown $', 'max_closed_drawdown_usd'),
        ('Closed trades', 'trades'), ('Round-trip costs $', 'costs_usd')]]
    equity = equity_figure(trades, selected[0])
    contract_name = row.get('contract_name', row['instrument'])
    equity.update_layout(title=f"{contract_name} · {row['side_mode']} · {row['entry_clock']} · {period}")
    heatmap = heatmap_figure(candidates, row['instrument'], period, row['exit_mode'], row['tp_ticks'], row['sl_ticks'])
    heatmap.update_layout(title=f"{contract_name} · {period} · TP {row['tp_ticks']:g} / SL {row['sl_ticks']:g} ticks · net ticks/trade")
    for figure in (equity, heatmap):
        figure.update_layout(paper_bgcolor='#191919', plot_bgcolor='#191919')
        figure.update_yaxes(tickformat='.2f')
    return cards, equity, heatmap


@app.callback(Output('bt-table', 'selected_row_ids', allow_duplicate=True),
              Input('bt-table', 'active_cell'), prevent_initial_call=True)
def select_backtest_row(cell):
    return [cell['row_id']] if cell and cell.get('row_id') else no_update


def strategy_trades(job, selected, period):
    trades = job['results']['trades']
    if not selected or trades.empty:
        return trades.iloc[:0]
    trades = trades[trades['strategy_id'].eq(selected[0])]
    if period != 'all':
        trades = trades[trades['period'].eq(period)]
    return trades.sort_values('entry_time')


@app.callback(Output('bt-trade', 'options'), Output('bt-trade', 'value'),
              Input('bt-table', 'selected_row_ids'), Input('bt-job', 'data'),
              State('bt-session', 'data'))
def trade_replay_options(selected, current, owner):
    period = 'all'
    options = [{'label': 'All trades', 'value': 'all'}]
    job = completed_backtest((current or {}).get('id'), owner)
    if job:
        for index, trade in strategy_trades(job, selected, period).iterrows():
            when = trade['entry_time'].tz_convert(job['config'].timezone).strftime('%d %b %Y %H:%M')
            outcome = f"{trade['exit_reason']} · net ${trade['net_usd']:.2f}" if trade['status'] == 'closed' else f"Unresolved: {trade['exit_reason']}"
            options.append({'label': f"{when} · {trade['direction'].upper()} · {outcome}", 'value': str(index)})
    return options, 'all'


def replay_price_windows(job, trades, period, single_trade=False):
    """Full observed history between real contract rolls, including days without trades."""
    zone = job['config'].timezone
    if single_trade:
        first = trades.iloc[0]
        terminal = first['exit_time'] if first['status'] == 'closed' else first['deadline']
        return [(first['structure'], first['entry_time']-pd.Timedelta(minutes=30),
                 terminal+pd.Timedelta(minutes=31))]
    config = job['config']
    start = _local(config.start_date, '00:00', zone)
    stop = _local(str((pd.Timestamp(config.end_date)+pd.Timedelta(days=1)).date()), '00:00', zone)
    if config.test_start is not None:
        split = _local(config.test_start, '00:00', zone)
        if period == 'train':
            stop = min(stop, split)
        elif period == 'test':
            start = max(start, split)
    plan = job.get('plan')
    if plan is None:
        plan = trades[['date', 'structure']].drop_duplicates()
    else:
        plan = plan[plan['instrument'].eq(trades.iloc[0]['instrument'])]
    dates = pd.to_datetime(plan['date'])
    plan = plan[(dates >= pd.Timestamp(start.tz_convert(zone).date())) &
                (dates < pd.Timestamp(stop.tz_convert(zone).date()))].sort_values('date')
    if plan.empty:
        return []
    # Merge adjacent days of the same contract, retaining every observed quote.
    regimes = [rows for _, rows in plan.groupby(plan['structure'].ne(plan['structure'].shift()).cumsum(), sort=False)]
    windows = []
    for index, rows in enumerate(regimes):
        lower = start if index == 0 else _local(rows.iloc[0]['date'], '00:00', zone)
        upper = stop if index+1 == len(regimes) else _local(regimes[index+1].iloc[0]['date'], '00:00', zone)
        structure = rows.iloc[0]['structure']
        # Include exits of positions held across a roll boundary.
        active = trades[trades['structure'].eq(structure) & trades['entry_time'].ge(lower) & trades['entry_time'].lt(upper)]
        if len(active):
            terminal = active['exit_time'].fillna(active['deadline']).max()
            upper = max(upper, terminal+pd.Timedelta(minutes=1))
        windows.append((structure, lower, upper))
    return windows


def trade_replay_figure(job, selected, period='all', trade_id='all'):
    trades = strategy_trades(job, selected, period)
    if trade_id and trade_id != 'all':
        trades = trades.loc[trades.index.astype(str) == str(trade_id)]
    if trades.empty:
        return empty_chart('No trades entered for this strategy / period')
    histories = job.get('histories', {})
    if not histories:
        return empty_chart('Run the backtest again to load its price replay')
    zone = job['config'].timezone
    figure = empty_chart(None)
    price_x, price_y, price_details = [], [], []
    segments = {}
    offset = 0
    windows = replay_price_windows(job, trades, period, bool(trade_id and trade_id != 'all'))
    for structure, start, stop in windows:
        series = histories.get(structure)
        if series is None or series.empty:
            continue
        section = series.iloc[series.index.searchsorted(start):series.index.searchsorted(stop)]
        if section.empty:
            continue
        if price_x:
            # Different expiry contracts can have different price levels: mark the
            # actual roll rather than presenting it as a price move in one contract.
            price_x.append(None)
            price_y.append(None)
            price_details.append(['', '', ''])
            offset += 1
            figure.add_vline(x=offset-.5, line_dash='dot', line_color='#737373',
                             annotation_text=f'Contract roll: {structure}', annotation_position='top right')
        positions = list(range(offset, offset + len(section)))
        labels = section.index.tz_convert(zone).strftime('%d %b %Y %H:%M %Z').tolist()
        price_x.extend(positions)
        price_y.extend(section.to_list())
        price_details.extend([[label, structure, ''] for label in labels])
        matching = trades[trades['structure'].eq(structure) & trades['entry_time'].ge(start) & trades['entry_time'].lt(stop)]
        for day in matching['date'].unique():
            segments[(day, structure)] = (section, offset)
        offset += len(section)
    if not segments:
        return empty_chart('No observed prices available for these trades')
    figure.add_trace(go.Scattergl(x=price_x, y=price_y, customdata=price_details, mode='lines',
        name='Observed price', line={'color': '#a9cfbf', 'width': 1.4}, connectgaps=False,
        hovertemplate='%{customdata[0]}<br>%{customdata[1]}<br>Price %{y:.2f}%{customdata[2]}<extra></extra>'))
    entries = {'long': [], 'short': []}
    exits, unresolved = [], []
    levels = {name: {'x': [], 'y': [], 'text': []} for name in ('TP', 'SL', 'Entry price')}
    for number, (_, trade) in enumerate(trades.iterrows(), 1):
        segment = segments.get((trade['date'], trade['structure']))
        if segment is None:
            continue
        section, base = segment
        entry_i = int(section.index.searchsorted(trade['entry_time']))
        end_time = trade['exit_time'] if trade['status'] == 'closed' else trade['deadline']
        end_i = max(entry_i, min(len(section)-1, int(section.index.searchsorted(end_time, side='right'))-1))
        entry_x, end_x = base + entry_i, base + end_i
        entry_when = trade['entry_time'].tz_convert(zone).strftime('%d %b %Y %H:%M %Z')
        def price(value):
            return f'{value:.2f}' if pd.notna(value) else 'Not used'
        closed = trade['status'] == 'closed'
        exit_when = trade['exit_time'].tz_convert(zone).strftime('%d %b %Y %H:%M %Z') if closed else 'Unresolved'
        text = (f"Trade {number} · {trade['direction'].upper()}<br>{trade['structure']}"
                f"<br>Entry: {entry_when} @ {trade['entry_price']:.2f}"
                f"<br>TP: {price(trade['tp_price'])} · SL: {price(trade['sl_price'])}"
                f"<br>Exit: {exit_when} @ {price(trade['exit_price'])}"
                f"<br>Reason: {trade['exit_reason']}")
        if closed:
            text += (f"<br>Net: {trade['net_ticks']:.2f} ticks / ${trade['net_usd']:.2f}"
                     f"<br>Round-trip cost: {trade['cost_ticks']:.2f} ticks"
                     f"<br>Held: {trade['holding_actual_minutes']:.0f} min")
            if trade.get('exit_fill_method') == 'last_observed_at_deadline':
                observed_at = trade['exit_price_time'].tz_convert(zone).strftime('%d %b %Y %H:%M %Z')
                text += (f"<br>Deadline fill using last known price from {observed_at}"
                         f"<br>Price age at deadline: {trade['exit_price_age_minutes']:.0f} min")
        entries[trade['direction']].append((entry_x, float(trade['entry_price']), text, f'{number}'))
        # The price point and event marker overlap. Include event details in both
        # hover targets so the price trace cannot conceal a trade's tooltip.
        price_details[entry_x][2] = '<br><br>' + text
        price_details[end_x][2] = '<br><br>' + text
        if closed:
            exits.append((end_x, float(trade['exit_price']), text, f"{number} {trade['exit_reason']}",
                          '#4ade80' if trade['net_usd'] >= 0 else '#fb7185'))
        else:
            unresolved.append((end_x, float(section.iloc[end_i]), text, f'{number} unresolved'))
        for label, value in [('TP', trade['tp_price']), ('SL', trade['sl_price']), ('Entry price', trade['entry_price'])]:
            if pd.isna(value):
                continue
            level = levels[label]
            level['x'].extend([entry_x, end_x, None])
            level['y'].extend([float(value), float(value), None])
            level['text'].extend([text, text, ''])
    for label, color, dash in [('Entry price', '#9ca3af', 'dot'), ('TP', '#4ade80', 'dash'), ('SL', '#fb7185', 'dash')]:
        level = levels[label]
        if level['x']:
            figure.add_trace(go.Scattergl(x=level['x'], y=level['y'], text=level['text'], mode='lines', name=label,
                line={'color': color, 'width': 1.5, 'dash': dash}, connectgaps=False,
                hovertemplate=f'{label} %{{y:.2f}}<br>%{{text}}<extra></extra>'))
    for direction, symbol, color in [('long', 'triangle-up', '#4ade80'), ('short', 'triangle-down', '#fb7185')]:
        events = entries[direction]
        if events:
            figure.add_trace(go.Scattergl(x=[e[0] for e in events], y=[e[1] for e in events],
                customdata=[e[2] for e in events], text=[e[3] for e in events], mode='markers+text',
                textposition='top center' if direction == 'long' else 'bottom center', name=f'{direction.title()} entry',
                marker={'symbol': symbol, 'size': 14, 'color': color, 'line': {'color': '#111', 'width': 1}},
                hovertemplate='%{customdata}<extra></extra>'))
    for events, label, symbol in [(exits, 'Exit', 'diamond'), (unresolved, 'Last observed · unresolved', 'x')]:
        if events:
            figure.add_trace(go.Scattergl(x=[e[0] for e in events], y=[e[1] for e in events],
                customdata=[e[2] for e in events], text=[e[3] for e in events], mode='markers+text',
                textposition='top center', name=label,
                marker={'symbol': symbol, 'size': 11, 'color': [e[4] for e in events] if label == 'Exit' else '#fbbf24'},
                hovertemplate='%{customdata}<extra></extra>'))
    figure.data[0].customdata = price_details
    valid = [(x, info[0]) for x, info in zip(price_x, price_details) if x is not None]
    ticks = sorted({round(i*(len(valid)-1)/7) for i in range(8)})
    first = trades.iloc[0]
    contract = first.get('contract_name', first['instrument'])
    fixed_note = ' · fixed-time exit (no TP/SL)' if first['exit_mode'] == 'fixed' else ''
    figure.update_layout(title=f"{contract} · {len(trades)} trade(s)", height=650,
        legend={'orientation': 'h', 'y': 1.05}, margin={'t': 100}, hovermode='closest',
        xaxis={'title': 'Available observations · London time', 'type': 'linear', 'tickmode': 'array',
               'tickvals': [valid[i][0] for i in ticks], 'ticktext': [valid[i][1] for i in ticks]},
        meta={'strategy_id': selected[0], 'trade_count': len(trades), 'trade_id': trade_id,
              'closed_count': int(trades['status'].eq('closed').sum()),
              'source_count': len(valid), 'contract_sections': len(windows)})
    return figure


@app.callback(Output('bt-trade-chart', 'figure'), Input('bt-table', 'selected_row_ids'),
              Input('bt-job', 'data'), Input('bt-trade', 'value'),
              State('bt-session', 'data'))
def render_trade_replay(selected, current, trade_id, owner):
    period = 'all'
    job = completed_backtest((current or {}).get('id'), owner)
    if not job:
        return empty_chart('Run a backtest and select a row')
    return trade_replay_figure(job, selected, period, trade_id)


app.clientside_callback(
    """function(start, end, saved) {
        const noUpdate = window.dash_clientside.no_update;
        const triggered = window.dash_clientside.callback_context.triggered || [];
        const initial = !triggered.some(item => item.prop_id && item.prop_id !== '.');
        if (initial && saved && Object.hasOwn(saved, 'start_date') && Object.hasOwn(saved, 'end_date')) {
            return [saved.start_date, saved.end_date, noUpdate];
        }
        return [noUpdate, noUpdate, {start_date: start, end_date: end}];
    }""",
    Output('bt-dates', 'start_date'), Output('bt-dates', 'end_date'), Output('intraday-date-settings', 'data'),
    Input('bt-dates', 'start_date'), Input('bt-dates', 'end_date'), State('intraday-date-settings', 'data'),
)

app.layout = layout

selector.register(app)


@app.callback(Output("alerts-expression", "children"), Input(selector.ids['result'], "data"))
def select_contract(result):
    return (f"{result['product']} {result['expression']}"
            if result and result['expression'] else "No contract selected")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8062)
    args = parser.parse_args()
    app.run(host="127.0.0.1", port=args.port, debug=False)
