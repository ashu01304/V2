"""Minute research: chronology, gaps, validation isolation and statistical outputs."""

import unittest
from copy import copy

import numpy as np
import pandas as pd
from scipy.stats import false_discovery_control

from analysis.intraday_patterns import (
    HORIZONS, METHODS, TIMEFRAMES, aggregate_candles, adjusted_probabilities, build_report, prepare_minutes, probabilities, session_evidence,
)
from analysis.intraday_pattern_plots import method_figure, outcome_figure


def research_minutes(sessions=90, length=180, seed=41):
    random = np.random.default_rng(seed)
    frames = []
    for day in pd.bdate_range('2026-05-04', periods=sessions):
        start = (day - pd.Timedelta(days=1) + pd.Timedelta(hours=17)).tz_localize('America/Chicago')
        change = random.choice([-2., -1., 0., 1., 2.], size=length)
        # Repeatable shapes, with noise; assertions never require a discovered signal.
        change += np.round(np.sin(np.arange(length) / 8))
        frames.append(pd.DataFrame({'price': np.cumsum(change) * .01 + 10},
                                    index=pd.date_range(start, periods=length, freq='min').tz_convert('UTC')))
    return pd.concat(frames)


class IntradayPatternTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.minutes = research_minutes()
        cls.report = build_report(cls.minutes, max_lag=8, slot=60, max_ticks=4, max_streak=5)

    def test_all_methods_and_horizons_are_present(self):
        self.assertEqual({r['method'] for r in self.report.rows}, set(METHODS))
        self.assertEqual({r['horizon'] for r in self.report.rows}, set(HORIZONS))
        self.assertEqual(self.report.metadata['train_sessions'] + self.report.metadata['test_sessions'], 90)
        self.assertEqual(self.report.timeframe, 5)
        self.assertEqual(len(self.report.frame), len(self.minutes) // 5)

    def test_ohlc_aggregation_uses_full_closed_candles_and_close_timestamps(self):
        index = pd.date_range('2026-11-24T23:00Z', periods=15, freq='min')
        minutes = pd.DataFrame({'price': [10, 12, 9, 11, 13, 14, 16, 12, 15, 11, 10, 8, 9, 12, 11]}, index=index)
        candles = aggregate_candles(minutes, 1, 5)
        self.assertEqual(candles[['open', 'high', 'low', 'close']].iloc[0].tolist(), [10, 13, 9, 13])
        self.assertEqual(candles[['open', 'high', 'low', 'close']].iloc[1].tolist(), [14, 16, 11, 11])
        self.assertEqual(candles.index[0], index[0] + pd.Timedelta(minutes=5))
        self.assertEqual(candles.price.tolist(), candles.close.tolist())
        # Even five observed source minutes cannot close a bar before its end.
        live = aggregate_candles(minutes, 1, 5, now=index[0] + pd.Timedelta(minutes=9))
        self.assertEqual(len(live), 1)

    def test_missing_minutes_drop_a_candle_and_break_the_analysis_run(self):
        index = pd.date_range('2026-11-24T23:00Z', periods=15, freq='min')
        minutes = pd.DataFrame({'price': np.arange(15.)}, index=index).drop(index[7])
        frame = aggregate_candles(minutes, 1, 5)
        self.assertEqual(frame.index.tolist(), [index[0] + pd.Timedelta(minutes=5), index[0] + pd.Timedelta(minutes=15)])
        self.assertEqual(frame.position.tolist(), [0, 0])
        self.assertEqual(frame.attrs['discarded_candles'], 1)

    def test_only_the_requested_five_timeframes_are_accepted(self):
        for timeframe in TIMEFRAMES:
            with self.subTest(timeframe=timeframe):
                candles = aggregate_candles(self.minutes, .01, timeframe)
                self.assertEqual(candles.attrs['timeframe'], timeframe)
                self.assertTrue((candles['count'] == timeframe).all())
        for timeframe in (1, 2, 10, 45, 90, 240):
            with self.subTest(timeframe=timeframe), self.assertRaisesRegex(ValueError, 'timeframe'):
                build_report(self.minutes, timeframe=timeframe)

    def test_twenty_lags_mean_twenty_120_minute_trading_candles(self):
        minutes = research_minutes(sessions=40, length=1380)
        report = build_report(minutes, timeframe=120, max_lag=20, max_ticks=2, max_streak=3)
        self.assertEqual(report.timeframe, 120)
        self.assertEqual(len(report.acf), 20)
        self.assertEqual(report.acf[-1]['lag'], 20)
        self.assertGreater(report.acf[-1]['samples'], 0)
        self.assertGreater(report.frame.position.max(), 20)
        self.assertTrue(any(report.frame.index.to_series().diff() > pd.Timedelta(minutes=120)))
        self.assertTrue(all(row['horizon_minutes'] == row['horizon'] * 120 for row in report.rows))

    def test_scheduled_weekend_break_can_join_but_missing_session_cannot(self):
        frames = []
        for day in pd.to_datetime(['2026-05-08', '2026-05-11', '2026-05-13']):
            opening = (day - pd.Timedelta(days=1) + pd.Timedelta(hours=17)).tz_localize('America/Chicago')
            frames.append(pd.DataFrame({'price': np.arange(1380.)}, index=pd.date_range(opening, periods=1380, freq='min')))
        frame = aggregate_candles(pd.concat(frames), 1, 120)
        self.assertEqual(frame.position.iloc[11], 11)  # Friday → Monday, consecutive scheduled candles.
        self.assertEqual(frame.position.iloc[22], 0)   # Missing Tuesday is not silently joined.
        separate = aggregate_candles(pd.concat(frames), 1, 120, cross_sessions=False)
        self.assertEqual(separate.position.iloc[11], 0)

    def test_windows_never_bridge_gaps_sessions_or_the_split(self):
        frame = self.report.frame
        runs = frame.run.to_numpy()
        for row in self.report.rows:
            for partition, indices in self.report.events[row['id']].items():
                if not len(indices):
                    continue
                left, right = indices - row['lookback'], indices + row['horizon']
                np.testing.assert_array_equal(runs[left], runs[right])
                self.assertTrue(np.all(left >= 0))
                if partition == 'train':
                    self.assertTrue(np.all(right < self.report.split))
                else:
                    self.assertTrue(np.all(left >= self.report.split))
                same_run = runs[indices[1:]] == runs[indices[:-1]]
                self.assertTrue(np.all(left[1:][same_run] > right[:-1][same_run]))

    def test_holdout_cannot_fit_templates_or_choose_the_direction(self):
        changed = self.minutes.copy()
        boundary = self.report.frame.index[self.report.split]
        mask = changed.index >= boundary
        changed.loc[mask, 'price'] = -changed.loc[mask, 'price'] * 3
        other = build_report(changed, max_lag=8, slot=60, max_ticks=4, max_streak=5)
        original = {r['id']: r for r in self.report.rows}
        for row in other.rows:
            self.assertEqual(row['direction'], original[row['id']]['direction'])
            self.assertEqual(row['train_samples'], original[row['id']]['train_samples'])
            self.assertEqual(row['train_accuracy'], original[row['id']]['train_accuracy'])
        for before, after in zip(self.report.rules, other.rules):
            if 'template' in before:
                np.testing.assert_allclose(before['template'], after['template'])

    def test_nonfinite_prices_are_removed_and_missing_minutes_are_not_filled(self):
        index = pd.to_datetime(['2026-11-24T23:00Z', '2026-11-24T23:01Z',
                                '2026-11-24T23:02Z', '2026-11-24T23:03Z'])
        frame = prepare_minutes(pd.DataFrame({'price': [1, 1.01, np.inf, 1.05]}, index=index), .01)
        self.assertEqual(len(frame), 3)
        self.assertEqual(frame.position.tolist(), [0, 1, 0])
        self.assertEqual(frame.remaining.tolist(), [1, 0, 0])
        self.assertTrue(np.isnan(frame.change.iloc[-1]))

    def test_flat_outcomes_remain_in_the_probability_denominator(self):
        values = probabilities([1, -2, 0, 0])
        self.assertEqual((values['up'], values['down'], values['flat']), (25, 25, 50))
        self.assertEqual(values['median'], 0)
        self.assertAlmostEqual(values['std'], np.std([1, -2, 0, 0], ddof=1))

    def test_multiple_testing_correction_matches_scipy_dependency_safe_method(self):
        pvalues = np.array([.00001, .04, .2, .01, 1., .04])
        np.testing.assert_allclose(adjusted_probabilities(pvalues), false_discovery_control(pvalues, method='by'))

    def test_general_market_drift_alone_is_not_supported_evidence(self):
        minutes = self.minutes.copy()
        minutes['price'] = np.tile(np.arange(180), 90) * .01 + 10
        report = build_report(minutes, max_lag=2, slot=60, max_ticks=2, max_streak=3)
        self.assertTrue(any(r['accuracy'] == 100 for r in report.rows))
        self.assertFalse(any(r['supported'] for r in report.rows))

    def test_many_positive_days_are_not_evidence_when_average_lift_is_negligible(self):
        self.assertGreater(session_evidence([.1] * 19 + [-.9] * 2), .4)
        self.assertEqual(session_evidence([.1] * 5), 1.)

    def test_independent_random_changes_do_not_create_supported_patterns_in_fixture(self):
        minutes = self.minutes.copy()
        random = np.random.default_rng(13)
        minutes['price'] = np.cumsum(random.choice([-1., 0., 1.], len(minutes))) * .01
        report = build_report(minutes, max_lag=8, slot=60, max_ticks=4, max_streak=5)
        self.assertFalse(any(r['supported'] for r in report.rows))

    def test_heatmap_cell_lookup_works_without_customdata(self):
        from dashboard_components.intraday_research import clicked_pattern
        row = next(r for r in self.report.rows if r['method'] == 'conditional' and r['horizon'] == 3)
        selected = clicked_pattern(self.report, 'conditional', 3, row['side'],
                                   {'x': f"{row['duration']} candles", 'y': f"{row['threshold']} ticks"})
        self.assertEqual(selected['id'], row['id'])

    def test_shape_plot_and_outcome_chart_use_held_out_paths(self):
        for method in METHODS:
            figure = method_figure(self.report, method)
            self.assertIsNotNone(figure.to_json())
        row = next(r for r in self.report.rows if r['samples'] > 0 and r['horizon'] == 3)
        offsets, paths = self.report.paths(row)
        self.assertTrue(np.all(paths[:, offsets == 0] == 0))
        self.assertEqual(len(paths), row['samples'])
        figure = outcome_figure(self.report, row)
        mean_trace = next(t for t in figure.data if t.name == 'Average held-out outcome')
        self.assertAlmostEqual(mean_trace.y[-1], row['mean'])
        self.assertEqual(mean_trace.customdata[-1], row['horizon'])

    def test_historical_matching_reference_is_labelled_when_latest_does_not_match(self):
        report = copy(self.report)
        report.rows = [{**row, 'active': False} for row in self.report.rows]
        row = next(r for r in report.rows if r['method'] == 'matching' and r['samples'])
        figure = method_figure(report, 'matching', horizon=row['horizon'], window=row['window'])
        reference = next(t for t in figure.data if t.name == 'Discovery reference pattern')
        self.assertEqual(reference.y[-1], 0)
        self.assertIn('historical example', figure.layout.title.text)

    def test_short_history_and_invalid_parameters_fail_clearly(self):
        with self.assertRaisesRegex(ValueError, '8 trading sessions'):
            build_report(research_minutes(sessions=3), max_lag=2)
        for kwargs in ({'tick': 0}, {'max_lag': 121}, {'slot': 20}, {'similarity': 1.1}, {'max_streak': 11}):
            with self.subTest(kwargs=kwargs), self.assertRaises((ValueError, TypeError)):
                build_report(self.minutes, **kwargs)


if __name__ == '__main__':
    unittest.main()
