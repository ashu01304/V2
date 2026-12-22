"""Forward curves exclude expired underlying legs before querying prices."""

import unittest
from unittest.mock import Mock, patch

import pandas as pd

from analysis.forward_curve import ForwardCurve, _settlement_cache
from market_data.structure_parser import month_code
from analysis.plotting import SeasonalityPlotter


class ForwardCurveExpiryTests(unittest.TestCase):
    def setUp(self):
        _settlement_cache.clear()
        self.live=Mock()
        self.live.client.live_resolver._call.return_value={'months':['Z26','F27','G27','H27','J27']}
        self.live.quotes.return_value={}
        self.database=Mock()
        self.database.settlement_dates.return_value=[]

    def calculate(self,product,expression='F27-G27',day='2026-12-17'):
        with patch('analysis.forward_curve.database_signature',return_value=None):
            curve=ForwardCurve(live=self.live,db=self.database)
            try:
                return curve.calculate(product,expression,as_of=day)
            finally:
                curve.close()

    def test_cl_december_is_expired_despite_current_delivery_month(self):
        result=self.calculate('CL')
        self.assertEqual(result['live'][0]['label'],'F27')
        requested=self.live.quotes.call_args.args[1]
        self.assertEqual(requested[0],'F27-G27')
        self.assertTrue(all('Z26' not in expression for expression in requested))
        self.assertTrue(all('Z26' not in text for text in self.live.replace.call_args.args[0]))

    def test_box_checks_earlier_brent_expiry_and_keeps_every_table_on_same_months(self):
        self.assertEqual(self.calculate('CL-CO')['live'][0]['label'],'G27')
        self.assertEqual(self.live.quotes.call_args.args[1][0],'G27-H27')
        self.assertEqual(self.calculate('CO')['live'][0]['label'],'G27')

    def test_expiry_day_inclusive_and_next_day_rolls_to_unexpired_contract(self):
        self.assertEqual(self.calculate('CL',day='2026-12-21')['live'][0]['label'],'F27')
        self.assertEqual(self.calculate('CL',day='2026-12-22')['live'][0]['label'],'G27')

    def test_expiry_checked_for_all_legs_not_only_anchor(self):
        with patch('analysis.forward_curve.OfficialExpiryLookup') as lookup:
            lookup.return_value.get.side_effect=lambda product,code: '2026-12-01' if code=='H27' else '2027-12-01'
            result=self.calculate('CL','F27-2*G27+H27')
        self.assertEqual([point['label'] for point in result['live']],['Z26'])

    def test_previous_settlement_curves_use_the_same_unexpired_contracts(self):
        self.database.settlement_dates.return_value=['2026-12-16','2026-12-15']
        with patch('analysis.forward_curve.DataClient') as client:
            client.return_value.seac.return_value={'data':pd.DataFrame({'price':[1.]})}
            result=self.calculate('CL')
        labels=[point['label'] for point in result['live']]
        self.assertEqual(labels[0],'F27')
        for settlement in result['settlements']:
            self.assertEqual([point['label'] for point in settlement['points']],labels)
        for call in client.return_value.seac.call_args_list:
            self.assertNotIn('Z26',call.args[0])

    def test_next_sixteen_limit_is_applied_before_quotes_and_settlements(self):
        self.live.client.live_resolver._call.return_value={'months':[month_code(2026*12+11+i) for i in range(40)]}
        self.database.settlement_dates.return_value=['2026-12-16','2026-12-15']
        with patch('analysis.forward_curve.DataClient') as client:
            client.return_value.seac.return_value={'data':pd.DataFrame({'price':[1.]})}
            result=self.calculate('CL')
        self.assertEqual(len(result['live']),16)
        self.assertEqual(result['live'][0]['label'],'F27')
        self.assertEqual(result['live'][-1]['label'],'J28')
        self.assertEqual(len(self.live.quotes.call_args.args[1]),16)
        self.assertEqual(len(self.live.replace.call_args.args[0]),16)
        self.assertEqual(client.return_value.seac.call_count,32)
        self.assertTrue(all(len(item['points'])==16 for item in result['settlements']))

    def test_shared_plotter_caps_all_curves_to_the_same_sixteen_contracts(self):
        points=[dict(label=month_code(2027*12+i),contract=f'{month_code(2027*12+i)}-{month_code(2027*12+i+1)}',price=1.)
                for i in range(30)]
        result=dict(live=points,settlements=[dict(date='2026-12-16',points=points)])
        figure=SeasonalityPlotter().build_forward_curve_figure(result,'CL','F27-G27')
        self.assertTrue(all(len(trace.x)==16 for trace in figure.data))
        self.assertEqual(list(figure.data[-1].x),[point['label'] for point in points[:16]])


if __name__=='__main__':
    unittest.main()
