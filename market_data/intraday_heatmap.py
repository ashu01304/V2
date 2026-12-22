"""Explicit read-only sources for the date/window heatmap."""

import re

import pandas as pd

from analysis.intraday_heatmap import bounds
from .data_client import DataClient
from .structure_parser import parse_structure
from .workflow_client import full_structure


def api_instrument(selection):
    """Only suggest known unit shorthand; never synthesize strategy volume."""
    if not selection or selection['symbol'] == 'CL-CO':
        return ''
    request = parse_structure(full_structure(selection['symbol'], selection['expression']))
    if len(request.terms) != 1:
        return ''
    term = request.terms[0]
    if term.count != 1 or term.kind not in ('MS', 'MF', 'OUT'):
        return ''
    return term.product + '-'.join(code for code, _ in term.legs())


def load_stored(selection, start, end, *, allow_empty=False):
    with DataClient() as client:
        result = client.minute(full_structure(selection['symbol'], selection['expression']), start=start, end=end, interval=None)
    frame = result['data']
    if frame.empty and not allow_empty:
        raise ValueError(result.get('message') or 'No stored minute prices in this date range.')
    frame = frame.set_index('timestamp').sort_index()
    for column in ('open', 'high', 'low', 'close'):
        frame[column] = frame.price
    return frame[['open', 'high', 'low', 'close']], {'base_minutes': 1, 'source': 'Stored minute prices', 'notes': []}


def load_api(instrument, *, start_date, end_date, start_time, end_time, timezone, max_dates=15, now=None,
             client_factory=None, page_loader=None, max_pages=12):
    from API import QHClient
    from API.endpoints import ohlc

    instrument = (instrument or '').strip()
    if not re.fullmatch(r'[A-Za-z0-9:_./-]{1,100}', instrument):
        raise ValueError('Enter a native API instrument code, for example CLH27-J27 or CLBZZXH27-J27.')
    _, _, opening, closing, start, end = bounds(start_date, end_date, start_time, end_time, timezone)
    now = pd.Timestamp.now(tz='UTC') if now is None else pd.Timestamp(now)
    if now.tzinfo is None:
        raise ValueError('Reference time must include a timezone.')
    cursor = int(min(end, now).floor('5min').timestamp()) - 1
    if pd.Timestamp(cursor, unit='s', tz='UTC') <= start:
        raise ValueError('No closed five-minute API candles exist yet in this date range.')
    chunks, pages, notes, exhausted = [], 0, [], False
    factory, fetch = client_factory or QHClient, page_loader or ohlc.fetch
    with factory(timeout=30, max_attempts=2, cache_ttl=300) as client:
        for _ in range(max_pages):
            result = fetch(client, instrument, interval='5M', count=1000, end=cursor,
                           extra_fields=['buyvolume', 'sellvolume'])
            pages += 1
            frame = result.to_frame()
            if frame.empty:
                exhausted = True
                break
            if not {'timestamp', 'open', 'high', 'low', 'close'}.issubset(frame):
                raise ValueError('API response is missing required OHLC fields.')
            frame.timestamp = pd.to_datetime(frame.timestamp, utc=True)
            frame = frame.dropna(subset=['timestamp'])
            if frame.empty:
                exhausted = True
                break
            earliest = frame.timestamp.min()
            chunks.append(frame)
            combined = pd.concat(chunks).drop_duplicates('timestamp')
            visible = combined[(combined.timestamp >= start) & (combined.timestamp < end)]
            local = pd.DatetimeIndex(visible.timestamp).tz_convert(timezone)
            eligible = (local.dayofweek < 5) & (local.hour*60+local.minute >= opening) & (local.hour*60+local.minute < closing)
            if earliest <= start or len(set(local[eligible].date)) > max_dates:
                exhausted = True
                break
            next_cursor = int(earliest.timestamp()) - 1
            if next_cursor >= cursor:
                notes.append('The API did not advance to older bars; displayed coverage may be incomplete.')
                exhausted = True
                break
            cursor = next_cursor
    if not chunks:
        raise ValueError(f'No API OHLC candles returned for {instrument}.')
    frame = pd.concat(chunks).drop_duplicates('timestamp', keep='first').set_index('timestamp').sort_index()
    frame = frame[(frame.index >= start) & (frame.index < end)]
    if not exhausted:
        notes.append(f'Reached the {max_pages}-request limit; showing returned dates only.')
    if not {'buy_volume', 'sell_volume'}.issubset(frame):
        notes.append('The API did not return both buy/sell volume fields; unavailable flow shows N/A.')
    return frame, {'source': f'API OHLC · {instrument}', 'base_minutes': 5, 'pages': pages, 'notes': notes}
