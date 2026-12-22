"""Candle-pattern discovery from one-minute source observations.

No price interpolation, incomplete candles, or validation-fitted templates.
Direction is frozen on discovery data. Evidence uses a session-level mean test
of hit-rate lift over that session's unconditional directional hit rate, with
Benjamini-Yekutieli correction across every reported rule/horizon.
"""

from dataclasses import dataclass, field
from math import isfinite

import numpy as np
import pandas as pd
from scipy.stats import ttest_1samp

from market_data.workflow_client import SESSION_MINUTES, SESSION_TIMEZONE

TIMEFRAMES = (5, 15, 30, 60, 120)
HORIZONS = (1, 2, 3, 6, 12)  # Closed candles, never individual source minutes.
METHODS = {'autocorrelation': 'Autocorrelation', 'time': 'Time of day',
           'matching': 'Pattern matching', 'conditional': 'Conditional probability',
           'consecutive': 'Consecutive movements'}
WINDOWS = (2, 3, 5, 10, 20)  # Candle counts.
DEFAULT_TICKS = {'CL': .01, 'CO': .01, 'CL-CO': .01, 'NG': .001, 'G': .25, 'HO': .0001, 'RB': .0001}


def whole(value, name, low, high):
    if value is None or not isfinite(float(value)) or int(value) != float(value) or not low <= int(value) <= high:
        raise ValueError(f'{name} must be a whole number from {low} to {high}.')
    return int(value)


def prepare_minutes(minutes, tick):
    if not isfinite(float(tick)) or float(tick) <= 0:
        raise ValueError('Tick size must be positive and finite.')
    if not isinstance(minutes.index, pd.DatetimeIndex) or minutes.index.tz is None:
        raise ValueError('Minute observations must have timezone-aware timestamps.')
    series = pd.to_numeric(minutes['price'], errors='coerce').sort_index()
    series = series[np.isfinite(series) & series.index.notna()]
    series = series.groupby(series.index.floor('min')).last()
    local = series.index.tz_convert(SESSION_TIMEZONE).tz_localize(None)
    session = (local - pd.Timedelta(hours=17)).normalize() + pd.Timedelta(days=1)
    clock = (local.hour * 60 + local.minute - 17 * 60) % 1440
    valid = (clock < SESSION_MINUTES) & (session.dayofweek < 5)
    frame = pd.DataFrame({'price': series.to_numpy()[valid] / float(tick),
                          'session': session[valid], 'minute': clock[valid]}, index=series.index[valid])
    if frame.empty:
        raise ValueError('No weekday trading-session minute observations are available.')
    breaks = (frame.index.to_series().diff() != pd.Timedelta(minutes=1)) | frame.session.ne(frame.session.shift())
    frame['run'] = breaks.cumsum().to_numpy()
    frame['position'] = frame.groupby('run').cumcount()
    frame['remaining'] = frame.groupby('run')['run'].transform('size') - frame.position - 1
    frame['change'] = frame.groupby('run').price.diff().round(8)
    return frame


def aggregate_candles(minutes, tick, timeframe=5, *, cross_sessions=True, now=None):
    """Session-open-aligned OHLC with every source minute present and bar closed.

    Index timestamps are decision/close times, not candle opens. Scheduled
    weekday/weekend session breaks may join runs; an unexpected missing candle
    or session never does. An undersized end-of-session tail is omitted.
    """
    if timeframe not in TIMEFRAMES:
        raise ValueError('Choose a candle timeframe of 5, 15, 30, 60 or 120 minutes.')
    timeframe = int(timeframe)
    source = prepare_minutes(minutes, tick)
    source['bucket'] = source.minute // timeframe
    groups = source.groupby(['session', 'bucket'], sort=True)
    candles = groups.agg(open=('price', 'first'), high=('price', 'max'), low=('price', 'min'),
                         close=('price', 'last'), count=('price', 'size'))
    candles['minute'] = (candles.index.get_level_values('bucket') + 1) * timeframe
    ends = (pd.DatetimeIndex(candles.index.get_level_values('session')) - pd.Timedelta(days=1)
            + pd.Timedelta(hours=17) + pd.to_timedelta(candles.minute.to_numpy(), unit='min'))
    ends = ends.tz_localize(SESSION_TIMEZONE).tz_convert('UTC')
    as_of = pd.Timestamp.now(tz='UTC') if now is None else pd.Timestamp(now)
    if as_of.tzinfo is None:
        raise ValueError('Candle reference time must include a timezone.')
    complete = (candles['count'].to_numpy() == timeframe) & (candles.minute.to_numpy() <= SESSION_MINUTES) & (ends <= as_of)
    discarded = int(np.sum(~complete))
    frame = candles.loc[complete].copy()
    frame['session'] = frame.index.get_level_values('session')
    frame.index = ends[complete]
    frame.index.name = 'timestamp'
    if frame.empty:
        raise ValueError(f'No complete, closed {timeframe}-minute candles are available. Missing minutes and partial candles are excluded.')
    frame['price'] = frame['close']
    same_session = frame.session.eq(frame.session.shift())
    continuous = same_session & frame.minute.eq(frame.minute.shift() + timeframe)
    if cross_sessions:
        scheduled = (frame.session.eq(frame.session.shift() + pd.offsets.BDay(1))
                     & frame.minute.eq(timeframe)
                     & frame.minute.shift().eq(SESSION_MINUTES // timeframe * timeframe))
        continuous = continuous | scheduled
    frame['run'] = (~continuous).cumsum().to_numpy()
    frame['position'] = frame.groupby('run').cumcount()
    frame['remaining'] = frame.groupby('run')['run'].transform('size') - frame.position - 1
    frame['change'] = frame.groupby('run').price.diff().round(8)
    frame.attrs.update(timeframe=timeframe, source_minutes=len(source), discarded_candles=discarded,
                       cross_sessions=bool(cross_sessions))
    return frame


def independent_events(indices, frame, lookback, horizon):
    """A rule's complete input/outcome windows never overlap in a contiguous run."""
    picked, previous_run, end = [], None, -1
    runs = frame.run.to_numpy()
    for index in indices:
        run = runs[index]
        if run != previous_run or index - lookback > end:
            picked.append(index)
            previous_run, end = run, index + horizon
    return np.asarray(picked, dtype=int)


def adjusted_probabilities(values):
    """BY adjustment remains conservative when the screened hypotheses depend."""
    values = np.asarray(values, dtype=float)
    if not len(values):
        return values
    order = np.argsort(values)
    count = len(values)
    ranked = values[order] * count * np.sum(1 / np.arange(1, count + 1)) / np.arange(1, count + 1)
    corrected = np.minimum(1, np.minimum.accumulate(ranked[::-1])[::-1])
    result = np.empty(count)
    result[order] = corrected
    return result


def probabilities(values):
    values = np.asarray(values)
    if not len(values):
        return {'up': None, 'down': None, 'flat': None, 'mean': None, 'median': None, 'std': None}
    return {'up': float(np.mean(values > 1e-8) * 100), 'down': float(np.mean(values < -1e-8) * 100),
            'flat': float(np.mean(np.abs(values) <= 1e-8) * 100), 'mean': float(np.mean(values)),
            'median': float(np.median(values)), 'std': float(np.std(values, ddof=1)) if len(values) > 1 else None}


def session_evidence(lifts):
    """One-sided t approximation for mean lift, treating sessions as clusters.

    Do not substitute a sign test: skewed hit rates can have positive signs on
    most days despite no improvement in their mean. Constant/few-day samples
    cannot provide a variance estimate and remain exploratory.
    """
    values = np.asarray(lifts, dtype=float)
    if len(values) < 10 or np.mean(values) <= 1e-12 or np.std(values) <= 1e-12:
        return 1.
    return float(ttest_1samp(values, 0, alternative='greater').pvalue)


@dataclass
class PatternReport:
    frame: pd.DataFrame
    split: int
    tick: float
    timeframe: int = 5
    rules: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    events: dict = field(default_factory=dict)
    acf: list = field(default_factory=list)
    metadata: dict = field(default_factory=dict)

    def paths(self, row, maximum=None):
        indices = self.events[row['id']]['test']
        if maximum is not None and len(indices) > maximum:
            indices = indices[np.linspace(0, len(indices) - 1, maximum).astype(int)]
        offsets = np.arange(-row['lookback'], row['horizon'] + 1)
        prices = self.frame.price.to_numpy()
        return offsets, prices[indices[:, None] + offsets] - prices[indices, None]


def _shapes(prices, ends, window):
    offsets = np.arange(-window, 1)
    paths = prices[ends[:, None] + offsets]
    paths = paths - paths[:, :1]
    norms = np.linalg.norm(paths, axis=1)
    valid = norms > 1e-8
    normalized = np.zeros_like(paths)
    normalized[valid] = paths[valid] / norms[valid, None]
    return normalized, valid


def pattern_rules(frame, split, max_lag=20, slot=30, max_ticks=12, max_streak=10, similarity=.85):
    n = len(frame)
    prices, positions = frame.price.to_numpy(), frame.position.to_numpy()
    returns = frame.change.to_numpy()
    rules = []

    def add(method, label, lookback, mask, **details):
        rules.append({'key': str(len(rules)), 'method': method, 'pattern': label, 'lookback': lookback,
                      'indices': np.flatnonzero(mask), 'active': bool(mask[-1]), **details})

    for lag in range(1, max_lag + 1):
        signal = np.full(n, np.nan)
        if lag <= n:
            signal[lag - 1:] = returns[:n - lag + 1]
        valid = positions >= lag
        for sign, name in ((1, 'Positive'), (-1, 'Negative')):
            add('autocorrelation', f'{name} candle change at lag {lag} candles', lag,
                valid & (signal * sign > 1e-8), lag=lag, side=sign)

    weekday = frame.session.dt.dayofweek.to_numpy()
    minute = frame.minute.to_numpy()
    for day in range(5):
        for start in range(0, SESSION_MINUTES + 1, slot):
            clock = (17 * 60 + start) % 1440
            add('time', f'{["Mon", "Tue", "Wed", "Thu", "Fri"][day]} {clock // 60:02d}:{clock % 60:02d} Chicago',
                0, (weekday == day) & (minute == start), day=day, slot=start)

    for duration in WINDOWS:
        moves = np.full(n, np.nan)
        if duration < n:
            moves[duration:] = prices[duration:] - prices[:-duration]
        for threshold in range(2, max_ticks + 1, 2):
            for side, name in ((1, 'Up'), (-1, 'Down')):
                add('conditional', f'{name} at least {threshold} ticks in {duration} candles', duration,
                    (positions >= duration) & (moves * side >= threshold - 1e-8),
                    duration=duration, threshold=threshold, side=side)

    streaks = np.zeros(n, dtype=int)
    previous, length = 0, 0
    for index, move in enumerate(returns):
        sign = int(np.sign(move)) if np.isfinite(move) else 0
        length = length + 1 if sign and sign == previous else (1 if sign else 0)
        previous = sign
        streaks[index] = length * sign
    for count in range(2, max_streak + 1):
        for side, name in ((1, 'upward'), (-1, 'downward')):
            add('consecutive', f'{count} consecutive {name} candle closes', count, streaks == count * side,
                streak=count, side=side)

    # Deterministic spherical k-means, fit only on non-overlapping discovery windows.
    for window in WINDOWS:
        ends = np.flatnonzero(positions >= window)
        train = ends[ends < split]
        train = independent_events(train, frame, window, 0)
        if len(train) < 24:
            continue
        if len(train) > 2000:
            train = train[np.linspace(0, len(train) - 1, 2000).astype(int)]
        examples, valid = _shapes(prices, train, window)
        examples = examples[valid]
        if len(examples) < 24:
            continue
        centers = [examples[0]]
        for _ in range(3):
            distance = np.min([np.sum((examples - center) ** 2, axis=1) for center in centers], axis=0)
            centers.append(examples[np.argmax(distance)])
        centers = np.asarray(centers)
        for _ in range(12):
            labels = np.argmax(examples @ centers.T, axis=1)
            for cluster in range(len(centers)):
                members = examples[labels == cluster]
                if len(members):
                    center = members.mean(axis=0)
                    norm = np.linalg.norm(center)
                    if norm > 1e-8:
                        centers[cluster] = center / norm
        normalized, valid = _shapes(prices, ends, window)
        scores = normalized @ centers.T
        labels = scores.argmax(axis=1)
        similarities = scores.max(axis=1)
        for cluster in range(len(centers)):
            mask = np.zeros(n, dtype=bool)
            mask[ends] = valid & (labels == cluster) & (similarities >= similarity)
            add('matching', f'{window}-candle formation {cluster + 1}', window, mask,
                window=window, cluster=cluster, template=centers[cluster].tolist())
    return rules


def build_report(minutes, *, timeframe=5, tick=.01, max_lag=20, slot=None, max_ticks=12, max_streak=10,
                 similarity=.85, cross_sessions=True):
    if timeframe not in TIMEFRAMES:
        raise ValueError('Choose a candle timeframe of 5, 15, 30, 60 or 120 minutes.')
    max_lag = whole(max_lag, 'Maximum lag', 1, 120)
    max_ticks = whole(max_ticks, 'Maximum movement', 2, 40)
    max_streak = whole(max_streak, 'Maximum streak', 2, 10)
    slot = max(30, timeframe) if slot is None else slot
    if slot not in TIMEFRAMES or slot < timeframe or slot % timeframe:
        raise ValueError('Time slots must be 5, 15, 30, 60 or 120 minutes and a multiple of the candle timeframe.')
    if not .5 <= float(similarity) <= .99:
        raise ValueError('Pattern similarity must be between 0.50 and 0.99.')
    frame = aggregate_candles(minutes, tick, timeframe, cross_sessions=cross_sessions)
    sessions = frame.session.drop_duplicates().to_numpy()
    if len(sessions) < 8:
        raise ValueError(f'At least 8 trading sessions with complete {timeframe}-minute candles are needed for discovery and validation; found {len(sessions)}.')
    boundary = sessions[min(len(sessions) - 3, len(sessions) * 7 // 10)]
    split = int(np.flatnonzero(frame.session.to_numpy() >= boundary)[0])
    report = PatternReport(frame, split, float(tick), int(timeframe))
    report.rules = pattern_rules(frame, split, max_lag, slot, max_ticks, max_streak, float(similarity))
    prices, remaining = frame.price.to_numpy(), frame.remaining.to_numpy()
    day_codes, days = pd.factorize(frame.session)
    test_days = np.unique(day_codes[split:])
    outcomes = {}
    bases = {}
    for horizon in HORIZONS:
        values = np.full(len(frame), np.nan)
        valid = np.flatnonzero(remaining >= horizon)
        values[valid] = (prices[valid + horizon] - prices[valid]).round(8)
        outcomes[horizon] = values
        # Fixed, non-overlapping unconditional observations for each held-out session.
        indices = independent_events(valid[valid >= split], frame, 0, horizon)
        bases[horizon] = {int(day): values[indices[day_codes[indices] == day]] for day in test_days}

    for rule in report.rules:
        for horizon in HORIZONS:
            eligible = rule['indices'][remaining[rule['indices']] >= horizon]
            train = eligible[eligible + horizon < split]
            test = eligible[eligible - rule['lookback'] >= split]
            train = independent_events(train, frame, rule['lookback'], horizon)
            test = independent_events(test, frame, rule['lookback'], horizon)
            train_values, test_values = outcomes[horizon][train], outcomes[horizon][test]
            if len(train) < 8:
                continue  # No direction is inferred from validation, including rare rules.
            train_stats, test_stats = probabilities(train_values), probabilities(test_values)
            direction = 1 if train_stats['up'] >= train_stats['down'] else -1
            hit_key = 'up' if direction == 1 else 'down'
            session_lifts = []
            for day in np.unique(day_codes[test]):
                sample = test_values[day_codes[test] == day]
                baseline = bases[horizon][int(day)]
                if len(sample) and len(baseline):
                    session_lifts.append(float(np.mean(sample * direction > 1e-8) - np.mean(baseline * direction > 1e-8)))
            p = session_evidence(session_lifts)
            blocks = []
            for group in np.array_split(test_days, 3):
                values = test_values[np.isin(day_codes[test], group)]
                blocks.append({'samples': len(values), 'hit': float(np.mean(values * direction > 1e-8) * 100) if len(values) else None})
            row = {**{k: v for k, v in rule.items() if k not in ('indices', 'template')},
                   'id': f"{rule['key']}:{horizon}", 'horizon': horizon, 'horizon_minutes': horizon * timeframe,
                   'direction': 'Up' if direction == 1 else 'Down', 'sign': direction,
                   'train_samples': len(train), 'samples': len(test), 'sessions': len(session_lifts),
                   'accuracy': test_stats[hit_key], 'train_accuracy': train_stats[hit_key],
                   'mean': test_stats['mean'], 'median': test_stats['median'], 'std': test_stats['std'],
                   'up': test_stats['up'], 'down': test_stats['down'], 'flat': test_stats['flat'],
                   'p': p, 'lift': float(np.mean(session_lifts) * 100) if session_lifts else None,
                   'blocks': blocks, 'supported': False}
            report.rows.append(row)
            report.events[row['id']] = {'train': train, 'test': test}

    qvalues = adjusted_probabilities([r['p'] for r in report.rows])
    for row, q in zip(report.rows, qvalues):
        row['q'] = float(q)
        enough = row['samples'] >= 20 and row['sessions'] >= 10
        row['supported'] = bool(enough and q <= .05 and row['lift'] > 0)
        row['status'] = 'Supported on holdout' if row['supported'] else 'Exploratory' if enough else 'Too few observations'
        row['consistency'] = ' / '.join(f"{block['hit']:.0f}% ({block['samples']})" if block['hit'] is not None else 'No samples' for block in row['blocks'])

    returns = frame.change.to_numpy()
    for lag in range(1, max_lag + 1):
        values = []
        for low, high in ((0, split), (split, len(frame))):
            # Both close-to-close changes must start inside their own partition.
            ends = np.arange(low + lag + 1, high)
            ends = ends[frame.position.to_numpy()[ends] >= lag + 1]
            x, y = returns[ends - lag], returns[ends]
            valid = np.isfinite(x) & np.isfinite(y)
            x, y = x[valid], y[valid]
            correlation = float(np.corrcoef(x, y)[0, 1]) if len(x) >= 3 and np.std(x) > 1e-8 and np.std(y) > 1e-8 else None
            values.append((correlation, len(x)))
        report.acf.append({'lag': lag, 'train': values[0][0], 'test': values[1][0],
                           'samples': values[1][1], 'band': 1.96 / np.sqrt(values[1][1]) if values[1][1] else None})
    report.metadata = {'observations': len(frame), 'source_minutes': frame.attrs['source_minutes'],
                       'timeframe': timeframe, 'discarded_candles': frame.attrs['discarded_candles'],
                       'cross_sessions': bool(cross_sessions),
                       'sessions': len(sessions), 'train_sessions': len(np.unique(day_codes[:split])),
                       'test_sessions': len(test_days), 'first': frame.index[0].isoformat(), 'last': frame.index[-1].isoformat(),
                       'split': frame.index[split].isoformat(), 'slot': slot, 'tick': tick, 'hypotheses': len(report.rows),
                       'similarity': similarity, 'max_lag': max_lag,
                       'longest_run': int(frame.groupby('run').size().max()),
                       'supported': sum(row['supported'] for row in report.rows)}
    return report
