"""Upper models stay causal and use elapsed-time peak history."""
from dataclasses import replace
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from analysis.upper_bounds import BoundSettings, upper_bounds
import intraday_dashboard as dashboard


class UpperBoundTests(unittest.TestCase):
    def series(self, cycles=10):
        prices = np.tile([0., 2., 6., 2., 0., 0.], cycles)
        times = pd.date_range('2026-12-07T09:00Z', periods=len(prices), freq='min')
        return times, prices

    def test_bounds_wait_for_confirmation_and_required_peak_count(self):
        times, prices = self.series()
        result = upper_bounds(times, prices, 1., 10, 3)
        first, second = result['confirmations'][0], result['confirmations'][2]
        self.assertEqual((first['position'], first['confirmed_at']), (2, 3))
        for name in ('resistance', 'trend', 'envelope'):
            self.assertTrue(np.isnan(result[name][:second['confirmed_at']]).all())
            self.assertTrue(np.isfinite(result[name][second['confirmed_at']]))
        self.assertAlmostEqual(result['resistance'][second['confirmed_at']], 6.)
        self.assertAlmostEqual(result['trend'][second['confirmed_at']], 7.)

    def test_every_prefix_matches_the_full_result(self):
        times, prices = self.series(8)
        prices = prices + np.linspace(0, 3, len(prices))
        full = upper_bounds(times, prices, 1., 10, 3)
        for end in range(1, len(prices) + 1):
            partial = upper_bounds(times[:end], prices[:end], 1., 10, 3)
            for name in ('resistance', 'trend', 'envelope', 'baseline'):
                np.testing.assert_allclose(partial[name], full[name][:end], equal_nan=True)

    def test_replacement_changes_only_values_after_later_confirmation(self):
        prices = [0., 3., 6., 2., 0., 4., 8., 3.]
        times = pd.date_range('2026-12-07T09:00Z', periods=len(prices), freq='min')
        config = replace(BoundSettings(), minimum_peaks=1, cluster_touches=1)
        full = upper_bounds(times, prices, 1., 10, 3, config)
        self.assertEqual(full['resistance'][3], 6.)
        self.assertEqual(full['resistance'][6], 6.)
        self.assertEqual(full['resistance'][7], 8.)
        partial = upper_bounds(times[:7], prices[:7], 1., 10, 3, config)
        np.testing.assert_allclose(partial['resistance'], full['resistance'][:7], equal_nan=True)

    def test_baseline_uses_only_earlier_observations_and_envelope_has_floor(self):
        times, prices = self.series()
        config = replace(BoundSettings(), envelope_minimum_ticks=20)
        result = upper_bounds(times, prices, 1., 10, 3, config)
        available = np.isfinite(result['envelope'])
        np.testing.assert_allclose(result['envelope'][available] - result['baseline'][available], 20)
        changed = prices.copy()
        changed[20] = 1000
        second = upper_bounds(times, changed, 1., 10, 3, config)
        self.assertEqual(result['baseline'][20], second['baseline'][20])
        self.assertNotEqual(result['baseline'][21], second['baseline'][21])

    def test_history_expiry_holds_valid_levels_and_trend_freezes_at_projection_limit(self):
        times, prices = self.series(4)
        prices = np.r_[prices, np.zeros(100)]
        times = pd.date_range(times[0], periods=len(prices), freq='min')
        result = upper_bounds(times, prices, 1., 10, 3, replace(BoundSettings(), lookback_minutes=40, trend_projection_minutes=5))
        last_peak = result['confirmations'][-1]['position']
        tail = result['trend'][last_peak + 6:]
        self.assertTrue(np.isfinite(tail).all())
        np.testing.assert_allclose(tail, tail[0])
        for name in ('resistance', 'trend', 'envelope'):
            first = np.flatnonzero(np.isfinite(result[name]))[0]
            self.assertTrue(np.isfinite(result[name][first:]).all(), name)
        self.assertIn('holding', result['status']['resistance'][-1].lower())
        self.assertIn('holding', result['status']['trend'][-1].lower())
        self.assertIn('last valid', result['status']['envelope'][-1].lower())

    def test_gaps_after_warmup_do_not_break_any_bound(self):
        times, prices = self.series(5)
        times = times.append(pd.DatetimeIndex([times[-1] + pd.Timedelta(days=365)]))
        prices = np.r_[prices, 1.]
        result = upper_bounds(times, prices, 1., 10, 3)
        for name in ('resistance', 'trend', 'envelope', 'baseline'):
            first = np.flatnonzero(np.isfinite(result[name]))[0]
            self.assertTrue(np.isfinite(result[name][first:]).all(), name)

    def test_sloping_trend_stops_projecting_but_does_not_disappear(self):
        times, prices = self.series(5)
        prices = prices + np.arange(len(prices)) * .1
        prices = np.r_[prices, np.repeat(prices[-1], 100)]
        times = pd.date_range(times[0], periods=len(prices), freq='min')
        settings = replace(BoundSettings(), trend_projection_minutes=5, lookback_minutes=40)
        result = upper_bounds(times, prices, 1., 10, 3, settings)
        tail = result['trend'][-50:]
        self.assertTrue(np.isfinite(tail).all())
        np.testing.assert_allclose(tail, tail[0])

    def test_missing_minutes_do_not_confirm_an_unobserved_retreat(self):
        times = pd.to_datetime(['2026-12-07T09:00Z', '2026-12-07T09:01Z', '2026-12-07T10:00Z'])
        self.assertEqual(upper_bounds(times, [0., 8., 0.], 1.)['confirmations'], [])

    def test_validation_and_no_peaks(self):
        times, prices = self.series()
        for config in [replace(BoundSettings(), baseline_halflife=None),
                       replace(BoundSettings(), peak_count=2, minimum_peaks=3),
                       replace(BoundSettings(), trend_percentile=101),
                       replace(BoundSettings(), cluster_tolerance_ticks=-1)]:
            with self.assertRaises(ValueError):
                upper_bounds(times, prices, 1., settings=config)
        result = upper_bounds(times, np.arange(len(times)), 1.)
        self.assertTrue(np.isnan(result['resistance']).all())
        self.assertTrue(np.isnan(result['trend']).all())
        self.assertTrue(np.isnan(result['envelope']).all())

    def test_dashboard_no_longer_runs_upper_bound_calculations(self):
        times, prices = self.series(10)
        frame = pd.DataFrame({'price': prices}, index=times)
        with patch.object(dashboard, 'session_window', return_value=(times[0].normalize(), times[-1])), \
             patch.object(dashboard, 'load_session_minutes', return_value=frame) as loader, \
             patch('analysis.upper_bounds.upper_bounds') as old_bounds, \
             patch('analysis.price_peaks.detect_spaced_peaks') as old_peaks:
            source = dashboard.load_dashboard_source({'product': 'CL', 'expression': 'F27'}, 1)
            figure = dashboard.render_candlesticks(source, 1)
        loader.assert_called_once()
        old_bounds.assert_not_called()
        old_peaks.assert_not_called()
        self.assertEqual(figure.data[0].name, 'Minute price')
        layout = dashboard.app.server.test_client().get('/_dash-layout').get_data(as_text=True)
        self.assertEqual(layout.count('"type":"Graph"'), 1)
        self.assertNotIn('intraday-adaptive-chart', layout)
        self.assertNotIn('bound-visible', layout)
        self.assertNotIn('peak-spacing-minutes', layout)


if __name__ == '__main__':
    unittest.main()
