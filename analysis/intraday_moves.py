"""Find the top decile of complete, overlapping intraday price-change windows."""

import numpy as np
import pandas as pd


def monotonic_sections(timestamps, prices, tick, threshold_ticks=5, allowed_drawdown_ticks=0, inclusive_threshold=False):
    """Directional runs allowing K ticks of retracement from their running extreme."""
    if not np.isfinite(tick) or tick <= 0:
        raise ValueError('Tick size must be positive')
    if not np.isfinite(threshold_ticks) or threshold_ticks < 0:
        raise ValueError('Tick threshold must be zero or greater')
    if not np.isfinite(allowed_drawdown_ticks) or allowed_drawdown_ticks < 0:
        raise ValueError('Allowed pullback must be zero or greater')
    times = pd.DatetimeIndex(timestamps)
    values = np.asarray(prices, dtype=float)
    dates = times.tz_convert('Europe/London').date
    moves = []
    start, extreme, direction = 0, 0, 0

    def finish(end, confirmed_at=None):
        if not direction or end <= start:
            return
        change = float((values[end] - values[start]) / tick)
        qualifies = abs(change) >= threshold_ticks - 1e-8 if inclusive_threshold else abs(change) > threshold_ticks + 1e-8
        if qualifies:
            minutes = float((times[end] - times[start]) / pd.Timedelta(minutes=1))
            moves.append(dict(start=start, end=end, change_ticks=change,
                              minutes=minutes, speed=abs(change) / minutes,
                              confirmed_at=confirmed_at))

    for i in range(1, len(values)):
        if (not np.isfinite(values[i - 1:i + 1]).all() or dates[i] != dates[i - 1]
                or times[i] - times[i - 1] != pd.Timedelta(minutes=1)):
            finish(extreme)
            start, extreme, direction = i, i, 0
            continue
        if not direction:
            delta = values[i] - values[start]
            if abs(delta) <= tick * 1e-8:
                start = extreme = i
                continue
            direction = 1 if delta > 0 else -1
            extreme = i
            continue
        if direction * (values[i] - values[extreme]) >= 0:
            extreme = i
            continue
        retracement = direction * (values[extreme] - values[i]) / tick
        if retracement > allowed_drawdown_ticks + 1e-8:
            finish(extreme, i)
            start, extreme, direction = extreme, i, -direction
    finish(extreme)
    return moves


def threshold_signals(timestamps, prices, tick, threshold_ticks=5, allowed_drawdown_ticks=1):
    """Emit once per run, at the first observed N-tick crossing, using only past data."""
    if not np.isfinite(tick) or tick <= 0:
        raise ValueError('Tick size must be positive')
    if not np.isfinite(threshold_ticks) or threshold_ticks <= 0:
        raise ValueError('Entry movement N must be greater than zero')
    if not np.isfinite(allowed_drawdown_ticks) or allowed_drawdown_ticks < 0:
        raise ValueError('Allowed pullback K must be zero or greater')
    times = pd.DatetimeIndex(timestamps)
    values = np.asarray(prices, dtype=float)
    dates = times.tz_convert('Europe/London').date
    signals = []
    start, extreme, direction, fired = 0, 0, 0, False
    for i in range(1, len(values)):
        if (not np.isfinite(values[i - 1:i + 1]).all() or dates[i] != dates[i - 1]
                or times[i] - times[i - 1] != pd.Timedelta(minutes=1)):
            start, extreme, direction, fired = i, i, 0, False
            continue
        if not direction:
            change = (values[i] - values[start]) / tick
            if abs(change) <= 1e-8:
                start = extreme = i
                continue
            direction = 1 if change > 0 else -1
            extreme = i
        elif direction * (values[i] - values[extreme]) >= 0:
            extreme = i
        else:
            retracement = direction * (values[extreme] - values[i]) / tick
            # N is always an entry trigger, even when K would tolerate that pullback.
            if retracement > allowed_drawdown_ticks + 1e-8 or retracement >= threshold_ticks - 1e-8:
                start, extreme, direction, fired = extreme, i, -direction, False
        change = float((values[i] - values[start]) / tick)
        if not fired and direction * change >= threshold_ticks - 1e-8:
            signals.append(dict(start=start, end=i, change_ticks=change, signal_index=i))
            fired = True
    return signals


def qualifying_sections(timestamps, prices, tick, minutes=5, minimum_ticks=5):
    """Every complete window meeting the time and absolute price-change conditions."""
    if not np.isfinite(tick) or tick <= 0:
        raise ValueError('Tick size must be positive')
    if not isinstance(minutes, int) or not 1 <= minutes <= 120:
        raise ValueError('Time window must be a whole number from 1 to 120 minutes')
    if not np.isfinite(minimum_ticks) or minimum_ticks <= 0:
        raise ValueError('Minimum change must be positive')
    starts, ends, changes = window_changes(timestamps, prices, minutes)
    ticks = changes / tick
    return [dict(start=int(start), end=int(end), change_ticks=float(change),
                 minutes=minutes, speed=float(abs(change) / minutes))
            for start, end, change in zip(starts, ends, ticks)
            if abs(change) >= minimum_ticks - 1e-8]


def window_changes(timestamps, prices, window):
    """Return start/end positions and signed changes for complete London-day windows."""
    times = pd.DatetimeIndex(timestamps)
    prices = np.asarray(prices, dtype=float)
    if len(prices) <= window:
        return np.array([], dtype=int), np.array([], dtype=int), np.array([], dtype=float)
    # A cumulative break count excludes windows spanning missing minutes.
    breaks = np.r_[0, np.cumsum((times[1:] - times[:-1]) != pd.Timedelta(minutes=1))]
    dates = times.tz_convert('Europe/London').date
    ends = np.arange(window, len(prices))
    starts = ends - window
    valid = (breaks[ends] == breaks[starts]) & (dates[ends] == dates[starts])
    changes = prices[ends] - prices[starts]
    valid &= np.isfinite(changes)
    return starts[valid], ends[valid], changes[valid]


def fastest_sections(timestamps, prices, window):
    """Return highlighted edges, the 90th-percentile rate, and window counts.

    Score complete windows by abs(end price - start price) / elapsed minutes.
    Ties at the cutoff count; zero moves are never highlighted.
    """
    starts, ends, changes = window_changes(timestamps, prices, window)
    edges = np.zeros(max(0, len(prices) - 1), dtype=bool)
    if not len(changes):
        return edges, None, 0, 0
    rates = np.abs(changes) / window
    cutoff = float(np.quantile(rates, .9))
    selected = (rates >= cutoff) & (rates > 0)
    coverage = np.zeros(len(prices) + 1, dtype=int)
    np.add.at(coverage, starts[selected], 1)
    np.add.at(coverage, ends[selected], -1)
    edges = np.cumsum(coverage)[:len(prices) - 1] > 0
    return edges, cutoff, int(selected.sum()), len(changes)


def adaptive_sections(timestamps, prices, tick, minimum_minutes=5, maximum_minutes=60, minimum_ticks=5):
    """Rank all durations, then greedily retain non-overlapping top-decile moves."""
    if not np.isfinite(tick) or tick <= 0:
        raise ValueError('Tick size must be positive')
    if not (isinstance(minimum_minutes, int) and isinstance(maximum_minutes, int)
            and 1 <= minimum_minutes <= maximum_minutes <= 120):
        raise ValueError('Choose whole-minute limits with 1 ≤ minimum ≤ maximum ≤ 120')
    if not np.isfinite(minimum_ticks) or minimum_ticks <= 0:
        raise ValueError('Minimum change must be positive')
    candidates = []
    for duration in range(minimum_minutes, maximum_minutes + 1):
        starts, ends, changes = window_changes(timestamps, prices, duration)
        changes = changes / tick
        valid = np.abs(changes) >= minimum_ticks - 1e-8
        if valid.any():
            candidates.append(np.column_stack([starts[valid], ends[valid], changes[valid],
                                                np.full(valid.sum(), duration)]))
    if not candidates:
        return [], None, 0
    values = np.concatenate(candidates)
    speeds = np.abs(values[:, 2]) / values[:, 3]
    cutoff = float(np.quantile(speeds, .9))
    values, speeds = values[speeds >= cutoff], speeds[speeds >= cutoff]
    order = np.lexsort((values[:, 0], values[:, 3], -np.abs(values[:, 2]), -speeds))
    occupied = np.zeros(max(0, len(prices) - 1), dtype=bool)
    moves = []
    for index in order:
        start, end, change, duration = values[index]
        start, end = int(start), int(end)
        if occupied[start:end].any():
            continue
        occupied[start:end] = True
        moves.append(dict(start=start, end=end, change_ticks=float(change),
                          minutes=int(duration), speed=float(speeds[index])))
    return sorted(moves, key=lambda move: move['start']), cutoff, sum(len(batch) for batch in candidates)
