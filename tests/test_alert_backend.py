from datetime import datetime, timezone
from pathlib import Path
import shutil
import unittest
from uuid import uuid4

from dashboard_components.alert_backend import AlertBackend
from dashboard_components.price_alerts import make_alert
from alert_backend_fixtures import RecordingPlayer


class QuoteClient:
    def __init__(self):
        self.client = self
        self.price = .05
        self.available = True
        self.requests = []

    def replace(self, texts):
        self.requests.append(texts)

    def live_many(self, texts):
        return [dict(data=dict(bid=self.price-.001, ask=self.price+.001,
                               timestamp=datetime.now(timezone.utc).isoformat()) if self.available else {}) for _ in texts]

    def close(self):
        pass


class BackendAlertTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parents[1] / 'data'
        self.folder = self.root / ('test-alert-backend-' + uuid4().hex)
        self.folder.mkdir()
        self.client = QuoteClient()
        self.player = RecordingPlayer()
        self.backend = AlertBackend(self.folder / 'alerts.sqlite3', lambda: self.client, self.player, interval=.02)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.backend.stop()
        self.assertEqual(self.folder.resolve().parent, self.root.resolve())
        shutil.rmtree(self.folder)

    def alert(self, **extra):
        return {**make_alert('CL', 'F27-G27', .1, 'above'), **extra}

    def test_worker_sounds_and_rearms_without_a_browser(self):
        self.backend.upsert(self.alert())
        self.backend.start()
        self.client.price = .096
        self.player.wait_for([1])
        self.client.price = .1
        self.backend.tick(self.client)
        self.assertEqual(self.player.events, [1])
        self.client.price = .101
        self.player.wait_for([1, 3])
        self.backend.tick(self.client)
        self.assertEqual(self.player.events, [1, 3])

    def test_strict_half_tick_and_better_price_boundaries_for_both_conditions(self):
        for direction, sign in [('above', -1), ('below', 1)]:
            row = self.alert(direction=direction)
            self.backend.upsert(row)
            self.player.events.clear()
            for distance, expected in [(.5, []), (.49, [1]), (0, [1]), (-.1, [1, 3])]:
                self.client.price = row['target'] + sign * distance * .01
                self.backend.tick(self.client)
                self.assertEqual(self.player.events, expected, (direction, distance))
            self.backend.delete(row['id'])

    def test_alert_mute_global_mute_and_last_price_survive_restart(self):
        row = self.alert(muted=True)
        self.backend.upsert(row)
        self.client.price = .11
        self.backend.tick(self.client)
        self.backend.sound(False)
        restarted = AlertBackend(self.backend.store.path, lambda: self.client, self.player)
        state = restarted.snapshot()
        self.assertTrue(state['alerts'][0]['muted'])
        self.assertFalse(state['sound_enabled'])
        self.client.available = False
        result = restarted.tick(self.client)['results'][row['id']]
        self.assertAlmostEqual(result['price'], .11)
        self.assertTrue(result['held'])
        self.assertEqual(result['label'], '1 ticks better')
        self.assertEqual(self.player.events, [])

    def test_import_is_once_and_never_overwrites_newer_settings_or_resurrects_deletes(self):
        row = self.alert()
        self.backend.import_browser('browser', [row])
        self.backend.upsert({**row, 'target': .2})
        self.backend.import_browser('browser', [row])
        self.assertEqual(self.backend.snapshot()['alerts'][0]['target'], .2)
        self.backend.delete(row['id'])
        self.backend.import_browser('browser', [row])
        self.backend.import_browser('another-browser', [row])
        self.assertEqual(self.backend.snapshot()['alerts'], [])

    def test_upsert_and_confirmed_target_change_are_atomic(self):
        row = self.alert(muted=True)
        self.backend.upsert(row)
        state, updated = self.backend.upsert(self.alert(target=.2))
        self.assertTrue(updated)
        self.assertTrue(state['alerts'][0]['muted'])
        approved = dict(id=row['id'], target=.3, previous=.1, text=row['text'], direction='above')
        state, changed = self.backend.change_target(approved)
        self.assertFalse(changed)
        self.assertEqual(state['alerts'][0]['target'], .2)

    def test_import_preserves_a_valid_previous_browser_price(self):
        row = self.alert()
        cache = {row['text']: dict(price=.09, timestamp=datetime.now(timezone.utc).isoformat())}
        self.backend.import_browser('old-browser', [row], cache)
        self.client.available = False
        result = self.backend.tick(self.client)['results'][row['id']]
        self.assertAlmostEqual(result['price'], .09)
        self.assertTrue(result['held'])

    def test_poll_result_uses_settings_edited_while_fetch_is_running(self):
        row = self.alert()
        self.backend.upsert(row)
        original = self.client.live_many
        def fetch(texts):
            self.backend.upsert({**row, 'target': .01})
            return original(texts)
        self.client.live_many = fetch
        state = self.backend.tick(self.client)
        self.assertEqual(state['alerts'][0]['target'], .01)
        self.assertEqual(state['results'][row['id']]['state'], 'met')
        self.assertEqual(self.player.events, [3])
