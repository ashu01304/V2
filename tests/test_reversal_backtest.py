"""Immediate N-tick entries, causal risk sizing, exits, filters and statistics."""
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from analysis.reversal_backtest import backtest_threshold_moves
import intraday_dashboard as dashboard


class ThresholdBacktestTests(unittest.TestCase):
    path = [0, 3, 5, 8, 6, 3, 0, -2, 0, 3, 6, 4, 1]

    def run_prices(self, ticks, cost=0, minimum=5, pullback=1, side='both'):
        prices = np.asarray(ticks, dtype=float) * .01 + 70
        times = pd.date_range('2026-12-07T09:00Z', periods=len(prices), freq='min')
        return backtest_threshold_moves(times, prices, .01, minimum, pullback, cost, side)

    def test_long_short_and_both_filter_entries_and_statistics(self):
        for side, count, closed, filtered in [('both', 4, 3, 0), ('long', 2, 1, 2), ('short', 2, 2, 2)]:
            with self.subTest(side=side):
                report = self.run_prices(self.path, side=side)
                self.assertEqual(len(report['trades']), count)
                self.assertEqual(report['summary']['closed_trades'], closed)
                self.assertEqual(report['summary']['filtered_signals'], filtered)
                self.assertEqual(report['summary']['trade_side'], side)
                if side != 'both':
                    self.assertTrue(all(trade['direction'].lower() == side for trade in report['trades']))

    def test_five_tick_rise_immediately_shorts_and_five_tick_fall_immediately_longs(self):
        report = self.run_prices([0, 3, 5])
        trade, = report['trades']
        self.assertEqual((trade['direction'], trade['entry_index'], trade['status']), ('Short', 2, 'OPEN'))
        self.assertAlmostEqual(trade['trigger_change_ticks'], 5)
        self.assertAlmostEqual(trade['risk_ticks'], 2.5)
        self.assertAlmostEqual(trade['target_price'], 70.025)
        self.assertAlmostEqual(trade['stop_price'], 70.075)
        long, = self.run_prices([0, -3, -5])['trades']
        self.assertEqual(long['direction'], 'Long')

    def test_risk_is_fixed_at_entry_and_does_not_use_a_later_extreme(self):
        trade, = self.run_prices([0, 5, 20])['trades']
        self.assertAlmostEqual(trade['risk_ticks'], 2.5)
        self.assertEqual(trade['entry_index'], 1)
        self.assertAlmostEqual(trade['gross_ticks'], -15)

    def test_causality_matches_every_prefix(self):
        full = self.run_prices(self.path)
        entries = [t['entry_index'] for t in full['trades']]
        self.assertEqual(entries, [2, 5, 9, 12])
        for count in range(1, len(self.path) + 1):
            report = self.run_prices(self.path[:count])
            self.assertEqual([t['entry_index'] for t in report['trades']], [i for i in entries if i < count])
            for trade in report['trades']:
                original = next(t for t in full['trades'] if t['entry_index'] == trade['entry_index'])
                self.assertAlmostEqual(trade['risk_ticks'], original['risk_ticks'])

    def test_observed_entry_and_exit_overshoots(self):
        target, = self.run_prices([0, 6, 2])['trades']
        self.assertEqual(target['status'], 'TP')
        self.assertAlmostEqual(target['entry_price'], 70.06)
        self.assertAlmostEqual(target['risk_ticks'], 3)
        self.assertAlmostEqual(target['gross_ticks'], 4)
        stopped, = self.run_prices([0, 6, 10])['trades']
        self.assertEqual(stopped['status'], 'SL')
        self.assertAlmostEqual(stopped['gross_ticks'], -4)

    def test_one_trade_per_run_and_no_same_observation_exit(self):
        report = self.run_prices([0, 5, 8, 10, 15])
        self.assertEqual(len(report['trades']), 1)
        self.assertEqual(report['trades'][0]['exit_index'], 2)
        self.assertEqual(report['summary']['signals'], 1)

    def test_open_positions_skip_new_signals_and_filters_do_not_occupy_positions(self):
        path = [0, 40, 38, 30, 36, 30, 18]
        both = self.run_prices(path)
        self.assertEqual(both['summary']['signals'], 4)
        self.assertEqual(both['summary']['skipped_signals'], 3)
        self.assertEqual(len(both['trades']), 1)
        shorts = self.run_prices(path, side='long')
        self.assertEqual(shorts['trades'][0]['entry_index'], 3)
        self.assertEqual(len(shorts['trades']), 2)
        self.assertEqual(shorts['summary']['filtered_signals'], 2)
        self.assertEqual(shorts['summary']['skipped_signals'], 0)

    def test_n_crossing_does_not_wait_for_a_larger_k(self):
        report = self.run_prices([0, 5, 8, 3], pullback=20)
        self.assertEqual([t['entry_index'] for t in report['trades']], [1, 3])
        self.assertEqual([t['direction'] for t in report['trades']], ['Short', 'Long'])

    def test_costs_marked_equity_and_closed_trade_statistics(self):
        summary = self.run_prices(self.path, cost=1)['summary']
        self.assertEqual(summary['closed_trades'], 3)
        self.assertEqual(summary['open_trades'], 1)
        self.assertAlmostEqual(summary['net_ticks'], -12)
        self.assertAlmostEqual(summary['expectancy_ticks'], -4)
        self.assertAlmostEqual(summary['average_r'], -1.6)
        self.assertAlmostEqual(summary['unrealized_ticks'], -1)
        self.assertAlmostEqual(summary['marked_equity_ticks'], -13)
        self.assertAlmostEqual(summary['max_drawdown_ticks'], 13)
        self.assertEqual(summary['profit_factor'], 0.)

    def test_gaps_do_not_create_signals_but_open_trades_can_exit_after_gap(self):
        times = pd.to_datetime(['2026-12-07T09:00Z', '2026-12-07T10:00Z'])
        self.assertEqual(backtest_threshold_moves(times, [0., 8.], 1.)['trades'], [])
        times = pd.to_datetime(['2026-12-07T09:00Z', '2026-12-07T09:01Z', '2026-12-08T09:00Z'])
        trade, = backtest_threshold_moves(times, [0., 5., 8.], 1.)['trades']
        self.assertEqual(trade['status'], 'SL')
        self.assertAlmostEqual(trade['gross_ticks'], -3)

    def test_no_signals_and_invalid_parameters(self):
        report = self.run_prices([0, 0, 0])
        self.assertIsNone(report['summary']['win_rate'])
        self.assertEqual(report['summary']['max_drawdown_ticks'], 0)
        for kwargs in [{'minimum': 0}, {'cost': -1}, {'side': 'invalid'}]:
            with self.assertRaises(ValueError):
                self.run_prices([0, 5, 8], **kwargs)

    def test_dashboard_is_plain_price_plot_without_entry_logic(self):
        prices = np.asarray(self.path, dtype=float) * .01 + 70
        times = pd.date_range('2026-12-07T09:00Z', periods=len(prices), freq='min')
        frame = pd.DataFrame({'price': prices}, index=times)
        with patch.object(dashboard, 'session_window', return_value=(times[0].normalize(), times[-1])), \
             patch.object(dashboard, 'load_session_minutes', return_value=frame) as loader:
            figure = dashboard.plot_contract({'product': 'CL', 'expression': 'F27'}, 1)
        loader.assert_called_once()
        self.assertEqual([trace.name for trace in figure.data], ['Minute price'])
        self.assertNotIn('adaptive_moves', figure.layout.meta)
        client = dashboard.app.server.test_client()
        page = client.get('/').get_data(as_text=True)
        self.assertNotIn('adaptive_hover.js', page)
        layout = client.get('/_dash-layout').get_data(as_text=True)
        self.assertIn('backtest-trade-side', layout)
        self.assertIn('backtest-cost-ticks', layout)
        for removed in ['adaptive-minimum-ticks', 'allowed-pullback-ticks', 'adaptive-hover-info', 'backtest-report']:
            self.assertNotIn(removed, layout)


if __name__ == '__main__':
    unittest.main()
