"""Three upper-bound models built only from peaks confirmed by the current time."""

from dataclasses import dataclass
import math

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class BoundSettings:
    lookback_minutes: float = 720
    peak_count: int = 20
    minimum_peaks: int = 2
    recency_halflife: float = 120
    cluster_tolerance_ticks: float = 2
    cluster_touches: int = 2
    cluster_buffer_ticks: float = 0
    trend_peak_count: int = 8
    trend_percentile: float = 90
    trend_buffer_ticks: float = 1
    trend_projection_minutes: float = 60
    baseline_halflife: float = 60
    envelope_percentile: float = 80
    envelope_minimum_ticks: float = 3
    envelope_multiplier: float = 1

    def validate(self):
        for name in ('lookback_minutes', 'recency_halflife', 'trend_projection_minutes', 'baseline_halflife', 'envelope_multiplier'):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError(f'{name.replace("_", " ")} must be positive')
        for name in ('peak_count', 'minimum_peaks', 'cluster_touches', 'trend_peak_count'):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not float(value).is_integer() or not 1 <= value <= 100:
                raise ValueError(f'{name.replace("_", " ")} must be a whole number from 1 to 100')
        if self.trend_peak_count < 2:
            raise ValueError('Trend fit needs at least 2 peaks')
        if self.minimum_peaks > self.peak_count or self.cluster_touches > self.peak_count:
            raise ValueError('Required peak counts cannot exceed the shared peak limit')
        for name in ('cluster_tolerance_ticks', 'cluster_buffer_ticks', 'trend_buffer_ticks', 'envelope_minimum_ticks'):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError(f'{name.replace("_", " ")} must be zero or greater')
        for name in ('trend_percentile', 'envelope_percentile'):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 100:
                raise ValueError(f'{name.replace("_", " ")} must be from 0 to 100')


def weighted_quantile(values, weights, percentile):
    order = np.argsort(values, kind='stable')
    ordered = np.asarray(values)[order]
    cumulative = np.cumsum(np.asarray(weights)[order])
    index = np.searchsorted(cumulative, cumulative[-1] * percentile / 100, side='left')
    return float(ordered[min(index, len(ordered) - 1)])


def causal_baseline(times, prices, halflife):
    """Time-weighted average of strictly earlier observations; no current-price input."""
    baseline = np.full(len(prices), np.nan)
    numerator, denominator = 0., 0.
    last_mean = np.nan
    for i, price in enumerate(prices):
        if i:
            decay = math.exp(-math.log(2) * (times[i] - times[i - 1]) / halflife)
            numerator *= decay
            denominator *= decay
        if denominator > 1e-250:
            baseline[i] = numerator / denominator
            last_mean = baseline[i]
        elif i:
            baseline[i] = last_mean
        numerator += price
        denominator += 1
        last_mean = numerator / denominator
    return baseline


def confirmed_peak_events(timestamps, prices, tick, prominence_ticks):
    """Confirm a peak only after both an observed rise and retreat reach P ticks."""
    times = pd.DatetimeIndex(timestamps)
    events = []
    low, high, rising = 0, 0, False
    for i in range(1, len(prices)):
        if times[i] - times[i - 1] != pd.Timedelta(minutes=1):
            low, high, rising = i, i, False
            continue
        if not rising:
            if prices[i] <= prices[low]:
                low = i
            if (prices[i] - prices[low]) / tick >= prominence_ticks - 1e-8:
                high, rising = i, True
        elif prices[i] >= prices[high]:
            high = i
        elif (prices[high] - prices[i]) / tick >= prominence_ticks - 1e-8:
            prominence = min(prices[high] - prices[low], prices[high] - prices[i]) / tick
            events.append(dict(position=high, confirmed_at=i, prominence_ticks=float(prominence)))
            low, high, rising = i, i, False
    return events


def _models(pool, elapsed, prices, baseline, now, tick, settings):
    positions = np.array([p['position'] for p in pool], dtype=int)
    levels = prices[positions]
    weights = np.array([p['prominence_ticks'] for p in pool]) * np.exp2(-(now - elapsed[positions]) / settings.recency_halflife)
    weights /= weights.max()
    cluster, trend, width = None, None, None
    # Overlapping candidate clusters obey max-min tolerance, avoiding chained levels.
    order = np.argsort(levels, kind='stable')
    best = None
    for left in range(len(order)):
        group = order[left:][levels[order[left:]] - levels[order[left]] <= settings.cluster_tolerance_ticks * tick + tick * 1e-8]
        if len(group) < settings.cluster_touches:
            continue
        score = (float(weights[group].sum()), len(group), float(elapsed[positions[group]].max()))
        if best is None or score > best[0]:
            best = (score, weighted_quantile(levels[group], weights[group], 50))
    if best:
        cluster = best[1] + settings.cluster_buffer_ticks * tick
    fit_positions = positions[-int(settings.trend_peak_count):]
    fit_weights = weights[-len(fit_positions):]
    if len(fit_positions) >= 2:
        x, y = elapsed[fit_positions], prices[fit_positions]
        slopes = [(y[j] - y[i]) / (x[j] - x[i]) for i in range(len(x)) for j in range(i + 1, len(x))]
        slope = float(np.median(slopes))
        intercept = weighted_quantile(y - slope * x, fit_weights, 50)
        residual = weighted_quantile(y - (slope * x + intercept), fit_weights, settings.trend_percentile)
        trend = (slope, intercept + residual + settings.trend_buffer_ticks * tick, float(x[-1]))
    offsets = levels - baseline[positions]
    positive = np.isfinite(offsets) & (offsets > 0)
    if positive.sum() >= settings.minimum_peaks:
        width = max(settings.envelope_minimum_ticks * tick,
                    settings.envelope_multiplier * weighted_quantile(offsets[positive], weights[positive], settings.envelope_percentile))
    return cluster, trend, width


def upper_bounds(timestamps, prices, tick, spacing_minutes=10, prominence_ticks=3, settings=None):
    """Return prefix-invariant bounds; later peaks never redraw earlier values."""
    settings = settings or BoundSettings()
    settings.validate()
    times = pd.DatetimeIndex(timestamps)
    prices = np.asarray(prices, dtype=float)
    if (len(times) != len(prices) or not np.isfinite(prices).all() or times.hasnans
            or times.has_duplicates or not times.is_monotonic_increasing):
        raise ValueError('Bounds need finite prices and increasing unique timestamps')
    if not math.isfinite(tick) or tick <= 0 or not math.isfinite(spacing_minutes) or spacing_minutes <= 0 or not math.isfinite(prominence_ticks) or prominence_ticks <= 0:
        raise ValueError('Tick size, spacing and prominence must be positive')
    elapsed = np.array([(stamp - times[0]) / pd.Timedelta(minutes=1) for stamp in times])
    baseline = causal_baseline(elapsed, prices, settings.baseline_halflife)
    events = confirmed_peak_events(times, prices, tick, prominence_ticks)
    by_confirmation = {event['confirmed_at']: event for event in events}
    outputs = {name: np.full(len(prices), np.nan) for name in ('resistance', 'trend', 'envelope')}
    status = {name: ['Waiting for peak history'] * len(prices) for name in outputs}
    pool, previous_key = [], None
    cluster, trend, width = None, None, None
    last_cluster, last_trend, last_width = None, None, None
    for i, now in enumerate(elapsed):
        pool = [peak for peak in pool if now - elapsed[peak['position']] <= settings.lookback_minutes]
        event = by_confirmation.get(i)
        if event is not None and now - elapsed[event['position']] <= settings.lookback_minutes:
            conflicts = [peak for peak in pool if abs(elapsed[peak['position']] - elapsed[event['position']]) < spacing_minutes]
            priority = lambda peak: (peak['prominence_ticks'], prices[peak['position']], -peak['position'])
            if not conflicts or all(priority(event) > priority(peak) for peak in conflicts):
                pool = [peak for peak in pool if peak not in conflicts] + [event]
                pool.sort(key=lambda peak: peak['position'])
        pool = pool[-int(settings.peak_count):]
        key = tuple(peak['position'] for peak in pool)
        if key != previous_key:
            previous_key = key
            cluster, trend, width = (_models(pool, elapsed, prices, baseline, now, tick, settings)
                                     if len(pool) >= settings.minimum_peaks else (None, None, None))
            if cluster is not None:
                last_cluster = cluster
            if trend is not None:
                last_trend = trend
            if width is not None:
                last_width = width
        if last_cluster is not None:
            outputs['resistance'][i] = last_cluster
            status['resistance'][i] = 'Current peak cluster' if cluster is not None else 'Holding last valid resistance level'
        if last_trend is not None:
            projection_end = last_trend[2] + settings.trend_projection_minutes
            outputs['trend'][i] = last_trend[0] * min(now, projection_end) + last_trend[1]
            status['trend'][i] = ('Projection limit reached: holding level flat' if now > projection_end
                                  else 'Current peak fit' if trend is not None else 'Using previous confirmed-peak fit')
        if last_width is not None and np.isfinite(baseline[i]):
            outputs['envelope'][i] = baseline[i] + last_width
            status['envelope'][i] = 'Current peak-distance width' if width is not None else 'Using last valid peak-distance width'
    return dict(**outputs, baseline=baseline, confirmations=events, status=status)
