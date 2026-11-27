"""Live-only band distances for visible bookmarks, using 8057's default windows."""

from functools import lru_cache
from math import isfinite

import duckdb
import pandas as pd
from requests import RequestException

from analysis.expiry import OfficialExpiryLookup
from analysis.expression import parse_expression
from market_data.queries import database_signature
from market_data.workflow_client import WorkflowLiveClient
from .seac_experiment import history, align_to_today, prepare_result, statistics_source


ERRORS = (OSError, RuntimeError, ValueError, TypeError, KeyError, duckdb.Error, RequestException)
ROLL_DAYS = 10
YEARS = 8


def signed_distance(price, low, high):
    if not all(isfinite(value) for value in (price, low, high)) or low > high:
        return None
    distance = min(abs(price - low), abs(price - high))
    width = high - low
    if width == 0:
        return 0. if distance == 0 else None
    return (-1 if price < low or price > high else 1) * 100 * distance / width


def calculate_bounds(source, year, position, days=ROLL_DAYS):
    """Match 8057: prior days for current SD, inclusive current day for history."""
    sd_bounds = None
    if year in source:
        current = source.loc[(source.index >= position - days) & (source.index < position), year].dropna()
        if len(current) >= 2:
            mean, deviation = float(current.mean()), float(current.std(ddof=1))
            sd_bounds = (mean - 1.75 * deviation, mean + 1.75 * deviation)
    older = source.drop(columns=[year], errors='ignore')
    visible = older.loc[(older.index >= position - 90) & (older.index <= position + 90)]
    valid_years = visible.columns[visible.notna().any()]
    historical_bounds = None
    # Same coverage requirements as the plotted historical band on 8057.
    if len(valid_years) >= 3 and int(visible.count().sum()) >= 20:
        window = older.loc[(older.index > position - days) & (older.index <= position), valid_years]
        values = window.stack().dropna()
        if len(values) >= 20 and int(window.notna().any().sum()) >= 2:
            historical_bounds = (float(values.quantile(.05)), float(values.quantile(.95)))
    return sd_bounds, historical_bounds


@lru_cache(maxsize=256)
def load_bounds(product, expression, reference_day, quote_day, signature):
    anchor = parse_expression(expression)[0][1]
    year = 2000 + int(anchor[1:])
    expiry = OfficialExpiryLookup().get('CL' if product == 'CL-CO' else product, anchor)
    if expiry is None or pd.Timestamp(quote_day) > pd.Timestamp(expiry):
        return None, None
    reference = pd.Timestamp(reference_day)
    fetch_window = max(1, (pd.Timestamp(expiry) - reference).days + 90 + 365)
    base = history(product, expression, max(2000, year - YEARS + 1), year, fetch_window, signature)
    base = align_to_today(base, product, expression, reference)
    result = prepare_result(base, set(range(max(2000, year - YEARS + 1), year + 1)), [], 90, 'overlay', [])
    source = statistics_source(base, result, [])
    position = (pd.Timestamp(quote_day) - pd.Timestamp(expiry)).days
    return calculate_bounds(source, year, position)


def bookmark_distances(selections, now=None):
    current = pd.Timestamp.now(tz='UTC') if now is None else pd.Timestamp(now)
    current = current.tz_localize('UTC') if current.tzinfo is None else current.tz_convert('UTC')
    signature = database_signature()
    result = {key: {'sd_distance': None, 'historical_distance': None,
                    'sd_bound': None, 'historical_bound': None} for key, _, _ in selections}
    if signature is None:
        return result
    live = WorkflowLiveClient('bookmark-distances')
    try:
        # Batch by product, avoiding one HTTP request per bookmark.
        products = dict.fromkeys(product for _, product, _ in selections)
        for product in products:
            selected = [(key, expression) for key, symbol, expression in selections if symbol == product]
            try:
                quotes = live.quotes(product, [expression for _, expression in selected])
            except ERRORS:
                continue
            for key, expression in selected:
                try:
                    quote = quotes.get(expression) or {}
                    timestamp = pd.to_datetime(quote.get('timestamp'), utc=True)
                    price = float(quote['value'])
                    if pd.isna(timestamp) or not isfinite(price) or price == -100 or not -5 <= (current - timestamp).total_seconds() <= 120:
                        continue
                    bounds = load_bounds(product, expression,
                        current.tz_convert('Europe/London').date().isoformat(), timestamp.date().isoformat(), tuple(signature))
                    for name, band in zip(('sd_distance', 'historical_distance'), bounds):
                        if band is not None:
                            result[key][name] = signed_distance(price, *band)
                            if result[key][name] is not None:
                                result[key][name.replace('_distance', '_bound')] = (
                                    'L' if abs(price - band[0]) <= abs(price - band[1]) else 'U')
                except ERRORS:
                    continue
    finally:
        live.close()
    return result
