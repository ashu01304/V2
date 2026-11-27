import unittest
from copy import deepcopy

import pandas as pd

from dashboard_components.seac_experiment import complete_alternative, side_point
from market_data.live_pricing import available_constructions, vector
from market_data.structure_parser import parse


class CompleteAlternativeTests(unittest.TestCase):
    def setUp(self):
        now = pd.Timestamp.now(tz='UTC')
        self.config = dict(product='CL', expiry=(now + pd.Timedelta(days=30)).date().isoformat(),
                           reference_day=now.date().isoformat(), view='level', flags=[], points=[])
        self.alternative = dict(fresh=True, bid=999, ask=1000, components=[
            dict(tt_id='first', weight=1, bid=.75, ask=.76, timestamp=now.isoformat()),
            dict(tt_id='second', weight=-1, bid=.69, ask=.70, timestamp=now.isoformat())])

    def test_reprices_complete_construction_using_opposite_side_for_negative_weight(self):
        result = complete_alternative(self.alternative)
        self.assertAlmostEqual(result['bid'], .05)
        self.assertAlmostEqual(result['ask'], .07)

    def test_missing_either_side_on_any_leg_hides_both_bands(self):
        for index in (0, 1):
            for side in ('bid', 'ask'):
                with self.subTest(index=index, side=side):
                    alternative = deepcopy(self.alternative)
                    alternative['components'][index][side] = None
                    for band in ('bid', 'ask'):
                        point = side_point(self.config, {'alternatives': [alternative]}, band)
                        self.assertEqual(point['y'], [])

    def test_stale_leg_cannot_be_hidden_by_fresh_aggregate_timestamp(self):
        alternative = deepcopy(self.alternative)
        alternative['timestamp'] = pd.Timestamp.now(tz='UTC').isoformat()
        alternative['components'][1]['timestamp'] = (pd.Timestamp.now(tz='UTC') - pd.Timedelta(minutes=3)).isoformat()
        self.assertIsNone(complete_alternative(alternative))

    def test_missing_components_or_empty_book_is_excluded(self):
        self.assertIsNone(complete_alternative({'bid': 1, 'ask': 2}))
        alternative = deepcopy(self.alternative)
        alternative['components'][0]['ask_size'] = 0
        self.assertIsNone(complete_alternative(alternative))

    def test_incomplete_alternative_cannot_expand_valid_range(self):
        incomplete = deepcopy(self.alternative)
        incomplete['components'][1]['ask'] = None
        point = side_point(self.config, {'alternatives': [self.alternative, incomplete]}, 'bid')
        self.assertTrue(point['y'])
        for price in point['y']:
            self.assertAlmostEqual(price, .05)
        self.assertIn('1 constructions', point['hover'][0])

    def test_manager_publishes_only_complete_paired_constructions(self):
        request = parse('CL V27 1MF')
        target = {'CL:' + code: weight for (product, code), weight in request.settlement_legs().items()}
        stamp = pd.Timestamp.now(tz='UTC').isoformat()
        entries = [
            ('first', vector('CL', [('V27', 1), ('X27', -1)]),
             dict(bid=.75, ask=.76, received_at=stamp)),
            ('second', vector('CL', [('X27', 1), ('Z27', -1)]),
             dict(bid=.69, ask=.70, received_at=stamp))]
        alternatives, _ = available_constructions(request, target, entries)
        self.assertEqual(len(alternatives), 1)
        self.assertAlmostEqual(alternatives[0]['bid'], .05)
        self.assertAlmostEqual(alternatives[0]['ask'], .07)
        entries[1][2]['ask'] = None
        alternatives, _ = available_constructions(request, target, entries)
        self.assertEqual(alternatives, [])


if __name__ == '__main__':
    unittest.main()
