from datetime import datetime, timezone
import unittest

from dashboard_components.price_alerts import evaluate_alert, make_alert, select_alerts


class LastPriceTests(unittest.TestCase):
    def setUp(self):
        self.alert = make_alert('CL', 'F27-G27', .1, 'above')
        self.now = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)
        self.last = {'price': .09, 'timestamp': '2026-11-24T11:55:00+00:00'}

    def test_missing_recipe_uses_previous_price_for_normal_alert_calculations(self):
        result = evaluate_alert(self.alert, {'message': 'No complete fresh bid/ask recipe available'},
                                now=self.now, last_quote=self.last)
        self.assertEqual(result['price'], .09)
        self.assertEqual(result['state'], 'watching')
        self.assertAlmostEqual(result['ticks'], 1)
        self.assertTrue(result['held'])
        self.assertNotIn('stale', result['label'])
        self.assertEqual(result['timestamp'], self.last['timestamp'])

    def test_missing_side_stale_or_crossed_quote_never_replaces_last_valid_price(self):
        for quote in [dict(bid=.5, ask=None, timestamp=self.now.isoformat()),
                      dict(bid=.5, ask=.6, timestamp=self.last['timestamp']),
                      dict(bid=.6, ask=.5, timestamp=self.now.isoformat())]:
            with self.subTest(quote=quote):
                result = evaluate_alert(self.alert, quote, now=self.now, last_quote=self.last)
                self.assertEqual(result['price'], .09)
                self.assertAlmostEqual(result['ticks'], 1)

    def test_fresh_complete_quote_replaces_last_price(self):
        result = evaluate_alert(self.alert, dict(bid=.1, ask=.12, timestamp=self.now.isoformat()),
                                now=self.now, last_quote=self.last)
        self.assertAlmostEqual(result['price'], .11)
        self.assertEqual(result['state'], 'met')

    def test_no_valid_previous_quote_keeps_price_empty(self):
        for previous in [None, {}, dict(price=float('nan'), timestamp=self.last['timestamp']),
                         dict(price=.1, timestamp='invalid')]:
            self.assertIsNone(evaluate_alert(self.alert, {}, now=self.now, last_quote=previous)['price'])

    def test_previous_price_participates_in_closest_sort_normally(self):
        stale = evaluate_alert(self.alert, {}, now=self.now, last_quote=self.last)
        far = evaluate_alert(self.alert, dict(bid=1, ask=2, timestamp=self.now.isoformat()), now=self.now)
        rows = select_alerts([(self.alert, stale), ({**self.alert, 'id': 'fresh'}, far)], sort='closest')
        self.assertEqual(rows[0][0]['id'], self.alert['id'])

    def test_previous_price_can_show_better_than_target(self):
        result = evaluate_alert({**self.alert, 'target': .05}, {}, now=self.now, last_quote=self.last)
        self.assertEqual(result['label'], '4 ticks better')
        self.assertEqual(result['state'], 'met')
