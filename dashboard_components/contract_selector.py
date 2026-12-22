"""Reusable month-strip selector: layout, editing, wheel controls and drag/drop."""

import json
from pathlib import Path

from dash import ALL, Input, Output, State, ctx, dcc, html, no_update
from flask import send_file

from analysis.expression import MONTH_NAMES, parse_expression
from .price_alerts import BUILDER_KINDS, builder_cell, builder_expression, cells_from_alert, contract_months


class ContractSelector:
    def __init__(self, prefix, *, product_id=None, ids=None, default_kind='spread', commit_on_close=False,
                 whole_counts=False):
        self.ids = {key: f'{prefix}-{suffix}' for key, suffix in {
            'product': 'product', 'state': 'builder', 'result': 'selection', 'load': 'builder-load',
            'selected': 'selected-month', 'move': 'month-move', 'months': 'months',
            'editor': 'month-editor', 'title': 'month-title', 'kind': 'builder-kind',
            'count': 'builder-count', 'close': 'close-month', 'clear': 'builder-clear',
            'error': 'builder-message', 'ack': 'selector-ack', 'month': 'month', 'month_clear': 'month-clear',
        }.items()}
        self.ids.update(ids or {})
        if product_id:
            self.ids['product'] = product_id
        self.default_kind = default_kind
        self.commit_on_close = commit_on_close
        self.whole_counts = whole_counts
        self.leg_kind = 'outright' if default_kind == 'outright' else 'leg'

    def cell(self, count, kind):
        cell = builder_cell(count, kind, 1)
        if self.whole_counts and not cell['count'].is_integer():
            raise ValueError('Count must be a whole number')
        return cell

    def layout(self):
        ids = self.ids
        return html.Div([
            dcc.Store(id=ids['state'], data={}), dcc.Store(id=ids['result']),
            dcc.Store(id=ids['selected']), dcc.Store(id=ids['move']),
            dcc.Store(id=ids['load']), dcc.Store(id=ids['ack']),
            html.Div(id=ids['months'], className='contract-months'),
            html.Div([
                html.Strong(id=ids['title']),
                html.Label(['Quantity', dcc.Input(id=ids['count'], type='number', value=1, step=1,
                                                  debounce=not self.commit_on_close)]),
                html.Label(['Structure', dcc.Dropdown([
                    {'label': 'Outright' if kind == 'leg' else label,
                     'value': self.leg_kind if kind == 'leg' else kind}
                    for kind, (label, _) in sorted(BUILDER_KINDS.items(), key=lambda p: ['leg', 'spread', 'fly', 'defly'].index(p[0]))
                ], self.default_kind, id=ids['kind'], clearable=False, searchable=False)]),
                html.Button('\u00d7', id=ids['close'], n_clicks=0, className='contract-close',
                            **{'aria-label': 'Close month editor'}),
            ], id=ids['editor'], className='contract-month-editor', style={'display': 'none'}),
            html.Div([
                html.Span('Click to edit; scroll quantity or structure. Drag a populated month to move it.'),
                html.Button('Clear selection', id=ids['clear'], n_clicks=0),
            ], className='contract-help'),
            html.Div(id=ids['error'], className='contract-error', role='alert'),
        ], className='contract-selector', **{'data-contract-selector': json.dumps(ids)})

    def month_bar(self, months, cells, selected):
        ids = self.ids
        seac = ids['month'] == 'seac-month'
        return [html.Div([
            html.Button(f'{code} ({MONTH_NAMES[code[0]]})',
                        id={'type': ids['month_clear'], 'code': code}, n_clicks=0,
                        className='contract-month-label ' + ('seac-month-label' if seac else 'month-code'),
                        title=f'Clear {code}'),
            html.Button(f"{cells[code]['count']:g} {('Outright' if cells[code]['kind'] == 'leg' else BUILDER_KINDS[cells[code]['kind']][0])}" if code in cells else '0',
                        id={'type': ids['month'], 'code': code}, n_clicks=0,
                        className='contract-month-value ' + ('seac-month-value' if seac else 'month-value'),
                        draggable='true' if code in cells else 'false',
                        **{'aria-label': f'Select {code}', 'aria-pressed': code == selected}),
        ], className='contract-month-cell ' + ('seac-month-cell' if seac else 'month-cell') +
           (' populated' if code in cells else '') + (' selected' if code == selected else '')) for code in months]

    def change(self, product, kind, count, state, trigger, *, load=None, move=None):
        """Pure state transition, shared by all dashboard instances."""
        ids = self.ids
        state = state or {}
        same = state.get('product') == product
        cells = dict(state.get('cells') or {}) if same else {}
        selected = state.get('selected') if same else None
        canonical_kind = 'leg' if kind == 'outright' else kind
        if trigger == ids['load'] and load:
            if load.get('alert'):
                cells = cells_from_alert(load['alert'])
            elif load.get('expression'):
                cells = {code: builder_cell(weight, 'leg', 1) for weight, code in parse_expression(load['expression'])}
            else:
                cells = {}  # Saving/cancelling an alert sends a load token to reset the form.
            selected = next(iter(cells), None) if load.get('open_editor', not self.commit_on_close) else None
            if selected:
                kind, count = cells[selected]['kind'], cells[selected]['count']
        elif trigger == ids['product']:
            cells, selected = {}, None
            kind, count = self.default_kind, 1
        else:
            clearing = isinstance(trigger, dict) and trigger['type'] == ids['month_clear']
            if selected and self.commit_on_close and trigger not in (ids['kind'], ids['count'], ids['clear']) and not (clearing and trigger['code'] == selected):
                item = self.cell(count, canonical_kind)
                if item['count']:
                    cells[selected] = item
                else:
                    cells.pop(selected, None)
            if trigger == ids['clear']:
                cells, selected = {}, None
            elif trigger == ids['move']:
                source, target = move['source'], move['target']
                months = contract_months(product, cells)
                if source not in cells or target not in months or source == target:
                    raise ValueError('Drag a populated month onto another displayed month.')
                cells[target] = dict(cells.pop(source))
                selected = None
            elif isinstance(trigger, dict):
                code = trigger['code']
                if code not in contract_months(product, cells):
                    raise ValueError('Choose a displayed contract month.')
                if clearing:
                    cells.pop(code, None)
                    if selected == code:
                        selected = None
                else:
                    selected = code
                    item = cells.get(code, builder_cell(0 if self.commit_on_close else 1, canonical_kind, 1))
                    kind, count = item['kind'], item['count']
                    if item['count']:
                        cells[code] = item
            elif trigger == ids['close']:
                selected = None
            elif trigger in (ids['kind'], ids['count']) and selected and not self.commit_on_close:
                item = self.cell(count, canonical_kind)
                if item['count']:
                    cells[selected] = item
                else:
                    cells.pop(selected, None)
        if kind == 'leg':
            kind = self.leg_kind
        months = contract_months(product, cells)
        result = {'product': product, 'cells': cells, 'expression': builder_expression(cells), 'months': months}
        return {'product': product, 'cells': cells, 'selected': selected}, result, kind, count

    def register(self, app):
        ids = self.ids
        if 'contract_selector_assets' not in app.server.view_functions:
            @app.server.get('/contract-selector-assets/<name>', endpoint='contract_selector_assets')
            def asset(name):
                if name not in ('selector.js', 'selector.css'):
                    return 'Not found', 404
                return send_file(Path(__file__).parent / 'contract_selector_assets' / name)
            app.config.external_scripts.append('/contract-selector-assets/selector.js')
            app.config.external_stylesheets.append('/contract-selector-assets/selector.css')

        app.clientside_callback(
            """function(kind, state) {
                const control = document.getElementById(%s);
                const root = control && control.closest('[data-contract-selector]');
                if (root) { root.dataset.currentKind = kind; root.dataset.legKind = %s; }
                return window.dash_clientside.no_update;
            }""" % (json.dumps(ids['kind']), json.dumps(self.leg_kind)),
            Output(ids['ack'], 'data'), Input(ids['kind'], 'value'), Input(ids['state'], 'data'),
        )

        @app.callback(
            Output(ids['state'], 'data'), Output(ids['result'], 'data'), Output(ids['selected'], 'data'),
            Output(ids['months'], 'children'), Output(ids['kind'], 'value'), Output(ids['count'], 'value'),
            Output(ids['error'], 'children'), Output(ids['editor'], 'style'), Output(ids['title'], 'children'),
            Input(ids['product'], 'value'), Input(ids['kind'], 'value'), Input(ids['count'], 'value'),
            Input(ids['clear'], 'n_clicks'), Input(ids['load'], 'data'), Input(ids['move'], 'data'),
            Input({'type': ids['month'], 'code': ALL}, 'n_clicks'),
            Input({'type': ids['month_clear'], 'code': ALL}, 'n_clicks'), Input(ids['close'], 'n_clicks'),
            State(ids['state'], 'data'), State(ids['result'], 'data'),
        )
        def edit(product, kind, count, clear, load, move, clicks, clears, close, state, previous):
            trigger = ctx.triggered_id
            if isinstance(trigger, dict) and not ctx.triggered[0].get('value'):
                return (no_update,) * 9
            if ids['load'] + '.data' in ctx.triggered_prop_ids and load:
                trigger = ids['load']
            try:
                updated, result, kind, count = self.change(product, kind, count, state, trigger, load=load, move=move)
            except (ValueError, TypeError, KeyError, OSError) as error:
                # Clear consumers on invalid drafts so they cannot plot/save a different expression.
                return no_update, {'product': product, 'cells': {}, 'expression': '', 'months': []}, no_update, no_update, no_update, no_update, str(error), no_update, no_update
            selected = updated['selected']
            message = 'These selections cancel out. Adjust the counts.' if updated['cells'] and not result['expression'] else ''
            controls = (no_update, no_update) if trigger in (ids['kind'], ids['count']) else (kind, count)
            return (updated if updated != state else no_update, result if result != previous else no_update,
                    selected, self.month_bar(result['months'], updated['cells'], selected)
                    if updated != state or previous is None else no_update, *controls, message,
                    {'display': 'flex' if selected else 'none'}, selected or '')

