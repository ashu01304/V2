"""Verify movement ranking, window coverage, gaps and four-chart integration."""
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from analysis.intraday_moves import fastest_sections, monotonic_sections, qualifying_sections
import intraday_dashboard as dashboard


class IntradayMoveTests(unittest.TestCase):
    def test_ranking_and_highlighted_edges_match_reference(self):
        prices = np.random.default_rng(42).normal(size=180).cumsum()
        times = pd.date_range('2026-12-07T09:00Z', periods=len(prices), freq='min')
        for window in (5, 15, 30, 60):
            with self.subTest(window=window):
                edges, cutoff, selected, eligible = fastest_sections(times, prices, window)
                rates = np.array([abs(prices[i + window] - prices[i]) / window
                                  for i in range(len(prices) - window)])
                threshold = np.quantile(rates, .9)
                expected = np.zeros(len(prices) - 1, dtype=bool)
                for i, rate in enumerate(rates):
                    if rate >= threshold:
                        expected[i:i + window] = True
                np.testing.assert_array_equal(edges, expected)
                self.assertAlmostEqual(cutoff, threshold)
                self.assertEqual(selected, int((rates >= threshold).sum()))
                self.assertEqual(eligible, len(rates))

    def test_missing_minutes_and_midnight_exclude_windows(self):
        for times in [
            pd.to_datetime(['2026-12-07T09:00Z', '2026-12-07T09:01Z', '2026-12-07T09:03Z']),
            pd.date_range('2026-12-06T23:59Z', periods=3, freq='min'),
            # London midnight in summer occurs at 23:00 UTC.
            pd.date_range('2026-07-06T22:59Z', periods=3, freq='min'),
        ]:
            edges, cutoff, selected, eligible = fastest_sections(times, [1, 2, 10], 2)
            self.assertFalse(edges.any())
            self.assertIsNone(cutoff)
            self.assertEqual((selected, eligible), (0, 0))

    def test_flat_prices_are_not_highlighted(self):
        times = pd.date_range('2026-12-07T09:00Z', periods=100, freq='min')
        edges, cutoff, selected, eligible = fastest_sections(times, np.ones(100), 5)
        self.assertFalse(edges.any())
        self.assertEqual((cutoff, selected, eligible), (0., 0, 95))

    def test_conditions_include_every_match_and_both_directions(self):
        times = pd.date_range('2026-12-07T09:00Z', periods=7, freq='min')
        prices = [70., 70.05, 70.09, 70.04, 70.10, 70.10, 70.20]
        moves = qualifying_sections(times, prices, .01, 1, 5)
        self.assertEqual([m['start'] for m in moves], [0, 2, 3, 5])
        self.assertAlmostEqual(moves[0]['change_ticks'], 5.)
        self.assertAlmostEqual(moves[1]['change_ticks'], -5.)
        self.assertAlmostEqual(moves[-1]['change_ticks'], 10.)
        # Slower valid moves are included alongside the fastest one.
        self.assertEqual(len(moves), 4)

    def test_overlapping_windows_are_not_discarded(self):
        times = pd.date_range('2026-12-07T09:00Z', periods=10, freq='min')
        moves = qualifying_sections(times, np.arange(10.), 1., 5, 5)
        self.assertEqual(len(moves), 5)
        self.assertEqual([m['start'] for m in moves], list(range(5)))
        self.assertTrue(all(m['end'] - m['start'] == 5 for m in moves))

    def test_single_plot_conditions_and_hover_metadata(self):
        times = pd.date_range('2026-12-07T09:00Z', periods=20, freq='min')
        frame = pd.DataFrame({'price': np.arange(20.) * .01}, index=times)
        window = pd.Timestamp('2026-12-07', tz='UTC'), times[-1]
        with patch.object(dashboard, 'session_window', return_value=window), \
             patch.object(dashboard, 'load_session_minutes', return_value=frame) as loader:
            figure = dashboard.plot_contract({'product': 'CL', 'expression': 'F27'}, 1)
        loader.assert_called_once()
        self.assertEqual([trace.name for trace in figure.data],
                         ['Minute price'])
        self.assertNotIn('adaptive_moves', figure.layout.meta)
        self.assertEqual(list(figure.data[0].x), list(range(20)))
        self.assertFalse(dashboard.plot_contract(None, 1).data)

    def test_monotonic_runs_stop_at_reversals_and_include_flats(self):
        times = pd.date_range('2026-12-07T09:00Z', periods=9, freq='min')
        moves = monotonic_sections(times, [0., 2., 2., 6., 5., 0., 0., 3., 7.], 1., 5)
        self.assertEqual([(m['start'], m['end']) for m in moves], [(0, 3), (3, 6), (6, 8)])
        self.assertEqual([m['change_ticks'] for m in moves], [6., -6., 7.])
        self.assertEqual([m['minutes'] for m in moves], [3., 3., 2.])

    def test_monotonic_threshold_is_strict_and_ignores_float_noise(self):
        times = pd.date_range('2026-12-07T09:00Z', periods=3, freq='min')
        self.assertEqual(monotonic_sections(times, [70., 70.03, 70.05], .01, 5), [])
        moves = monotonic_sections(times, [70., 70.03, 70.06], .01, 5)
        self.assertEqual(len(moves), 1)
        self.assertAlmostEqual(moves[0]['change_ticks'], 6.)
        self.assertEqual(monotonic_sections(times, [70., 70., 70.], .01, 0), [])

    def test_k_tick_pullbacks_preserve_upward_and_downward_moves(self):
        times = pd.date_range('2026-12-07T09:00Z', periods=4, freq='min')
        for prices, change in [([0., 4., 3., 8.], 8.), ([8., 4., 5., 0.], -8.)]:
            moves = monotonic_sections(times, prices, 1., 5, 1)
            self.assertEqual([(m['start'], m['end']) for m in moves], [(0, 3)])
            self.assertEqual(moves[0]['change_ticks'], change)
            self.assertEqual(monotonic_sections(times, prices, 1., 5, 0), [])

    def test_pullback_is_measured_from_extreme_not_previous_price(self):
        times = pd.date_range('2026-12-07T09:00Z', periods=6, freq='min')
        moves = monotonic_sections(times, [0., 8., 7., 6., 5., 12.], 1., 5, 2)
        self.assertEqual([(m['start'], m['end']) for m in moves], [(0, 1), (4, 5)])
        self.assertEqual([m['change_ticks'] for m in moves], [8., 7.])

    def test_trailing_tolerated_pullback_ends_at_extreme(self):
        times = pd.date_range('2026-12-07T09:00Z', periods=4, freq='min')
        moves = monotonic_sections(times, [0., 6., 8., 7.], 1., 5, 1)
        self.assertEqual([(m['start'], m['end']) for m in moves], [(0, 2)])
        self.assertEqual(moves[0]['change_ticks'], 8.)
        with self.assertRaises(ValueError):
            monotonic_sections(times, [0., 6., 8., 7.], 1., 5, -1)

    def test_pullback_boundary_handles_decimal_tick_rounding(self):
        times = pd.date_range('2026-12-07T09:00Z', periods=4, freq='min')
        moves = monotonic_sections(times, [70., 70.04, 70.03, 70.08], .01, 5, 1)
        self.assertEqual(len(moves), 1)
        self.assertAlmostEqual(moves[0]['change_ticks'], 8.)

    def test_monotonic_runs_do_not_cross_gaps_or_london_days(self):
        for times in [pd.to_datetime(['2026-12-07T09:00Z', '2026-12-07T10:00Z']),
                      pd.date_range('2026-12-06T23:59Z', periods=2, freq='min'),
                      pd.date_range('2026-07-06T22:59Z', periods=2, freq='min')]:
            self.assertEqual(monotonic_sections(times, [0., 10.], 1., 5), [])
        with self.assertRaises(ValueError):
            monotonic_sections(times, [0., 10.], 1., -1)

    def test_invalid_and_unmatched_conditions(self):
        times = pd.date_range('2026-12-07T09:00Z', periods=10, freq='min')
        self.assertEqual(qualifying_sections(times, np.zeros(10), .01, 5, 5), [])
        for duration in [0, 121, 1.5]:
            with self.assertRaises(ValueError):
                qualifying_sections(times, np.zeros(10), .01, duration, 5)
        for index in [pd.to_datetime(['2026-12-07T09:00Z', '2026-12-07T10:00Z']),
                      pd.date_range('2026-12-06T23:59Z', periods=2, freq='min')]:
            self.assertEqual(qualifying_sections(index, [0., 10.], 1., 1, 5), [])


if __name__ == '__main__':
    unittest.main()
