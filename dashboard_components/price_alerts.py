"""Alert validation and live-only threshold evaluation."""

from datetime import datetime, timezone
from math import isfinite
import re
from uuid import uuid4
from zoneinfo import ZoneInfo

from analysis.contract_universe import load_expiries
from market_data.config import LIVE_PRODUCTS
from market_data.live_resolver import plan
from market_data.structure_parser import MONTHS, canonical_structure, month_code, parse_structure
from market_data.workflow_client import full_structure


PRODUCTS = [*LIVE_PRODUCTS, 'CL-CO']
ALERT_TICK = .01
BUILDER_KINDS = {'spread': ('Spread', (1, -1)), 'fly': ('Fly', (1, -2, 1)),
                 'defly': ('Defly', (1, -3, 3, -1)), 'leg': ('Leg', (1,))}
MONTH_NAMES = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')


def alert_identity(alert):
    try:
        request = parse_structure(alert['structure'])
    except ValueError:
        try:
            request = parse_structure(alert['product'] + ' ' + alert['structure'])
        except ValueError:
            request = parse_structure(full_structure(alert['product'], alert['structure']))
    return (alert['product'], alert['direction'], tuple(sorted(request.exposures().items())))


def upsert_alert(saved, alert, *, editing=None):
    """Keep one alert per exact net structure and condition, preserving its mute."""
    identity = alert_identity(alert)
    matches = []
    for index, row in enumerate(saved):
        try:
            same = alert_identity(row) == identity
        except (ValueError, TypeError, KeyError):
            same = False
        if same or editing and row.get('id') == editing:
            matches.append(index)
    if not matches:
        if len(saved) >= 64:
            raise ValueError('Use up to 64 alerts. Remove one before adding another.')
        if any(row.get('id') == alert['id'] for row in saved):
            alert = {**alert, 'id': uuid4().hex}
        return [*saved, alert], False
    existing = saved[matches[0]]
    replacement = {**alert, 'id': existing['id'], 'muted': existing.get('muted', False)}
    return [replacement if index == matches[0] else row for index, row in enumerate(saved)
            if index not in matches or index == matches[0]], True


def select_alerts(evaluated, search='', sort='added'):
    """Filter display only; callers still evaluate and monitor every saved alert."""
    query = (search or '').casefold()
    symbols = re.compile(r'(?<![a-z0-9])(?:' + '|'.join(
        re.escape(product.casefold()) for product in sorted(PRODUCTS, key=len, reverse=True)) + r')(?![a-z0-9])')
    products = {match.group() for match in symbols.finditer(query)}
    tokens = re.findall(r'[a-z0-9]+', symbols.sub(' ', query))
    selected = []
    for alert, result in evaluated:
        if products and alert['product'].casefold() not in products:
            continue
        text = ' '.join([alert['product'], alert['structure'], alert['text'], readable_structure(alert)])
        for short, full in zip(MONTH_NAMES, ('January', 'February', 'March', 'April', 'May', 'June',
                                           'July', 'August', 'September', 'October', 'November', 'December')):
            if re.search(r'\b' + short + r'\b', text, flags=re.I):
                text += ' ' + full
        text = text.casefold()
        if all(token in text for token in tokens):
            selected.append((alert, result))
    if sort == 'closest':
        selected.sort(key=lambda pair: abs(pair[1]['price'] - pair[0]['target'])
                      if pair[1]['price'] is not None and pair[1].get('state') != 'unavailable' else float('inf'))
    return selected


def readable_structure(alert):
    """Describe the entered construction, or an exact decomposition of old raw legs."""
    request = parse_structure(alert['text'])
    exposure = request.exposures()
    kinds = {'MS': 'spread', 'MF': 'fly', 'DF': 'defly', 'DDF': 'double defly', 'OUT': 'leg'}
    terms = None
    cells = alert.get('builder_cells')
    if cells:
        try:
            built = parse_structure(full_structure(alert['product'], builder_expression(cells))).exposures()
            if built.keys() == exposure.keys() and all(abs(built[key] - exposure[key]) < 1e-8 for key in built):
                terms = [((2000 + int(code[1:])) * 12 + MONTHS.index(code[0]),
                          item['kind'], int(item.get('gap', 1)), float(item['count']))
                         for code, item in cells.items() if float(item['count'])]
        except (KeyError, ValueError, TypeError):
            pass
    if terms is None:
        terms = [(term.anchor, kinds[term.kind], term.gap, term.count) for term in request.terms]
        if all(term.kind == 'OUT' for term in request.terms):
            weights = {(2000 + int(code[1:])) * 12 + MONTHS.index(code[0]): weight
                       for (_, code), weight in exposure.items()}
            # A pair of flies can lose its middle month when the raw legs are netted.
            # Recover an exact fly construction first, then try spreads.
            for kind in ('fly', 'spread'):
                remaining, candidate = dict(weights), []
                pattern = BUILDER_KINDS[kind][1]
                for anchor in range(min(weights), max(weights) - len(pattern) + 2):
                    count = remaining.get(anchor, 0.)
                    if abs(count) < 1e-10:
                        continue
                    candidate.append((anchor, kind, 1, count))
                    for offset, weight in enumerate(pattern):
                        position = anchor + offset
                        remaining[position] = remaining.get(position, 0.) - count * weight
                if candidate and len(candidate) <= len(terms) and all(abs(value) < 1e-8 for value in remaining.values()):
                    terms = candidate
                    break
    parts = []
    for anchor, kind, gap, count in sorted(terms):
        year, month = divmod(anchor, 12)
        label = f'{abs(count):g} {MONTH_NAMES[month]} {year}'
        if kind != 'leg':
            label += ' ' + kind
            if gap != 1:
                label += f' ({gap}-month spacing)'
        parts.append((' − ' if count < 0 else ' + ') + label if parts else ('−' if count < 0 else '') + label)
    return ''.join(parts)


def contract_months(product, cells=None, *, today=None):
    today = today or datetime.now(ZoneInfo('Europe/London')).date()
    calendars = [dict(load_expiries(symbol)) for symbol in (('CL', 'CO') if product == 'CL-CO' else (product,))]
    active = [code for code in set.intersection(*(set(items) for items in calendars))
              if min(items[code] for items in calendars) >= today]
    if not active:
        raise ValueError('No unexpired contracts in the expiry calendar for this product.')
    ordinal = lambda code: (2000 + int(code[1:])) * 12 + MONTHS.index(code[0])
    first = min(map(ordinal, active))
    months = {month_code(first + offset) for offset in range(48) if first + offset < 2100 * 12}
    months.update((cells or {}).keys())
    return sorted(months, key=ordinal)


def builder_cell(count, kind, gap):
    try:
        count, spacing = float(count), float(gap)
        if not isfinite(count) or abs(count) > 1_000_000:
            raise ValueError()
        if not isfinite(spacing) or not spacing.is_integer() or not 1 <= spacing <= 24:
            raise ValueError()
    except (ValueError, TypeError, OverflowError) as error:
        raise ValueError('Use a finite count and a month spacing from 1 to 24.') from error
    if kind not in BUILDER_KINDS:
        raise ValueError('Choose Spread, Fly, Defly or Leg.')
    return dict(count=count, kind=kind, gap=int(spacing))


def builder_expression(cells):
    totals = {}
    for code, item in (cells or {}).items():
        cell = builder_cell(item['count'], item['kind'], item.get('gap', 1))
        start = (2000 + int(code[1:])) * 12 + MONTHS.index(code[0])
        for offset, weight in enumerate(BUILDER_KINDS[cell['kind']][1]):
            ordinal = start + offset * cell['gap']
            if ordinal >= 2100 * 12:
                raise ValueError('Contract legs must be before year 2100.')
            month = month_code(ordinal)
            totals[month] = totals.get(month, 0.) + cell['count'] * weight
    items = sorted(((code, weight) for code, weight in totals.items() if abs(weight) > 1e-10),
                   key=lambda pair: (int(pair[0][1:]), MONTHS.index(pair[0][0])))
    return ''.join(('-' if weight < 0 else '+' if index else '') +
                   (f'{abs(weight):g}*' if abs(weight) != 1 else '') + code
                   for index, (code, weight) in enumerate(items))


def cells_from_alert(alert):
    if alert.get('builder_cells'):
        cells = {code: builder_cell(item['count'], item['kind'], item.get('gap', 1))
                 for code, item in alert['builder_cells'].items()}
        if all(item['gap'] == 1 for item in cells.values()):
            return cells
    request = parse_structure(alert['text'])
    cells = {}
    kinds = {'MS': 'spread', 'MF': 'fly', 'DF': 'defly', 'OUT': 'leg'}
    for term in request.terms:
        code = month_code(term.anchor)
        if code in cells or term.kind not in kinds or term.gap != 1:
            # Old arbitrary expressions can always be represented as month legs.
            return {code: builder_cell(weight, 'leg', 1)
                    for (product, code), weight in request.exposures().items()}
        cells[code] = builder_cell(term.count, kinds[term.kind], term.gap)
    return cells


def make_alert(product, structure, target, direction, *, alert_id=None):
    if product not in PRODUCTS:
        raise ValueError('Choose a product.')
    raw = (structure or '').strip().upper()
    if not raw:
        raise ValueError('Enter a contract structure, for example Z26 1MS or Z26-F27.')
    try:
        parse_structure(raw)
        text = raw
    except ValueError:
        try:
            text = parse_structure(product + ' ' + raw).text
        except ValueError:
            text = full_structure(product, raw)
    text = canonical_structure(text)
    products = {term.product for term in parse_structure(text).terms}
    if products != {product}:
        raise ValueError('The structure must use the selected product. For CL minus CO choose CL-CO.')
    try:
        plan(text)
    except ValueError as error:
        raise ValueError('Use a spread, fly or another zero-net structure; the live manager does not subscribe outrights.') from error
    if isinstance(target, bool) or target is None:
        raise ValueError('Enter a finite target price.')
    try:
        target = float(target)
    except (ValueError, TypeError) as error:
        raise ValueError('Enter a finite target price.') from error
    if not isfinite(target):
        raise ValueError('Enter a finite target price.')
    if direction not in ('above', 'below'):
        raise ValueError('Choose Above or Below.')
    return dict(id=alert_id or uuid4().hex, product=product, structure=raw, text=text,
                target=target, direction=direction, basis='mid')


def evaluate_alert(alert, quote, *, now=None, last_quote=None):
    """Use the last complete midpoint until a fresh complete quote replaces it."""
    def priced(price, stamp, held=False):
        target = alert['target']
        margin = price - target if alert['direction'] == 'above' else target - price
        met = margin >= -1e-10
        distance = max(0., -margin) if not met else 0.
        ticks = distance / ALERT_TICK
        if met:
            level, color, label = 'met', '#35d99b', 'Target reached'
            if margin > 1e-10:
                better = f'{margin / ALERT_TICK:.2f}'.rstrip('0').rstrip('.')
                label = f'{better} ticks better' if better != '0' else '<0.01 ticks better'
        elif ticks <= 1 + 1e-8:
            level, color, label = 'near', '#35d99b', 'Within 1 tick'
        elif ticks <= 2 + 1e-8:
            level, color, label = 'approaching', '#f2be56', 'Approaching'
        else:
            level, color, label = 'far', '#ee6370', 'Watching'
        return dict(state='met' if met else 'watching', label=label,
                    price=price, distance=distance, ticks=ticks, level=level,
                    color=color, timestamp=stamp.isoformat(), held=held)

    def unavailable(message):
        result = dict(state='unavailable', label=message, price=None, distance=None,
                      ticks=None, level='unavailable', color='#788494')
        if last_quote:
            try:
                price = float(last_quote['price'])
                stamp = datetime.fromisoformat(str(last_quote['timestamp']).replace('Z', '+00:00'))
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                if isfinite(price) and price != -100:
                    return priced(price, stamp, held=True)
            except (KeyError, ValueError, TypeError, OverflowError):
                pass
        return result

    quote = quote or {}
    try:
        stamp = datetime.fromisoformat(str(quote['timestamp']).replace('Z', '+00:00'))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        age = ((now or datetime.now(timezone.utc)) - stamp).total_seconds()
        if not -5 <= age <= 120:
            return unavailable('Stale quote')
    except (KeyError, ValueError, TypeError, OverflowError):
        return unavailable(quote.get('message') or 'Waiting for live price')
    try:
        bid, ask = quote.get('bid'), quote.get('ask')
        bid = float(bid) if bid is not None else None
        ask = float(ask) if ask is not None else None
        for value in (bid, ask):
            if value is not None and (not isfinite(value) or value == -100):
                return unavailable('Invalid live quote')
        if bid is not None and ask is not None and bid > ask:
            return unavailable('Conflicting bid / ask')
        price = (bid / 2 + ask / 2) if bid is not None and ask is not None else None
        if price is None:
            return unavailable('Waiting for both sides')
        return priced(price, stamp)
    except (KeyError, ValueError, TypeError, OverflowError):
        return unavailable('Invalid live quote')


def format_price(value, product):
    if value is None:
        return '\u2014'
    minimum = 4 if product in ('HO', 'RB') else 3 if product == 'NG' else 2
    text = f'{value:.8f}'.rstrip('0')
    whole, fraction = text.split('.')
    return whole + '.' + fraction.ljust(minimum, '0')
