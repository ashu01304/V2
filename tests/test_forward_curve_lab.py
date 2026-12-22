"""The curve lab reuses shared calculations and polls only live quotes."""

import unittest
from datetime import date
from unittest.mock import Mock, patch

import pandas as pd

from dash import no_update
import sharing_test_dashboard as lab


def fixture():
    points = [dict(label='F27', contract='F27-G27', price=1.),
              dict(label='G27', contract='G27-H27', price=None)]
    return dict(live=points, settlements=[dict(date=date, points=points)
                                        for date in ['2026-12-16', '2026-12-15']])


class ForwardCurveLabTests(unittest.TestCase):
    def test_no_curve_queries_until_selection_is_plotted(self):
        with patch.object(lab, 'ForwardCurve') as curve:
            with lab.app.server.test_client() as client:
                self.assertEqual(client.get('/health').get_json()['app'], 'forward-curve-lab')
                page = client.get('/_dash-layout').get_data(as_text=True)
                self.assertIn('curve-lab-months', page)
                self.assertNotIn('sharing-test', page)
                with client.get('/contract-selector-assets/selector.js') as response:
                    self.assertEqual(response.status_code, 200)
            figure, config, message, disabled, rows, columns, history, totals = lab.plot_curve(1, None)
            self.assertIsNone(config)
            self.assertTrue(disabled)
            self.assertIs(lab.refresh_prices(1, None), no_update)
            curve.assert_not_called()

    def test_exact_selected_structure_and_three_curves(self):
        with patch.object(lab, 'ForwardCurve') as curve:
            curve.return_value.calculate.return_value = fixture()
            figure, config, message, disabled, rows, columns, history, totals = lab.plot_curve(1, {'product':'CL-CO','expression':'2*F27-2*G27'})
            curve.return_value.calculate.assert_called_once_with('CL-CO', '2*F27-2*G27')
            curve.return_value.close.assert_called_once()
        self.assertEqual(len(figure.data), 7)
        self.assertEqual(figure.data[2].name, 'Live')
        self.assertIsNone(figure.data[2].y[1])
        self.assertEqual(config['contracts'], ['F27-G27','G27-H27'])
        self.assertEqual(config['revision'], figure.layout.meta['curve_revision'])
        self.assertFalse(disabled)
        self.assertEqual(figure.data[3].visible,'legendonly')
        self.assertEqual(figure.data[config['quadratic_trace']].visible,'legendonly')
        self.assertEqual(figure.data[config['endpoint_trace']].visible,'legendonly')
        self.assertEqual(figure.data[config['check_trace']].visible,'legendonly')

    def test_timer_reads_quotes_without_recalculating_curves(self):
        config = dict(product='CL', revision='revision', trace=2, neighbour_trace=3, quadratic_trace=4,
                      labels=['F27','G27'], contracts=['F27-G27','G27-H27'])
        with patch.object(lab, 'WorkflowLiveClient') as live, patch.object(lab, 'ForwardCurve') as curve:
            live.return_value.quotes.return_value = {'F27-G27':{'value':1.25}}
            result = lab.refresh_prices(1, config)
            self.assertEqual(result['y'], [1.25,None])
            self.assertEqual(result['neighbour_y'], [])
            self.assertEqual(result['revision'], 'revision')
            live.return_value.close.assert_called_once()
            curve.assert_not_called()
        chart_callback = next(row for row in lab.app._callback_list if 'curve-chart.figure' in row['output'])
        self.assertEqual(chart_callback['inputs'], [{'id':'curve-plot','property':'n_clicks'}])

    def test_neighbour_chords_and_signed_middle_deviation(self):
        result = lab.neighbour_lines(['Jan','Feb','Mar','Apr'], [10.,15.,12.,16.], ['A','B','C','D'])
        self.assertEqual(result['x'], ['Jan','Mar',None,'Feb','Apr',None])
        self.assertEqual(result['y'], [10.,12.,None,15.,16.,None])
        self.assertIn('Neighbour line: 11.00',result['hover'][1][1])
        self.assertIn('Price deviation: +4.0000',result['hover'][1][1])
        self.assertIn('Price deviation: -3.5000',result['hover'][2][1])
        self.assertAlmostEqual(result['rows'][0]['deviation'],4.)
        self.assertAlmostEqual(result['rows'][1]['deviation'],-3.5)
        self.assertEqual(result['rows'][1]['contract'],'C')
        self.assertEqual(result['hover'][0][1],'')
        for prices in [[10.,None,12.],[10.,float('nan'),12.],[10.,11.,None]]:
            missing=lab.neighbour_lines(['A','B','C'],prices,['A','B','C'])
            self.assertEqual(missing['x'],[])
            self.assertIsNone(missing['rows'][0]['deviation'])

    def test_contract_limit_applies_to_all_curves_and_live_polling(self):
        points=[dict(label=f'M{i}',contract=f'C{i}',price=float(i)) for i in range(6)]
        source=dict(live=points,settlements=[dict(date='2026-12-16',points=points)])
        with patch.object(lab,'ForwardCurve') as curve:
            curve.return_value.calculate.return_value=source
            figure,config,message,disabled,rows,columns,history,totals=lab.plot_curve(1,{'product':'CL','expression':'F27-G27'},3)
            self.assertEqual(config['contracts'],['C0','C1','C2'])
            self.assertEqual(list(figure.data[0].x),[0,1,2])
            self.assertEqual(len(rows),4)
            self.assertEqual(columns[1]['name'],'C0')
            self.assertEqual(rows[0]['contract_1'],0.)
            self.assertIsNone(rows[2]['contract_0'])
            self.assertEqual(len(source['live']),6)
            self.assertEqual(len(source['settlements'][0]['points']),6)
            curve.reset_mock()
            for count in [None,False,2,17,121,3.5,float('nan')]:
                result=lab.plot_curve(1,{'product':'CL','expression':'F27-G27'},count)
                self.assertIs(result[0],no_update)
            curve.assert_not_called()

    def test_quadratic_fits_use_four_consecutive_points_and_least_squares(self):
        fits=lab.quadratic_fits([1.,4.,9.,16.,25.],['A','B','C','D','E'])
        self.assertEqual(len(fits['windows']),2)
        self.assertEqual(len(fits['x']),52)
        self.assertIsNone(fits['x'][25])
        self.assertAlmostEqual(fits['x'][26],1.)
        for actual,expected in zip(fits['windows'][0]['coefficients'],[1.,2.,1.]):
            self.assertAlmostEqual(actual,expected)
        fits=lab.quadratic_fits([0.,0.,0.,1.],['A','B','C','D'])
        for actual,expected in zip(fits['windows'][0]['fitted'],[.05,-.15,.15,.95]):
            self.assertAlmostEqual(actual,expected)
        self.assertEqual(lab.quadratic_fits([1.,None,3.,4.,5.],list('ABCDE'))['windows'],[])
        self.assertEqual(lab.quadratic_fits([1.,2.,3.],list('ABC'))['windows'],[])

    def test_endpoint_quadratic_checks_unused_middle_and_breaks_equal_error_ties(self):
        result=lab.endpoint_quadratics([0.,0.,0.,1.],list('ABCD'))
        window=result['windows'][0]
        self.assertTrue(window['tied'])
        self.assertEqual(window['middle'],1)
        self.assertEqual(window['checked'],2)
        self.assertAlmostEqual(window['error'],-1/3)
        self.assertAlmostEqual(abs(window['candidate_errors'][0]),abs(window['candidate_errors'][1]))
        for position,price in [(0,0.),(1,0.),(3,1.)]:
            self.assertAlmostEqual(sum(value*position**(2-i) for i,value in enumerate(window['coefficients'])),price)
        self.assertEqual(result['check_x'],[2])
        self.assertEqual(result['check_hover'][0][2],'C')
        result=lab.endpoint_quadratics([1.,4.,9.,16.,25.],list('ABCDE'))
        self.assertEqual(len(result['windows']),2)
        for window in result['windows']:
            self.assertAlmostEqual(window['error'],0.)
        self.assertEqual(lab.endpoint_quadratics([1.,None,9.,16.],list('ABCD'))['windows'],[])
        self.assertEqual(lab.endpoint_quadratics([1.,4.,9.],list('ABC'))['windows'],[])

    def test_summary_sums_signed_errors_by_contract_and_method(self):
        prices=[0.,0.,0.,1.,4.]
        contracts=list('ABCDE')
        reference=lab.neighbour_lines(contracts,prices,contracts)
        fits=lab.quadratic_fits(prices,contracts)
        endpoints=lab.endpoint_quadratics(prices,contracts)
        table=lab.error_summary(contracts,reference,fits,endpoints)
        self.assertEqual(len(table['data']),4)
        self.assertEqual([column['name'] for column in table['columns'][1:]],contracts)
        line,quadratic,endpoint,total=table['data']
        self.assertEqual(line['method'],'Neighbour line')
        self.assertEqual(line['contract_2'],-.5)
        self.assertEqual(line['contract_3'],-1.)
        self.assertIsNone(line['contract_0'])
        for i,expected in enumerate([-.05,.1,0.,-.1,.05]):
            self.assertAlmostEqual(quadratic[f'contract_{i}'],expected)
        self.assertEqual(quadratic['contract_2'],0.)  # Opposite signed errors cancel.
        self.assertAlmostEqual(endpoint['contract_2'],-1/3)
        self.assertAlmostEqual(endpoint['contract_3'],-1/3)
        self.assertEqual(total['method'],'Total')
        for i in range(len(contracts)):
            parts=[row[f'contract_{i}'] for row in (line,quadratic,endpoint) if row[f'contract_{i}'] is not None]
            self.assertAlmostEqual(total[f'contract_{i}'],sum(parts))
        self.assertAlmostEqual(total['contract_2'],-.5-1/3)
        missing=lab.error_summary(contracts,{'rows':[]},{'windows':[]},{'windows':[]})
        self.assertTrue(all(row[f'contract_{i}'] is None for row in missing['data'] for i in range(5)))

    def test_previous_settlements_keep_contract_order_and_missing_quotes(self):
        contracts=['F27-G27','G27-H27','H27-J27','J27-K27']
        config=dict(product='CL',contracts=contracts,labels=list('ABCD'))
        previous=[dict(contract=contract,price=price) for contract,price in zip(contracts,[0.,0.,0.,1.])]
        older=[dict(contract=contracts[i],price=price) for i,price in [(3,1.),(2,1.),(0,0.)]]
        result=dict(settlements=[dict(date='2026-12-15',points=older),
                                 dict(date='2026-12-17',points=previous),
                                 dict(date='2026-12-16',points=list(reversed(previous)))])
        summaries=lab.settlement_summaries(result,config,as_of=date(2026,12,17))
        self.assertEqual([summary['date'] for summary in summaries],['2026-12-16','2026-12-15'])
        self.assertEqual(summaries[0]['columns'],summaries[1]['columns'])
        self.assertAlmostEqual(summaries[0]['data'][1]['contract_2'],-.15)
        self.assertAlmostEqual(summaries[0]['data'][2]['contract_2'],-1/3)
        self.assertAlmostEqual(summaries[0]['data'][3]['contract_2'],-.5-.15-1/3)
        self.assertIsNone(summaries[1]['data'][1]['contract_2'])
        self.assertIsNone(summaries[1]['data'][2]['contract_2'])

    def test_today_settlement_does_not_displace_day_before_previous(self):
        contracts=['F27-G27','G27-H27','H27-J27','J27-K27']
        config=dict(product='CL-CO',contracts=contracts,labels=list('ABCD'))
        result=dict(settlements=[dict(date='2026-12-17',points=[]),dict(date='2026-12-16',points=[])])
        curve=Mock()
        curve.db.settlement_dates.return_value=[date(2026,12,17),date(2026,12,16),date(2026,12,15)]
        curve.data.seac.return_value={'data':pd.DataFrame({'price':[1.]})}
        summaries=lab.settlement_summaries(result,config,curve,as_of=date(2026,12,17))
        self.assertEqual([item['date'] for item in summaries],['2026-12-16','2026-12-15'])
        self.assertEqual(curve.data.seac.call_count,4)
        for call in curve.data.seac.call_args_list:
            self.assertEqual(call.kwargs['start'],date(2026,12,15))
            self.assertEqual(call.kwargs['end'],date(2026,12,15))
        self.assertEqual(summaries[1]['data'][1]['contract_2'],0.)

    def test_total_chart_reads_total_rows_for_live_and_both_settlements(self):
        config=dict(product='CL',expression='F27-G27',contracts=list('ABCD'),revision='test')
        live={'data':[{'method':'Neighbour line','contract_0':999},
                      {'method':'Total','contract_0':None,'contract_1':1.,'contract_2':-2.,'contract_3':0.}]}
        histories=[dict(date='2026-12-16',data=[dict(method='Total',contract_1=.5)]),
                   dict(date='2026-12-15',data=[dict(method='Total',contract_2=-.25)])]
        figure=lab.totals_figure(config,live,histories)
        self.assertEqual(len(figure.data),3)
        self.assertEqual(list(figure.data[0].y),[None,1.,-2.,0.])
        self.assertEqual(list(figure.data[1].y),[None,.5,None,None])
        self.assertEqual(list(figure.data[2].y),[None,None,-.25,None])
        self.assertIn('2026-12-16',figure.data[1].name)
        self.assertIn('2026-12-15',figure.data[2].name)
        self.assertFalse(figure.data[0].connectgaps)
        self.assertEqual(figure.layout.meta['curve_revision'],'test')
        self.assertEqual(lab.total_values({},config['contracts']),[None]*4)


if __name__ == '__main__':
    unittest.main()
