"""Peak spacing uses elapsed time and does not force a peak per bucket."""
import unittest
from unittest.mock import patch

import pandas as pd

from analysis.price_peaks import detect_spaced_peaks, spaced_peaks
import intraday_dashboard as dashboard


class PricePeakTests(unittest.TestCase):
    def test_keep_higher_candidate_when_peaks_are_too_close(self):
        times = pd.date_range('2026-12-07T09:00Z', periods=7, freq='min')
        self.assertEqual(spaced_peaks(times, [0, 2, 0, 5, 0, 3, 0], 10), [3])

    def test_exactly_ten_minutes_apart_is_allowed(self):
        times = pd.to_datetime(['2026-12-07T09:00Z', '2026-12-07T09:01Z', '2026-12-07T09:02Z',
                                '2026-12-07T09:10Z', '2026-12-07T09:11Z', '2026-12-07T09:12Z'])
        self.assertEqual(spaced_peaks(times, [0, 2, 0, 0, 3, 0], 10), [1, 4])

    def test_irregular_timestamps_are_not_treated_as_consecutive_minutes(self):
        times = pd.to_datetime(['2026-12-07T09:00Z', '2026-12-07T09:01Z', '2026-12-07T09:02Z',
                                '2026-12-07T12:00Z', '2026-12-07T12:01Z', '2026-12-07T12:02Z'])
        self.assertEqual(spaced_peaks(times, [0, 2, 0, 0, 3, 0], 10), [1, 4])

    def test_no_peak_is_required_in_a_time_bucket(self):
        times = pd.date_range('2026-12-07T09:00Z', periods=90, freq='min')
        self.assertEqual(spaced_peaks(times, list(range(90)), 10), [])
        self.assertEqual(spaced_peaks(times, [1] * 90, 10), [])

    def test_plateau_gets_one_middle_marker_and_endpoints_are_excluded(self):
        times = pd.date_range('2026-12-07T09:00Z', periods=7, freq='min')
        self.assertEqual(spaced_peaks(times, [0, 2, 5, 5, 5, 2, 0], 10), [3])
        self.assertEqual(spaced_peaks(times, [5, 4, 3, 2, 3, 4, 5], 10), [])

    def test_suppressed_candidates_do_not_suppress_other_peaks(self):
        times = pd.to_datetime(['2026-12-07T09:00Z', '2026-12-07T09:01Z', '2026-12-07T09:02Z',
                                '2026-12-07T09:08Z', '2026-12-07T09:09Z', '2026-12-07T09:10Z',
                                '2026-12-07T09:16Z', '2026-12-07T09:17Z', '2026-12-07T09:18Z'])
        self.assertEqual(spaced_peaks(times, [0, 10, 0, 0, 9, 0, 0, 8, 0], 10), [1, 7])

    def test_equal_peaks_prefer_earlier_and_negative_prices_work(self):
        times = pd.date_range('2026-12-07T09:00Z', periods=5, freq='min')
        self.assertEqual(spaced_peaks(times, [0, 2, 0, 2, 0], 10), [1])
        self.assertEqual(spaced_peaks(times, [-5, -2, -5, -1, -5], 10), [3])
        with self.assertRaises(ValueError):
            spaced_peaks(times, [0, 2, 0, 2, 0], 0)

    def test_dashboard_keeps_bar_group_highs_without_old_peak_controls(self):
        times = pd.date_range('2026-12-07T09:00Z', periods=7, freq='min')
        minutes = pd.DataFrame({'price': [0, 2, 0, 5, 0, 3, 0]}, index=times)
        with patch.object(dashboard, 'session_window', return_value=(times[0].normalize(), times[-1])), \
             patch.object(dashboard, 'load_session_minutes', return_value=minutes) as loader:
            source = dashboard.load_dashboard_source({'product': 'CL', 'expression': 'F27'}, 1)
            figure = dashboard.render_candlesticks(source, 1)
        loader.assert_called_once()
        self.assertEqual([trace.name for trace in figure.data], ['Minute price', 'SD mean', '+2 SD', '-2 SD', 'Highest high / 25 bars', 'Mean + 5 ticks', 'EMA (25 bars)', 'EMA + 5 ticks'])
        self.assertEqual(list(figure.data[4].x), [3])
        self.assertEqual(list(figure.data[4].y), [5])
        self.assertEqual(figure.data[4].customdata[0][0], '07 Dec 2026 09:03 GMT')
        self.assertNotIn('peak_spacing_minutes', figure.layout.meta)
        self.assertFalse(dashboard.render_candlesticks(None, 1).data)

    def test_repeated_one_tick_blips_are_not_meaningful_peaks(self):
        values = [100, 101, 100, 101, 100, 101, 100, 101, 100]
        times = pd.date_range('2026-12-07T09:00Z', periods=len(values), freq='min')
        self.assertEqual(spaced_peaks(times, values, 1, 3), [])

    def test_shallow_shoulder_is_excluded_but_main_peak_is_retained(self):
        values = [0, 6, 5, 10, 9, 0]
        times = pd.date_range('2026-12-07T09:00Z', periods=len(values), freq='min')
        peaks = detect_spaced_peaks(times, values, 1, 3)
        self.assertEqual([p['position'] for p in peaks], [3])
        self.assertEqual(peaks[0]['prominence'], 10)
        self.assertEqual((peaks[0]['left_base'], peaks[0]['right_base']), (0, 5))

    def test_prominence_requires_depth_on_both_sides(self):
        times = pd.date_range('2026-12-07T09:00Z', periods=3, freq='min')
        self.assertEqual(spaced_peaks(times, [0, 8, 7.5], 1, 3), [])
        self.assertEqual(spaced_peaks(times, [7.5, 8, 0], 1, 3), [])

    def test_prominence_takes_priority_over_absolute_price(self):
        values = [0, 5, 0, 10, 11, 10]
        times = pd.date_range('2026-12-07T09:00Z', periods=len(values), freq='min')
        self.assertEqual(spaced_peaks(times, values, 10, 0), [1])

    def test_exact_tick_prominence_survives_float_rounding(self):
        times = pd.date_range('2026-12-07T09:00Z', periods=3, freq='min')
        self.assertEqual(spaced_peaks(times, [70.02, 70.05, 70.02], 1, .03), [1])


if __name__ == '__main__':
    unittest.main()
