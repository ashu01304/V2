"""Retrospective local peaks separated by elapsed time, without fixed buckets."""

import numpy as np
import pandas as pd
from scipy.signal import find_peaks


def detect_spaced_peaks(timestamps, prices, minimum_minutes=10, minimum_prominence=0):
    """Return meaningful historical peaks, strongest prominence first for conflicts.

    Prominence is the peak height above the higher of its left/right valley bases.
    Spacing uses elapsed time. Flat tops contribute their middle observation and
    endpoints are excluded. Returned peaks are sorted chronologically.
    """
    if isinstance(minimum_minutes, bool) or not np.isfinite(minimum_minutes) or minimum_minutes <= 0:
        raise ValueError('Peak spacing must be a positive number of minutes')
    times = pd.DatetimeIndex(timestamps)
    values = np.asarray(prices, dtype=float)
    if len(times) != len(values) or not np.isfinite(values).all():
        raise ValueError('Peaks need matching timestamps and finite prices')
    if len(times) and (not times.is_monotonic_increasing or times.has_duplicates or times.hasnans):
        raise ValueError('Peak timestamps must increase without duplicates or missing values')
    if not np.isfinite(minimum_prominence) or minimum_prominence < 0:
        raise ValueError('Peak prominence must be zero or greater')
    tolerance = max(1e-12, minimum_prominence * 1e-9)
    candidates, properties = find_peaks(values, prominence=max(0, minimum_prominence - tolerance))
    details = {int(position): dict(position=int(position), prominence=float(properties['prominences'][i]),
                                  left_base=int(properties['left_bases'][i]), right_base=int(properties['right_bases'][i]))
               for i, position in enumerate(candidates)}
    nanos = np.array([time.value for time in times], dtype=np.int64)
    separation = pd.Timedelta(minutes=minimum_minutes).value
    blocked = np.zeros(len(values), dtype=bool)
    selected = []
    for index in sorted(candidates, key=lambda index: (-details[int(index)]['prominence'], -values[index], index)):
        if blocked[index]:
            continue
        selected.append(index)
        # Exactly N minutes apart is allowed; only strictly closer points conflict.
        left = np.searchsorted(nanos, nanos[index] - separation, side='right')
        right = np.searchsorted(nanos, nanos[index] + separation, side='left')
        blocked[left:right] = True
    return [details[int(index)] for index in sorted(selected)]



def spaced_peaks(timestamps, prices, minimum_minutes=10, minimum_prominence=0):
    """Return only positions; detailed prominence and bases are available above."""
    return [peak['position'] for peak in detect_spaced_peaks(timestamps, prices, minimum_minutes, minimum_prominence)]
