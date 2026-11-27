"""Validated structure links between local dashboards."""
from urllib.parse import parse_qs, urlencode

from .price_alerts import builder_expression, cells_from_alert, make_alert
from market_data.structure_parser import from_legacy, parse_structure
from market_data.config import LIVE_PRODUCTS


def structure_query(product, expression):
    return '?' + urlencode({'product': product, 'structure': expression})


def read_chart_link(search):
    """Accept chart structures, including outrights which cannot be alerts."""
    query = parse_qs((search or '').lstrip('?'))
    if 'product' not in query or 'structure' not in query:
        return None
    product, expression = query['product'][0].upper(), query['structure'][0]
    if product not in (*LIVE_PRODUCTS, 'CL-CO'):
        raise ValueError('Unsupported chart product')
    if not 1 <= len(expression) <= 2048:
        raise ValueError('Provide a structure of at most 2048 characters')
    try:
        request = parse_structure(expression)
    except ValueError:
        request = parse_structure(from_legacy(product, expression))
    if any(term.product != product for term in request.terms):
        raise ValueError('The structure must use the selected product')
    return {'product': product, 'expression': request.expression(product)}


def read_structure_link(search):
    query = parse_qs((search or '').lstrip('?'))
    if 'product' not in query or 'structure' not in query:
        return None
    product, expression = query['product'][0], query['structure'][0]
    alert = make_alert(product, expression, 0, 'above')
    expression = builder_expression(cells_from_alert(alert))
    return {'product': product, 'expression': expression,
            'alert': {**alert, 'structure': expression}}
