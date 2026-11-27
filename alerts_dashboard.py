"""Simple live-price alerts. Run locally on http://127.0.0.1:8061."""

import argparse
import atexit
from datetime import datetime
from math import isfinite
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from dash import ALL, Dash, Input, Output, Patch, State, ctx, dcc, html, no_update, set_props
from requests import RequestException
from flask import jsonify, request, send_file
from analysis.expression import MONTH_NAMES

from dashboard_components.price_alerts import (BUILDER_KINDS, PRODUCTS, builder_cell, builder_expression,
                                              cells_from_alert, contract_months, evaluate_alert, format_price, make_alert,
                                              readable_structure, select_alerts, upsert_alert)
from market_data.workflow_client import WorkflowLiveClient
from dashboard_components.dashboard_links import read_structure_link, structure_query
from dashboard_components.alert_audio import NativeAlertSound
from dashboard_components.alert_backend import AlertBackend


app = Dash(__name__, assets_folder='alerts_dashboard_assets', title='Price alerts', update_title=None)
native_alert_sound = NativeAlertSound()
backend = AlertBackend(Path(__file__).parent / 'data' / 'price_alerts.sqlite3',
                       lambda: WorkflowLiveClient('price-alerts-backend'), native_alert_sound)
atexit.register(backend.stop)


def backend_view(state=None):
    state = state or backend.snapshot()
    return {key: state[key] for key in ('alerts', 'results', 'sound_enabled', 'checked_at',
                                        'last_alarm', 'error', 'revision') if key in state} | {
        'running': backend.running, 'audio_available': backend.player.available}


@app.server.get('/api/alerts')
def alert_backend_state():
    backend.start()
    return jsonify(backend_view())


@app.server.post('/api/alerts/import')
def import_browser_alerts():
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(backend_view(backend.import_browser(data.get('client_id'), data.get('alerts'), data.get('last_quotes'))))
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        return jsonify(error=str(error)), 400


@app.server.post('/api/alerts/sound')
def set_backend_sound():
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(backend_view(backend.sound(data.get('enabled'))))
    except (ValueError, TypeError, AttributeError) as error:
        return jsonify(error=str(error)), 400


@app.server.route('/alert-sound', methods=['GET', 'POST'])
def play_alert_sound():
    if request.method == 'GET':
        return jsonify(available=native_alert_sound.available)
    if not native_alert_sound.available:
        return jsonify(error='Windows audio unavailable'), 503
    data = request.get_json(silent=True)
    try:
        native_alert_sound.play(data.get('bells') if isinstance(data, dict) else None)
    except ValueError as error:
        return jsonify(error=str(error)), 400
    except RuntimeError as error:
        return jsonify(error=str(error)), 503
    return jsonify(ok=True)


@app.server.get('/alert-bridge')
def alert_bridge():
    return send_file(Path(__file__).parent / 'alerts_dashboard_assets' / 'alert_bridge.html')


@app.server.post('/alert-bridge/validate')
def validate_bridge_alert():
    data = request.get_json(silent=True) or {}
    try:
        if not isinstance(data, dict) or not isinstance(data.get('id'), str) or len(data['id']) != 32:
            raise ValueError('Invalid alert request. Reopen Add alert and try again.')
        alert = make_alert(data.get('product'), data.get('structure'), data.get('target'),
                           data.get('direction'), alert_id=data['id'])
        return jsonify(alert={**alert, 'muted': False})
    except (ValueError, TypeError, KeyError) as error:
        return jsonify(error=str(error)), 400


def field(label, control, class_name=''):
    return html.Label([html.Span(label, className='field-label'), control], className='field ' + class_name)


@app.server.post('/alert-bridge/upsert')
def upsert_bridge_alert():
    data = request.get_json(silent=True) or {}
    try:
        if not isinstance(data, dict):
            raise ValueError('Provide an alert.')
        draft = data['alert']
        if not isinstance(draft.get('id'), str) or len(draft['id']) != 32:
            raise ValueError('Invalid alert request.')
        alert = {**make_alert(draft['product'], draft['structure'], draft['target'],
                              draft['direction'], alert_id=draft['id']), 'muted': False}
        backend.start()
        state, updated = backend.upsert(alert)
        return jsonify(alerts=state['alerts'], updated=updated)
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        return jsonify(error=str(error)), 400


def layout():
    return html.Main([
        dcc.Location(id='alerts-url', refresh=False),
        dcc.Store(id='alerts-saved', storage_type='local', data=[]),
        dcc.Store(id='alerts-backend-state'),
        dcc.Store(id='alerts-editing'),
        dcc.Store(id='alerts-builder', data={'product': 'CL', 'cells': {}, 'selected': None}),
        dcc.Store(id='alerts-builder-load'),
        dcc.Store(id='alerts-wheel-kind'),
        dcc.Store(id='alerts-target-focus'),
        dcc.Store(id='alerts-display-order', storage_type='session', data=[]),
        dcc.Store(id='alerts-approved-target'),
        dcc.Store(id='alerts-target-drafts', data={}),
        dcc.Store(id='alerts-edit-reference'),
        dcc.Input(id='alerts-structure', value='', type='text', readOnly=True, style={'display': 'none'}),
        dcc.Interval(id='alerts-tick', interval=3_000),
        html.Section([
            html.Div([
                field('Product', dcc.Dropdown(PRODUCTS, 'CL', id='alerts-product', clearable=False, searchable=False)),
                field('Target price', dcc.Input(id='alerts-target', type='text', inputMode='decimal',
                                              placeholder='0.00', debounce=True, className='price-control')),
                field('Condition', dcc.Dropdown([{'label': 'At / above \u2265', 'value': 'above'},
                                               {'label': 'At / below \u2264', 'value': 'below'}], 'above', id='alerts-direction', clearable=False, searchable=False)),
                html.Button('+ Add alert', id='alerts-save', n_clicks=0, className='primary-button', disabled=True),
                html.Button('Cancel edit', id='alerts-cancel', n_clicks=0, className='text-button', style={'display': 'none'}),
            ], className='alert-form compact-controls'),
            html.Div(id='alerts-months', className='month-strip'),
            html.Div([
                html.Div([html.Strong(id='alerts-month-title'), html.Button('\u00d7', id='alerts-close-month',
                         n_clicks=0, className='delete-button', **{'aria-label': 'Close month editor'})], className='month-editor-heading'),
                field('Quantity', dcc.Input(id='alerts-builder-count', type='number', value=1, step=1, debounce=True)),
                field('Structure', dcc.Dropdown([{'label': label, 'value': kind} for kind, (label, _) in BUILDER_KINDS.items()],
                                              'spread', id='alerts-builder-kind', clearable=False, searchable=False)),
            ], id='alerts-month-editor', className='month-editor', style={'display': 'none'}),
            html.Div([html.Span('Click a month. Scroll over quantity or structure to change it.', className='selection-help'),
                      html.Code(id='alerts-expression'),
                      html.Button('Clear selection', id='alerts-builder-clear', n_clicks=0, className='text-button')], className='selection-preview'),
            html.Div(id='alerts-builder-message', className='form-message', role='alert'),
            html.Div(id='alerts-form-message', role='alert', className='form-message'),
        ], className='form-panel'),
        html.Section([
            html.Div([html.H2('Your alerts'), html.Div([
                html.Button('Sound on', id='alerts-sound', className='text-button',
                            title='Mute alert sounds', **{'aria-pressed': 'true'}),
                html.Div(id='alerts-summary', className='summary'),
            ], className='watchlist-controls')], className='section-heading'),
            html.Div([
                dcc.Input(id='alerts-search', type='search', placeholder='Search symbol, month or structure…',
                          debounce=.25),
                html.Button('Sort closest to target', id='alerts-sort', n_clicks=0, className='text-button'),
            ], className='alert-list-controls'),
            html.Div(id='alerts-feed-status', className='feed-status', role='status'),
            html.Div(id='alerts-list', **{'aria-live': 'polite'}),
        ], className='watchlist'),
        html.Footer('Midpoint only \u00b7 1 tick = 0.01 \u00b7 Green \u22641 tick / yellow \u22642 / red >2 \u00b7 '
                    'Blink = at target or better \u00b7 Scroll prices to adjust by 0.01'),
    ], className='alerts-app')


app.layout = layout


app.clientside_callback(
    """async function() {
        try { return await window.alertBackendClient.poll(); }
        catch(error) { return {loading_error:error.message}; }
    }""", Output('alerts-backend-state', 'data'), Input('alerts-tick', 'n_intervals'))


app.clientside_callback(
    """function(saved, editing) {
        window.alertEditOriginal=(saved || []).find(row=>row.id===editing) || null;
        return editing;
    }""", Output('alerts-edit-reference', 'data'), Input('alerts-saved', 'data'), Input('alerts-editing', 'data'))


app.clientside_callback(
    """function(values, saved, ids, drafts) {
        const skip=window.dash_clientside.no_update;
        const next={...(drafts || {})};
        const fromSaved=window.dash_clientside.callback_context.triggered.some(item=>item.prop_id==='alerts-saved.data');
        const liveIds=new Set((saved || []).map(row=>row.id));
        for (const key of Object.keys(next)) if (!liveIds.has(key)) delete next[key];
        for (let i=0; i<(ids || []).length; i++) {
            const row=(saved || []).find(item=>item.id===ids[i].id);
            if (!row) continue;
            const raw=values[i], value=Number(raw);
            const different=raw!==null && String(raw).trim()!=='' && Number.isFinite(value) && value!==row.target;
            if (!different && value===row.target && String(raw).trim()!=='') delete next[row.id];
            else if (!fromSaved) next[row.id]=raw;
            const draft=next[row.id];
            const canApply=draft!==undefined && draft!==null && String(draft).trim()!=='' &&
                Number.isFinite(Number(draft)) && Number(draft)!==row.target;
            window.dash_clientside.set_props({type:'alert-target-apply',id:row.id},{disabled:!canApply});
        }
        return JSON.stringify(next)===JSON.stringify(drafts || {}) ? skip : next;
    }""", Output('alerts-target-drafts', 'data'),
    Input({'type': 'alert-target', 'id': ALL}, 'value'), Input('alerts-saved', 'data'),
    State({'type': 'alert-target', 'id': ALL}, 'id'), State('alerts-target-drafts', 'data'))


app.clientside_callback(
    """function(clicks, saved, ids, drafts) {
        const skip=window.dash_clientside.no_update;
        const triggered=window.dash_clientside.callback_context.triggered;
        if (!triggered.length) return skip;
        let trigger;
        try { trigger=JSON.parse(triggered[0].prop_id.split('.')[0]); } catch (_) { return skip; }
        const index=(ids || []).findIndex(item=>item.id===trigger.id);
        if (index<0 || !clicks[index]) return skip;
        const row=(saved || []).find(item=>item.id===trigger.id);
        if (!row) return skip;
        const raw=(drafts || {})[row.id], value=Number(raw);
        if (raw===undefined || raw===null || String(raw).trim()==='' || !Number.isFinite(value) || value===row.target) return skip;
        if (!window.confirm('Change target for '+row.product+' '+row.structure+
            ' from '+row.target+' to '+value+'?')) {
            window.dash_clientside.set_props({type:'alert-target',id:row.id},{value:String(row.target)});
            return skip;
        }
        return {id:row.id,target:value,previous:row.target,text:row.text,
            direction:row.direction,token:Date.now()};
    }""", Output('alerts-approved-target', 'data'),
    Input({'type': 'alert-target-apply', 'id': ALL}, 'n_clicks'), State('alerts-saved', 'data'),
    State({'type': 'alert-target-apply', 'id': ALL}, 'id'), State('alerts-target-drafts', 'data'),
    prevent_initial_call=True)


@app.callback(Output('alerts-product', 'value', allow_duplicate=True),
              Output('alerts-builder-load', 'data', allow_duplicate=True),
              Input('alerts-url', 'search'), prevent_initial_call='initial_duplicate')
def load_structure_link(search):
    try:
        linked = read_structure_link(search)
    except (ValueError, TypeError, KeyError):
        return no_update, no_update
    if not linked:
        return no_update, no_update
    return linked['product'], {'alert': linked['alert'], 'token': uuid4().hex, 'open_editor': False}


@app.callback(Output('alerts-saved', 'data', allow_duplicate=True),
              Input({'type': 'alert-mute', 'id': ALL}, 'n_clicks'),
              State('alerts-saved', 'data'), State({'type': 'alert-mute', 'id': ALL}, 'id'),
              prevent_initial_call=True)
def toggle_alert_mute_backend(clicks, saved, ids=None):
    return toggle_alert_mute(clicks, saved, ids, persist=True)


def toggle_alert_mute(clicks, saved, ids=None, persist=False):
    trigger = ctx.triggered_id
    if not isinstance(trigger, dict) or not ctx.triggered[0].get('value'):
        return no_update
    count = next((value for item, value in zip(ids or [], clicks or []) if item['id'] == trigger['id']),
                 ctx.triggered[0].get('value') if ids is None else 0)
    if not isinstance(count, (int, float)) or count <= 0:
        return no_update
    if persist:
        return backend.mute(trigger['id'])['alerts']
    return [{**row, 'muted': not row.get('muted', False)} if row['id'] == trigger['id'] else row
            for row in (saved or [])]


app.clientside_callback(
    """function(kind, builder) {
        window.alertMonthStructure = kind;
        if (window.positionAlertMonthEditor) requestAnimationFrame(window.positionAlertMonthEditor);
        return kind;
    }""",
    Output('alerts-wheel-kind', 'data'), Input('alerts-builder-kind', 'value'), Input('alerts-builder', 'data'))


def month_bar(months, cells, selected):
    result = []
    for code in months:
        item = cells.get(code)
        value = f"{item['count']:g} {BUILDER_KINDS[item['kind']][0]}" if item else '0'
        result.append(html.Div([
            html.Button(f'{code} ({MONTH_NAMES[code[0]]})', id={'type': 'alert-month-clear', 'code': code}, n_clicks=0,
                        className='month-code', title='Clear ' + code),
            html.Button(value, id={'type': 'alert-month', 'code': code}, n_clicks=0,
                        className='month-value', **{'aria-label': 'Select ' + code, 'aria-pressed': code == selected}),
        ], className='month-cell' + (' populated' if item else '') + (' selected' if code == selected else '')))
    return result


@app.callback(Output('alerts-builder', 'data'), Output('alerts-months', 'children'),
              Output('alerts-expression', 'children'), Output('alerts-structure', 'value'),
              Output('alerts-builder-kind', 'value'), Output('alerts-builder-count', 'value'),
              Output('alerts-builder-message', 'children'), Output('alerts-month-editor', 'style'),
              Output('alerts-month-title', 'children'),
              Input('alerts-product', 'value'), Input('alerts-builder-kind', 'value'),
              Input('alerts-builder-count', 'value'),
              Input('alerts-builder-clear', 'n_clicks'), Input('alerts-builder-load', 'data'),
              Input({'type': 'alert-month', 'code': ALL}, 'n_clicks'),
              Input({'type': 'alert-month-clear', 'code': ALL}, 'n_clicks'),
              Input('alerts-close-month', 'n_clicks'),
              State('alerts-builder', 'data'))
def update_builder(product, kind, count, clear, load, clicks, clears, close, state):
    trigger = ctx.triggered_id
    state = state or {}
    cells = dict(state.get('cells') or {}) if state.get('product') == product else {}
    selected = state.get('selected') if state.get('product') == product else None
    message = ''
    try:
        if 'alerts-builder-load.data' in ctx.triggered_prop_ids:
            cells = cells_from_alert(load['alert']) if load and load.get('alert') else {}
            selected = next(iter(cells), None)
            if selected:
                item = cells[selected]
                kind, count = item['kind'], item['count']
            if load and load.get('open_editor') is False:
                selected = None
        elif trigger == 'alerts-product':
            cells, selected = {}, None
        elif isinstance(trigger, dict):
            if not ctx.triggered[0].get('value'):
                return (no_update,) * 9
            code = trigger['code']
            if code not in contract_months(product, cells):
                raise ValueError('Choose a displayed contract month.')
            if trigger['type'] == 'alert-month-clear':
                cells.pop(code, None)
                if selected == code:
                    selected = None
            else:
                selected = code
                if code in cells:
                    item = cells[code]
                    kind, count = item['kind'], item['count']
                else:
                    # A new month always starts with one unit; changing its kind
                    # or quantity happens in the cell's popup.
                    count = 1
                    item = builder_cell(count, kind, 1)
                    if item['count']:
                        cells[code] = item
        elif trigger == 'alerts-builder-clear':
            cells, selected = {}, None
        elif trigger == 'alerts-close-month':
            selected = None
        elif trigger in ('alerts-builder-kind', 'alerts-builder-count') and selected:
            item = builder_cell(count, kind, 1)
            if item['count']:
                cells[selected] = item
            else:
                cells.pop(selected, None)
        expression = builder_expression(cells)
        if cells and not expression:
            message = 'These selections cancel out. Adjust the counts.'
        months = contract_months(product, cells)
    except (ValueError, TypeError, KeyError, OSError) as error:
        return (no_update, no_update, no_update, '', no_update, no_update, str(error), no_update, no_update)
    return (dict(product=product, cells=cells, selected=selected), month_bar(months, cells, selected),
            expression or 'No contract selected', expression, kind, count, message,
            {'display': 'flex' if selected else 'none'}, selected or '')


@app.callback(
    Output('alerts-saved', 'data'), Output('alerts-form-message', 'children'),
    Output('alerts-editing', 'data'), Output('alerts-product', 'value'),
    Output('alerts-builder-load', 'data'), Output('alerts-target', 'value'),
    Output('alerts-direction', 'value'),
    Output('alerts-save', 'children'), Output('alerts-cancel', 'style'),
    Input('alerts-save', 'n_clicks'), Input('alerts-cancel', 'n_clicks'),
    Input({'type': 'alert-delete', 'id': ALL}, 'n_clicks'),
    Input({'type': 'alert-edit', 'id': ALL}, 'n_clicks'),
    Input('alerts-approved-target', 'data'),
    State('alerts-saved', 'data'), State('alerts-editing', 'data'),
    State('alerts-product', 'value'), State('alerts-structure', 'value'), State('alerts-target', 'value'),
    State('alerts-direction', 'value'), State('alerts-builder', 'data'),
    State({'type': 'alert-target', 'id': ALL}, 'id'), prevent_initial_call=True)
def manage_alerts_backend(save, cancel, deletes, edits, target_values, saved, editing, product, structure, target, direction, builder=None, target_ids=None):
    return manage_alerts(save, cancel, deletes, edits, target_values, saved, editing, product, structure,
                         target, direction, builder, target_ids, persist=True)


def manage_alerts(save, cancel, deletes, edits, target_values, saved, editing, product, structure, target, direction, builder=None, target_ids=None, persist=False):
    trigger = ctx.triggered_id
    if not ctx.triggered:
        return (no_update,) * 9
    saved = saved if isinstance(saved, list) else []
    if persist:
        saved = backend.snapshot()['alerts']
    if trigger == 'alerts-approved-target':
        if not isinstance(target_values, dict):
            return (no_update,) * 9
        key = target_values.get('id')
        row = next((row for row in saved if row['id'] == key), None)
        if not row:
            return (no_update,) * 9
        if (row['target'], row['text'], row['direction']) != (target_values.get('previous'), target_values.get('text'), target_values.get('direction')):
            set_props({'type': 'alert-target', 'id': key}, {'value': format_price(row['target'], row['product'])})
            return (no_update,) * 9
        try:
            checked = make_alert(row['product'], row['structure'], target_values.get('target'), row['direction'], alert_id=key)
        except (ValueError, TypeError):
            return (no_update,) * 9
        if checked['target'] == row['target'] and row.get('basis') == 'mid':
            return (no_update,) * 9
        if persist:
            state, changed = backend.change_target(target_values)
            if not changed:
                return (no_update,) * 9
            saved = state['alerts']
        else:
            saved = [{**item, 'target': checked['target'], 'basis': 'mid'} if item['id'] == key else item for item in saved]
        return (saved, '', no_update, no_update, no_update,
                checked['target'] if editing == key else no_update, no_update, no_update, no_update)
    if not ctx.triggered[0].get('value'):
        return (no_update,) * 9
    if isinstance(trigger, dict):
        if trigger.get('type') not in ('alert-edit', 'alert-delete'):
            return (no_update,) * 9
        key = trigger['id']
        if trigger['type'] == 'alert-edit':
            row = next((row for row in saved if row['id'] == key), None)
            if row:
                return (no_update, '', key, row['product'], {'alert': row, 'token': uuid4().hex}, row['target'],
                        row['direction'], 'Save changes', {'display': 'inline-block'})
            return (no_update,) * 9
        saved = backend.delete(key)['alerts'] if persist else [row for row in saved if row['id'] != key]
        if editing != key:
            return (saved, '', *([no_update] * 7))
    elif trigger == 'alerts-save':
        try:
            if not structure:
                raise ValueError('Select at least one month in the contract bar.')
            row = make_alert(product, structure, target, direction, alert_id=editing)
            row['muted'] = next((item.get('muted', False) for item in saved if item['id'] == editing), False)
            if builder and builder.get('product') == product:
                row['builder_cells'] = builder.get('cells', {})
            if persist:
                state, _ = backend.upsert(row, editing=editing)
                saved = state['alerts']
            else:
                saved, _ = upsert_alert(saved, row, editing=editing)
        except (ValueError, TypeError) as error:
            return (no_update, str(error), *([no_update] * 7))
    return saved, '', None, product, {'token': uuid4().hex}, None, 'above', '+ Add alert', {'display': 'none'}


def alert_card(alert, result, drafts=None):
    product, key = alert['product'], alert['id']
    met = result['state'] == 'met'
    direction = '\u2265' if alert['direction'] == 'above' else '\u2264'
    chart_url = 'http://127.0.0.1:8057/' + structure_query(product, alert['structure'])
    muted = alert.get('muted', False)
    draft = (drafts or {}).get(key, format_price(alert['target'], product))
    try:
        changed = bool(str(draft).strip()) and isfinite(float(draft)) and float(draft) != alert['target']
    except (ValueError, TypeError):
        changed = False
    return html.Article([
        html.Div([html.A([html.Span(product, className='product-tag'), html.Strong(alert['structure']),
                         html.Small(readable_structure(alert), className='structure-description')],
                         href=chart_url, target='seac-chart', className='contract-link',
                         title='Open and plot on 8057', **{'data-dashboard-port': '8057'}),
                  html.Small('MIDPOINT', className='basis-tag')], className='contract-cell',
                 id={'type': 'alert-contract', 'id': key}),
        html.Div([html.Small('TARGET', title='Scroll to adjust by 0.01'),
                  html.Div([html.Span(direction), dcc.Input(id={'type': 'alert-target', 'id': key},
                           value=draft, type='text', inputMode='decimal',
                           debounce=False, className='price-control row-target',
                           name='Target for ' + alert['text']),
                           html.Button('Apply', id={'type': 'alert-target-apply', 'id': key}, n_clicks=0,
                                       disabled=not changed, className='target-apply',
                                       title='Confirm this target change', **{'aria-label': 'Apply target for ' + alert['text']})],
                           className='target-control')], className='number-cell'),
        html.Div([html.Small('LIVE MIDPOINT'),
                  html.Strong(format_price(result['price'], product)),
                  html.Span(result['label'] if result['ticks'] is None or met else f"{result['ticks']:.1f} ticks away")],
                 id={'type': 'alert-signal', 'id': key},
                 **{'data-alert-ticks': result['ticks'] if result['ticks'] is not None else ''},
                 **{'data-alert-muted': str(bool(muted)).lower()},
                 className='signal-box' + (' blinking' if met else ''), style={'backgroundColor': result['color']}),
        html.Div([html.Button('Unmute' if muted else 'Mute', id={'type': 'alert-mute', 'id': key}, n_clicks=0,
                              className='text-button', title='Unmute sound' if muted else 'Mute sound',
                              **{'aria-label': ('Unmute ' if muted else 'Mute ') + alert['text'], 'aria-pressed': str(bool(muted)).lower()}),
                  html.Button('Edit', id={'type': 'alert-edit', 'id': key}, n_clicks=0, className='text-button',
                              **{'aria-label': 'Edit ' + alert['text']}),
                  html.Button('\u00d7', id={'type': 'alert-delete', 'id': key}, n_clicks=0, className='delete-button',
                              **{'aria-label': 'Delete ' + alert['text']})], className='row-actions',
                 id={'type': 'alert-actions', 'id': key}),
    ], id={'type': 'alert-card', 'id': key}, className='alert-card ' + result['state'], style={'--signal': result['color']})


@app.callback(Output('alerts-list', 'children'), Output('alerts-summary', 'children'),
              Output('alerts-feed-status', 'children'), Input('alerts-backend-state', 'data'),
              Input('alerts-search', 'value'), Input('alerts-sort', 'n_clicks'),
              State('alerts-list', 'children'), State('alerts-target-focus', 'data'),
              State('alerts-display-order', 'data'), State('alerts-target-drafts', 'data'))
def render_alerts(state, search, sort, previous, focused, display_order, drafts):
    if not state or state.get('loading_error'):
        return no_update, no_update, (state or {}).get('loading_error', 'Loading backend alerts...')
    set_props('alerts-save', {'disabled': False})
    set_props('alerts-sound', {'children': 'Sound on' if state['sound_enabled'] else 'Sound off',
                              'aria-pressed': str(state['sound_enabled']).lower()})
    requested_sort = 'closest' if ctx.triggered_id == 'alerts-sort' else 'added'
    return refresh_alerts(state['alerts'], 0, previous, focused, search, requested_sort, update_audio=True,
                          display_order=display_order, drafts=drafts, backend_state=state)


def refresh_alerts(saved, tick, previous=None, focused=None, search='', sort='added', update_audio=False, last_quotes=None, display_order=None, drafts=None, backend_state=None):
    if not saved:
        return (html.Div([html.Div('\u25ce', className='empty-symbol'), html.H3('Keep your levels in sight'),
                          html.P('Add your first alert above. We\u2019ll watch the live price from here.')], className='empty-state'),
                '0 alerts', 'Waiting for your first contract')
    valid, errors = [], []
    for item in saved[:64] if isinstance(saved, list) else []:
        try:
            valid.append({**make_alert(item['product'], item['structure'], item['target'],
                                      item['direction'], alert_id=item['id']), 'muted': item.get('muted', False) is True,
                          'builder_cells': item.get('builder_cells')})
        except (KeyError, ValueError, TypeError) as error:
            errors.append(html.Div('Saved alert could not be read: ' + str(error), className='form-message'))
    quotes, feed_error = {}, None
    if valid and backend_state is None:
        texts = list(dict.fromkeys(row['text'] for row in valid))
        try:
            client = WorkflowLiveClient('price-alerts')
            client.replace(texts)
            rows = client.client.live_many(texts)
            quotes = {text: {**(row.get('data') or {}), 'message': row.get('message')}
                      for text, row in zip(texts, rows)}
        except (RequestException, ValueError, OSError, RuntimeError) as error:
            feed_error = 'Live manager unavailable. Start market_data.live_server on port 8071.'
    last_quotes = dict(last_quotes) if isinstance(last_quotes, dict) else {}
    last_quotes = {text: value for text, value in last_quotes.items() if text in {alert['text'] for alert in valid}}
    evaluated, reached, available = [], 0, 0
    for alert in valid:
        result = (backend_state.get('results', {}).get(alert['id']) or
                  dict(state='unavailable', label='Waiting for backend quote', price=None,
                       distance=None, ticks=None, level='unavailable', color='#788494')) if backend_state is not None else \
            evaluate_alert(alert, quotes.get(alert['text']), last_quote=last_quotes.get(alert['text']))
        reached += result['state'] == 'met'
        available += result['state'] != 'unavailable'
        if result['state'] != 'unavailable' and not result.get('held'):
            last_quotes[alert['text']] = {'price': result['price'], 'timestamp': result['timestamp']}
        evaluated.append((alert, result))
    if sort == 'closest':
        ordered = select_alerts(evaluated, sort='closest')
    else:
        rank = {key: index for index, key in enumerate(display_order or [])}
        ordered = sorted(evaluated, key=lambda pair: rank.get(pair[0]['id'], len(rank)))
    if update_audio:
        set_props('alerts-display-order', {'data': [alert['id'] for alert, _ in ordered]})
    displayed = select_alerts(ordered, search)
    if sort != 'closest' and focused and isinstance(previous, list):
        order = [item.get('props', {}).get('id', {}).get('id') for item in previous]
        by_id = {alert['id']: (alert, result) for alert, result in displayed}
        if set(order) == set(by_id):
            displayed = [by_id[key] for key in order]
    cards = [alert_card(alert, result, drafts) for alert, result in displayed]
    summary = f'{len(valid)} alerts · {reached} reached'
    if search:
        summary = f'{len(displayed)} of {len(valid)} alerts · {reached} reached'
    if backend_state is not None:
        checked = backend_state.get('checked_at')
        checked = datetime.fromisoformat(checked).astimezone(ZoneInfo('Europe/London')).strftime('%H:%M:%S') if checked else 'starting'
        status = f"Backend monitoring {len(valid)} alerts | Last checked {checked}"
        if backend_state.get('error'):
            status += ' | ' + backend_state['error']
    else:
        status = feed_error or f"Live quotes {available}/{len(valid)}"
    output = [*errors, *cards]
    if not output:
        output = html.Div('No alerts match your search.', className='empty-state')
    if cards and not errors and isinstance(previous, list) and [item.get('props', {}).get('id') for item in previous] == [card.id for card in cards]:
        # Keep price inputs mounted and preserve uncommitted typing while live
        # indicators continue updating. Only replace the signal and its colour.
        if focused and any(alert['id'] == focused for alert, _ in displayed):
            # Update the signal directly so live/stale status keeps changing
            # without rerendering the parent of an uncommitted price input.
            for card in cards:
                signal = card.children[2]
                set_props(signal.id, dict(children=signal.children, style=signal.style, className=signal.className,
                                          **{'data-alert-ticks': getattr(signal, 'data-alert-ticks'),
                                             'data-alert-muted': getattr(signal, 'data-alert-muted')}))
                for child in (card.children[0], card.children[3]):
                    set_props(child.id, {'children': child.children})
            return no_update, summary, status
        output = Patch()
        for index, ((alert, _), card) in enumerate(zip(displayed, cards)):
            output[index]['props']['children'][2] = card.children[2]
            output[index]['props']['children'][0] = card.children[0]
            output[index]['props']['children'][3] = card.children[3]
            output[index]['props']['className'] = card.className
            output[index]['props']['style'] = card.style
            output[index]['props']['children'][1]['props']['children'][1]['props']['children'][0] = card.children[1].children[1].children[0]
            if focused != alert['id']:
                output[index]['props']['children'][1]['props']['children'][1]['props']['children'][1]['props']['value'] = card.children[1].children[1].children[1].value
            output[index]['props']['children'][1]['props']['children'][1]['props']['children'][2]['props']['disabled'] = card.children[1].children[1].children[2].disabled
    return output, summary, status


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8061)
    args = parser.parse_args()
    backend.start()
    app.run(host='127.0.0.1', port=args.port, debug=False)
