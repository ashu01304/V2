import json
import unittest
from unittest.mock import Mock, patch

from dash import Dash, html
import pandas as pd

from dashboard_components import bookmark_scores as scores
from dashboard_components import bookmark_ranges as ranges


class BookmarkDistanceTests(unittest.TestCase):
    def test_bounds_match_current_day_exclusion_and_historical_percentiles(self):
        source = pd.DataFrame({2024: [10.] * 11, 2025: [20.] * 11, 2026: [30.] * 11,
                               2027: [2., 4.] * 5 + [1000.]}, index=range(-10, 1))
        sd, historical = scores.calculate_bounds(source, 2027, 0)
        self.assertAlmostEqual(sd[0], 3 - 1.75 * (10 / 9) ** .5)
        self.assertAlmostEqual(sd[1], 3 + 1.75 * (10 / 9) ** .5)
        self.assertEqual(historical, (10., 30.))
        self.assertEqual(scores.signed_distance(12, *historical), 10)
        self.assertEqual(scores.signed_distance(34, *historical), -20)
        self.assertEqual(scores.signed_distance(8, *historical), -10)
        self.assertIsNone(scores.signed_distance(6, 5, 5))

    def test_only_fresh_live_values_are_used_and_quotes_are_batched(self):
        now = pd.Timestamp('2026-11-03T12:00Z')
        selections = [('a', 'CL', 'Z26-F27'), ('b', 'CL', 'F27-G27')]
        live = Mock()
        live.quotes.return_value = {'Z26-F27': {'value': 12, 'timestamp': now.isoformat()},
                                    'F27-G27': {'value': 15, 'timestamp': (now - pd.Timedelta(minutes=3)).isoformat()}}
        with patch.object(scores, 'database_signature', return_value=['1']), \
             patch.object(scores, 'WorkflowLiveClient', return_value=live), \
             patch.object(scores, 'load_bounds', return_value=((0, 10), (10, 30))) as bounds:
            result = scores.bookmark_distances(selections, now)
        self.assertEqual(result['a'], {'sd_distance': -20, 'historical_distance': 10,
                                       'sd_bound': 'U', 'historical_bound': 'L'})
        self.assertEqual(result['b'], {'sd_distance': None, 'historical_distance': None,
                                       'sd_bound': None, 'historical_bound': None})
        live.quotes.assert_called_once_with('CL', ['Z26-F27', 'F27-G27'])
        self.assertEqual(bounds.call_count, 1)
        live.close.assert_called_once()

    def test_enhanced_endpoint_preserves_ranges_and_returns_bookmark_percentages(self):
        app = Dash(__name__)
        app.layout = html.Div()
        key = json.dumps(['CL', 'Z26', '1MS'])
        selections = [(key, 'CL', 'Z26-F27')]
        ranges.register_bookmark_ranges(app, {'contracts': {'Z26': {'1MS': 'Z26-F27'}}}, str)
        with app.server.test_client() as client, \
             patch.object(ranges.BookmarkRanges, 'positions', return_value={key: .75}), \
             patch.object(ranges, 'bookmark_distances', return_value={key: {'sd_distance': -20, 'historical_distance': 10}}) as calculate:
            response = client.post('/_bookmark-ranges', json={'keys': [key], 'include_distances': True})
            self.assertEqual(response.get_json()[key], {'position': .75, 'sd_distance': -20, 'historical_distance': 10})
            calculate.assert_called_once_with(selections)
            calculate.reset_mock()
            self.assertEqual(client.post('/_bookmark-ranges', json={'keys': [key]}).get_json(), {key: .75})
            self.assertEqual(client.post('/_bookmark-ranges', json={'keys': [], 'include_distances': True}).get_json(), {})
            calculate.assert_not_called()
