"""Durable alert settings and a tab-independent quote/alarm worker."""
from copy import deepcopy
from contextlib import closing
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sqlite3
from threading import Event, Lock, Thread

from .price_alerts import alert_identity, evaluate_alert, make_alert, upsert_alert


def validated_alert(value):
    if not isinstance(value, dict):
        raise ValueError('Provide an alert.')
    if value.get('id') is not None and (not isinstance(value['id'], str) or not 1 <= len(value['id']) <= 100):
        raise ValueError('Invalid alert ID.')
    row = make_alert(value.get('product'), value.get('structure'), value.get('target'),
                     value.get('direction'), alert_id=value.get('id'))
    row['muted'] = value.get('muted') is True
    if isinstance(value.get('builder_cells'), dict):
        row['builder_cells'] = deepcopy(value['builder_cells'])
    return row


def initial_state():
    return dict(alerts=[], results={}, last_quotes={}, levels={}, sound_enabled=True,
                migrated_clients=[], deleted_ids=[], revision=0, checked_at=None,
                last_alarm=None, error=None)


class AlertStore:
    def __init__(self, path):
        self.path = Path(path)
        self._lock = Lock()

    def transaction(self, update=None):
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=10)) as db:
                db.execute('CREATE TABLE IF NOT EXISTS alert_state (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)')
                db.execute('BEGIN IMMEDIATE')
                record = db.execute('SELECT payload FROM alert_state WHERE id=1').fetchone()
                state = initial_state()
                if record:
                    state.update(json.loads(record[0]))
                result = update(state) if update else None
                if update:
                    state['revision'] += 1
                if update or not record:
                    db.execute('INSERT OR REPLACE INTO alert_state VALUES (1,?)', [json.dumps(state, allow_nan=False)])
                db.commit()
                return deepcopy(state), result


class AlertBackend:
    def __init__(self, path, client_factory, player, interval=3):
        self.store = AlertStore(path)
        self.client_factory = client_factory
        self.player = player
        self.interval = interval
        self._stop = Event()
        self._wake = Event()
        self._thread = None
        self._start_lock = Lock()
        self._tick_lock = Lock()

    def snapshot(self):
        state, _ = self.store.transaction()
        state['running'] = self.running
        state['audio_available'] = self.player.available
        return state

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        with self._start_lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = Thread(target=self._run, name='price-alert-monitor', daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=7)

    def _change(self, update):
        state, result = self.store.transaction(update)
        self._wake.set()
        return state, result

    def import_browser(self, client_id, rows, last_quotes=None):
        if not isinstance(client_id, str) or not 1 <= len(client_id) <= 100 or not isinstance(rows, list):
            raise ValueError('Invalid browser alert import.')
        def update(state):
            if client_id in state['migrated_clients']:
                return
            existing = {alert_identity(row) for row in state['alerts']}
            for value in rows[:64]:
                row = validated_alert(value)
                identity = alert_identity(row)
                if row['id'] in state['deleted_ids'] or identity in existing:
                    continue
                state['alerts'], _ = upsert_alert(state['alerts'], row)
                existing.add(identity)
            for row in state['alerts']:
                if row['text'] in state['last_quotes'] or not isinstance(last_quotes, dict):
                    continue
                result = evaluate_alert(row, {}, last_quote=last_quotes.get(row['text']))
                if result.get('held'):
                    state['last_quotes'][row['text']] = dict(price=result['price'], timestamp=result['timestamp'])
            state['migrated_clients'].append(client_id)
        return self._change(update)[0]

    def upsert(self, value, editing=None):
        row = validated_alert(value)
        def update(state):
            state['alerts'], changed = upsert_alert(state['alerts'], row, editing=editing)
            return changed
        return self._change(update)

    def delete(self, key):
        def update(state):
            state['alerts'] = [row for row in state['alerts'] if row['id'] != key]
            if key not in state['deleted_ids']:
                state['deleted_ids'].append(key)
            for name in ('results', 'levels'):
                state[name].pop(key, None)
        return self._change(update)[0]

    def mute(self, key):
        def update(state):
            for row in state['alerts']:
                if row['id'] == key:
                    row['muted'] = not row.get('muted', False)
        return self._change(update)[0]

    def change_target(self, approved):
        def update(state):
            for row in state['alerts']:
                if row['id'] != approved.get('id'):
                    continue
                if (row['target'], row['text'], row['direction']) != (
                        approved.get('previous'), approved.get('text'), approved.get('direction')):
                    return False
                row['target'] = make_alert(row['product'], row['structure'], approved.get('target'),
                                            row['direction'])['target']
                row['basis'] = 'mid'
                return True
            return False
        return self._change(update)

    def sound(self, enabled):
        if type(enabled) is not bool:
            raise ValueError('Provide an enabled boolean.')
        return self._change(lambda state: state.update(sound_enabled=enabled))[0]

    def tick(self, client=None):
        """Fetch once, then evaluate the latest settings atomically, including concurrent edits."""
        with self._tick_lock:
            snapshot = self.snapshot()
            texts = list(dict.fromkeys(row['text'] for row in snapshot['alerts']))
            quotes, error = {}, None
            if texts:
                try:
                    client = client or self.client_factory()
                    client.replace(texts)
                    quotes = {text: {**(row.get('data') or {}), 'message': row.get('message')}
                              for text, row in zip(texts, client.client.live_many(texts))}
                except Exception as exc:
                    error = f'Live manager unavailable: {type(exc).__name__}'
            def evaluate(state):
                alarms = []
                state['error'] = error
                state['checked_at'] = datetime.now(timezone.utc).isoformat()
                active = {row['text'] for row in state['alerts']}
                state['last_quotes'] = {text: quote for text, quote in state['last_quotes'].items() if text in active}
                state['results'] = {}
                levels = {}
                for row in state['alerts']:
                    result = evaluate_alert(row, quotes.get(row['text']), last_quote=state['last_quotes'].get(row['text']))
                    state['results'][row['id']] = result
                    if result['price'] is not None and not result.get('held'):
                        state['last_quotes'][row['text']] = dict(price=result['price'], timestamp=result['timestamp'])
                    ticks = result['ticks']
                    better = result['price'] is not None and (
                        result['price'] - row['target'] if row['direction'] == 'above' else row['target'] - result['price']) > 1e-10
                    level = (2 if better else 1 if ticks < .5 - 1e-8 else 0) if ticks is not None else state['levels'].get(row['id'], 0)
                    levels[row['id']] = level
                    if ticks is not None and level > state['levels'].get(row['id'], 0) and not row.get('muted', False) and state['sound_enabled']:
                        alarms.append((row['id'], 3 if level == 2 else 1))
                state['levels'] = levels
                if alarms:
                    bells = max(count for _, count in alarms)
                    state['last_alarm'] = dict(bells=bells, alerts=[key for key, _ in alarms], timestamp=state['checked_at'])
                    return bells
                return 0
            state, bells = self.store.transaction(evaluate)
            if bells and self.player.available:
                try:
                    self.player.play(bells)
                except (RuntimeError, OSError):
                    logging.getLogger(__name__).exception('Alert sound playback failed')
            return state

    def _run(self):
        client = None
        while not self._stop.is_set():
            self._wake.clear()
            try:
                client = client or self.client_factory()
                self.tick(client)
            except Exception:
                logging.getLogger(__name__).exception('Alert monitor tick failed; retrying')
            self._wake.wait(self.interval)
        if client:
            getattr(client, 'close', lambda: None)()
