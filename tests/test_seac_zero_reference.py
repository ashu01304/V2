"""Rebasing uses observed prices consistently without modifying cached history."""
import unittest
from unittest.mock import patch

import pandas as pd

from dashboard_components.seac_experiment import (
    live_config, live_coordinates, prepare_result, statistics_source, zero_baseline, zero_reference,
)


class ZeroReferenceTests(unittest.TestCase):
    def setUp(self):
        self.base = {'window_bounds': [-4, 0], 'series': {
            2026: pd.DataFrame({'value': [1., 3., 6.], 'date': pd.bdate_range('2026-11-20', periods=3)},
                               index=[-4, -2, 0]),
            2027: pd.DataFrame({'value': [10., 13., 20.], 'date': pd.bdate_range('2027-11-19', periods=3)},
                               index=[-4, -1, 0])}}

    def test_each_year_rebases_to_its_observed_value_at_the_bar(self):
        result = prepare_result(self.base, {2026, 2027}, [], 90, 'overlay', ['zero'], -2)
        self.assertEqual(result['series'][2026].value.tolist(), [-2., 0., 3.])
        self.assertEqual(result['series'][2027].value.tolist(), [-3., 0., 7.])
        self.assertEqual(result['baseline_days'], {2026: -2, 2027: -1})
        source = statistics_source(self.base, result, ['zero'])
        self.assertEqual(source[2027].dropna().tolist(), [-3., 0., 7.])
        self.assertEqual(self.base['series'][2027].value.tolist(), [10., 13., 20.])

    def test_moving_reference_recalculates_from_original_prices_and_off_restores_them(self):
        for position, expected in [(-4, [0., 3., 10.]), (0, [-10., -7., 0.]), (-4, [0., 3., 10.])]:
            result = prepare_result(self.base, {2027}, [], 90, 'overlay', ['zero'], position)
            self.assertEqual(result['series'][2027].value.tolist(), expected)
        result = prepare_result(self.base, {2027}, [], 90, 'overlay', [], -2)
        self.assertEqual(result['series'][2027].value.tolist(), [10., 13., 20.])

    def test_missing_days_use_nearest_observation_with_earlier_ties(self):
        self.assertEqual(zero_baseline(pd.Series([1., 5.], index=[-4, 0]), -2), (1., -4))
        self.assertEqual(zero_reference(None, [-4, 2], -1), -1)
        self.assertEqual(zero_reference(99, [-4, 2], -1), 2)
        self.assertEqual(zero_reference(-99, [-4, 2], -1), -4)
        with self.assertRaises(ValueError):
            zero_reference(float('nan'), [-4, 2], 0)

    def test_live_price_uses_same_baseline_as_settlements_and_candles(self):
        now = pd.Timestamp('2026-11-26T12:00Z')
        base = {'series': {2027: pd.DataFrame({
            'date': pd.to_datetime(['2026-11-23', '2026-11-24']), 'value': [10., 13.]}, index=[-4, -3])}}
        result = {'series': base['series'], 'window_bounds': [-10, 10], 'baselines': {2027: 13.}}
        with patch('dashboard_components.seac_experiment.OfficialExpiryLookup') as expiry:
            expiry.return_value.get.return_value = pd.Timestamp('2026-11-27')
            config = live_config(base, result, 'CL', 'F27-G27', 90, 'overlay', ['zero'])
        with patch('dashboard_components.seac_experiment.pd.Timestamp.now', return_value=now):
            x, y = live_coordinates(config, {'value': 15., 'timestamp': now.isoformat()})
        self.assertEqual(config['zeroBaseline'], 13.)
        self.assertEqual(y, [2.])


if __name__ == '__main__':
    unittest.main()
