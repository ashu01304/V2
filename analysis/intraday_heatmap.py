"""Date × clock-window price/flow matrix; unavailable fields stay unavailable."""

from datetime import date
from math import isfinite

import numpy as np
import pandas as pd

from .intraday_patterns import whole

TIMEFRAMES = (5, 15, 30, 60)
TIMEZONES = ('Europe/London', 'America/Chicago', 'UTC')


def clock_minutes(value):
    try:
        hour, minute = map(int, str(value).split(':'))
        if not 0 <= hour <= 24 or not 0 <= minute < 60 or hour == 24 and minute:
            raise ValueError()
    except (ValueError, TypeError):
        raise ValueError('Enter a clock time as HH:MM, between 00:00 and 24:00.') from None
    if minute % 5:
        raise ValueError('Clock times must lie on a five-minute boundary.')
    return hour * 60 + minute


def clock_label(minutes):
    return f'{minutes // 60:02d}:{minutes % 60:02d}'


def bounds(start_date, end_date, start_time, end_time, timezone):
    if timezone not in TIMEZONES:
        raise ValueError('Choose Europe/London, America/Chicago or UTC.')
    try:
        first, last = date.fromisoformat(str(start_date)), date.fromisoformat(str(end_date))
    except (ValueError, TypeError):
        raise ValueError('Choose valid start and end dates.') from None
    if not 0 <= (last - first).days <= 366:
        raise ValueError('Choose an ascending date range of at most 366 days.')
    opening, closing = clock_minutes(start_time), clock_minutes(end_time)
    if not opening < closing:
        raise ValueError('End time must be later than start time on the same date.')
    start = (pd.Timestamp(first) + pd.Timedelta(minutes=opening)).tz_localize(timezone).tz_convert('UTC')
    end = (pd.Timestamp(last) + pd.Timedelta(minutes=closing)).tz_localize(timezone).tz_convert('UTC')
    return first, last, opening, closing, start, end


def _array_sum(values):
    return float(values.sum()) if len(values) and np.all(np.isfinite(values) & (values >= 0)) else None


def _cell(values, timestamps, start, end, base, tick, now):
    """Compute one small array slice without constructing pandas objects."""
    expected = (end-start)//base
    closed = end <= now
    complete_times = (closed and len(timestamps) == expected and
                      np.array_equal(timestamps, start+np.arange(expected)*base))
    price_count = int(np.isfinite(values[:, :4]).all(axis=1).sum())
    complete = complete_times and price_count == expected
    buy = _array_sum(values[:, 5]) if complete_times else None
    sell = _array_sum(values[:, 6]) if complete_times else None
    net = buy-sell if buy is not None and sell is not None else None
    nf = net/(buy+sell) if net is not None and buy+sell > 0 else None
    volume = _array_sum(values[:, 4]) if complete_times else None
    if volume is None and buy is not None and sell is not None:
        volume = buy+sell
    valid = np.flatnonzero(np.isfinite(values[:, [0, 3]]).all(axis=1))
    opening = float(values[valid[0], 0]) if len(valid) else None
    closing = float(values[valid[-1], 3]) if len(valid) else None
    move = round((closing-opening)/tick, 8) if len(valid) else None
    state = 'complete' if complete else 'future' if start >= now else 'forming' if not closed else 'missing' if not len(values) else 'partial'
    return {'open': opening, 'close': closing, 'move': move, 'net': net, 'nf': nf, 'volume': volume,
            'divergence': bool(complete and net is not None and move*net < -1e-8),
            'state': state, 'observed': price_count, 'expected': int(expected)}


def build_heatmap(frame, *, start_date, end_date, start_time='00:00', end_time='24:00',
                  timezone='Europe/London', interval=30, tick=.01, max_dates=15, base_minutes=1, now=None):
    first, last, opening, closing, start, end = bounds(start_date, end_date, start_time, end_time, timezone)
    if interval not in TIMEFRAMES:
        raise ValueError('Choose 5, 15, 30 or 60 minute windows.')
    if base_minutes not in (1, 5) or interval % base_minutes:
        raise ValueError('Source bars must be one or five minutes and divide the window.')
    max_dates = whole(max_dates, 'Displayed dates', 1, 31)
    if tick is None or not isfinite(float(tick)) or float(tick) <= 0:
        raise ValueError('Tick size must be positive and finite.')
    if not isinstance(frame.index, pd.DatetimeIndex) or frame.index.tz is None:
        raise ValueError('Source timestamps must include a timezone.')
    required = ['open', 'high', 'low', 'close']
    if not set(required).issubset(frame.columns):
        raise ValueError('Source data must contain open, high, low and close.')
    now = pd.Timestamp.now(tz='UTC') if now is None else pd.Timestamp(now)
    if now.tzinfo is None:
        raise ValueError('Reference time must include a timezone.')
    source = frame.copy().sort_index()
    source.index = source.index.tz_convert('UTC')
    source = source[~source.index.duplicated(keep='last')]
    for name in [*required, 'volume', 'buy_volume', 'sell_volume']:
        if name in source:
            source[name] = pd.to_numeric(source[name], errors='coerce').replace([np.inf, -np.inf], np.nan)
    source = source[(source.index >= start) & (source.index < end) & (source.index + pd.Timedelta(minutes=base_minutes) <= now)]
    local = source.index.tz_convert(timezone)
    clocks = local.hour * 60 + local.minute
    source = source[(local.dayofweek < 5) & (clocks >= opening) & (clocks < closing)]
    local = source.index.tz_convert(timezone)
    source['date'] = local.date
    source['slot'] = ((local.hour * 60 + local.minute - opening) // interval).astype(int)
    count = (closing - opening) // interval
    if count < 1:
        raise ValueError('The selected hours must contain at least one full time window.')
    source = source[source.slot < count]
    columns = [{'key': f'w{i}', 'label': f'{clock_label(opening+i*interval)}–{clock_label(opening+(i+1)*interval)}',
                'start': opening+i*interval, 'end': opening+(i+1)*interval} for i in range(count)]
    days = sorted(source.date.unique(), reverse=True)[:max_dates]
    # Extract once; each cell then reads only its tiny NumPy slice.
    arrays = source.reindex(columns=[*required, 'volume', 'buy_volume', 'sell_volume']).to_numpy(dtype=float)
    timestamps = source.index.as_unit('ns').asi8
    groups = source.groupby(['date', 'slot'], sort=False).indices
    day_groups = source.groupby('date', sort=False).indices
    empty = np.empty(0, dtype=np.intp)
    base = int(pd.Timedelta(minutes=base_minutes).value)
    minute = int(pd.Timedelta(minutes=1).value)
    now_ns = int(now.value)
    rows = []
    for day in days:
        positions = day_groups[day]
        values = arrays[positions]
        midnight = int(pd.Timestamp(day).tz_localize(timezone).tz_convert('UTC').value)
        day_start = midnight+opening*minute
        day_end = day_start+count*interval*minute
        cells = []
        for i in range(count):
            indices = groups.get((day, i), empty)
            begin = day_start+i*interval*minute
            cells.append(_cell(arrays[indices], timestamps[indices], begin, begin+interval*minute,
                               base, float(tick), now_ns))
        volume = _array_sum(values[:, 4])
        if volume is None:
            buy, sell = _array_sum(values[:, 5]), _array_sum(values[:, 6])
            volume = buy+sell if buy is not None and sell is not None else None
        expected = max(0, (min(day_end, now_ns)-day_start)//base)
        prices = values[np.isfinite(values[:, [1, 2]]).all(axis=1)]
        price_range = float((prices[:, 1].max()-prices[:, 2].min())/float(tick)) if len(prices) else None
        rows.append({'date': day.isoformat(), 'label': pd.Timestamp(day).strftime('%a %d %b %Y'), 'volume': volume,
                     'partial_volume': volume is not None and len(values) < expected,
                     'range_ticks': price_range, 'cells': cells})
    return {'columns': columns, 'rows': rows, 'metadata': {
        'start_date': first.isoformat(), 'end_date': last.isoformat(), 'start_time': clock_label(opening),
        'end_time': clock_label(closing), 'timezone': timezone, 'interval': interval, 'tick': float(tick),
        'base_minutes': base_minutes, 'observations': len(source), 'as_of': now.isoformat(),
        'dates': len(rows), 'windows': count, 'omitted_tail_minutes': (closing-opening) % interval,
        'complete_cells': sum(c['state'] == 'complete' for row in rows for c in row['cells']),
        'priced_cells': sum(c['move'] is not None for row in rows for c in row['cells']),
        'partial_cells': sum(c['move'] is not None and c['state'] != 'complete' for row in rows for c in row['cells']),
        'flow_cells': sum(c['net'] is not None for row in rows for c in row['cells'])}}
