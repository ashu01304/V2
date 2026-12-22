"""Forward-curve movie: historical prices, calendar alignment and missing observations."""
import unittest
from unittest.mock import patch

import pandas as pd
from dash import no_update
from dashboard_components.dashboard_links import structure_query

import forward_curve_playback as movie
from market_data.database import MasterDatabase
from tests.helpers import memory_reader


class PlaybackLinkTests(unittest.TestCase):
    def test_exact_structure_and_contract_count_round_trip(self):
        for product, expression in [('CL','F27-G27'),('CL-CO','2*F27-4*G27+2*H27'),('NG','F27')]:
            query=structure_query(product,expression)+'&contracts=12'
            linked=movie.read_playback_link(query)
            self.assertEqual(linked,dict(product=product,expression=expression,contracts=12))
            selected,load,horizon,pending,timeframe,error=movie.load_playback_link(query)
            self.assertEqual(selected,product)
            self.assertEqual(load['expression'],expression)
            self.assertFalse(load['open_editor'])
            self.assertEqual(horizon,12)
            selection={'product':product,'expression':expression}
            clicks,token=movie.load_linked_curve(selection,pending,'daily',None,0)
            self.assertEqual(clicks,1)
            self.assertEqual(token,pending['token'])
            self.assertEqual(movie.load_linked_curve(selection,pending,'daily',token,1),(no_update,no_update))
            if expression=='F27':
                self.assertEqual(timeframe,'daily')
                self.assertEqual(movie.load_linked_curve(selection,pending,'5min',None,0),(no_update,no_update))

    def test_empty_invalid_and_unmatched_links_do_not_load(self):
        self.assertIsNone(movie.read_playback_link(''))
        self.assertEqual(movie.load_playback_link(''),(no_update,)*6)
        for count in ['0','17','121','3.5','bad']:
            response=movie.load_playback_link(structure_query('CL','F27-G27')+'&contracts='+count)
            self.assertIn('Cannot open playback link',response[-1])
            self.assertIs(response[0],no_update)
        response=movie.load_playback_link(structure_query('INVALID','F27-G27'))
        self.assertIn('Cannot open playback link',response[-1])
        pending={'product':'CL','expression':'F27-G27','token':'linked'}
        for selection in [None,{'product':'CO','expression':'F27-G27'},{'product':'CL','expression':'G27-H27'}]:
            self.assertEqual(movie.load_linked_curve(selection,pending,'daily',None,0),(no_update,no_update))


class CurveMovieTests(unittest.TestCase):
    def setUp(self):
        self.database = MasterDatabase(':memory:')
        self.addCleanup(self.database.close)
        self.days = pd.to_datetime(['2026-11-26','2026-11-27','2026-11-30','2026-12-01','2026-12-02'])
        self.codes = ['Z26','F27','G27','H27','J27','K27','M27']
        rows = []
        for product,base,slope in [('CL',70.,1.),('CO',65.,.3)]:
            for d,day in enumerate(self.days):
                for i,code in enumerate(self.codes):
                    rows.append(dict(symbol=product,contract_code=code,trading_date=day.date(),price=base+i*i*slope+d*.1*(i+1)))
        self.database.save_settlements(pd.DataFrame(rows))
        self.reader = memory_reader(self.database._connection)

    def load(self,product='CL',kind='MS',gap=1,start='2026-11-30',end='2026-12-02',horizon=3):
        return movie.load_curve_movie(product,kind,gap,start,end,horizon,database=self.reader)

    def test_daily_curves_include_two_prior_actual_trading_dates(self):
        data = self.load()
        self.assertEqual(data['dates'],['2026-11-30','2026-12-01','2026-12-02'])
        self.assertEqual(data['history_dates'][:2],['2026-11-26','2026-11-27'])
        row,front = data['frame_rows'][0],data['fronts'][0]
        self.assertEqual(row,2)
        self.assertEqual(data['anchors'][front],'F27')
        self.assertEqual(data['expressions'][front],'F27-G27')
        self.assertAlmostEqual(data['values'][row][front],-3.2)
        self.assertAlmostEqual(data['values'][row-1][front],-3.1)
        self.assertAlmostEqual(data['values'][row-2][front],-3.)

    def test_box_uses_same_cl_minus_co_settlements_and_fly_weights(self):
        data = self.load('CL-CO','MF')
        row,front = data['frame_rows'][0],data['fronts'][0]
        self.assertEqual(data['expressions'][front],'F27-2*G27+H27')
        self.assertAlmostEqual(data['values'][row][front],1.4)

    def test_shared_selector_weights_and_spacing_are_shifted_without_changes(self):
        data = movie.load_curve_movie('CL','MS',1,'2026-11-30','2026-12-02',3,database=self.reader,
                                     expression='2*F27-2*H27')
        row,front = data['frame_rows'][0],data['fronts'][0]
        self.assertEqual(data['expressions'][front],'2*F27-2*H27')
        self.assertAlmostEqual(data['values'][row][front],-16.8)
        self.assertEqual(data['structure'],'2*F27-2*H27')
        with self.assertRaises(ValueError):
            movie.load_curve_movie('CL','MS',1,'2026-11-30','2026-12-02',3,database=self.reader,expression='CO F27 1MS')

    def test_gaps_are_not_filled_and_weekends_are_not_frames(self):
        self.database._connection.execute("DELETE FROM seac_settlements WHERE symbol='CL' AND contract_code='G27' AND trading_date='2026-12-01'")
        data = self.load(kind='OUT',start='2026-11-27',end='2026-12-02',horizon=4)
        self.assertNotIn('2026-11-28',data['dates'])
        self.assertNotIn('2026-11-29',data['dates'])
        row = data['history_dates'].index('2026-12-01')
        column = data['anchors'].index('G27')
        self.assertIsNone(data['values'][row][column])

    def test_expired_contracts_disappear_without_shifting_months(self):
        class Expiries:
            def get(self,product,code):
                return pd.Timestamp('2026-11-20') if code=='Z26' else pd.Timestamp('2026-11-30') if code=='F27' else None
        with patch.object(movie,'OfficialExpiryLookup',return_value=Expiries()):
            data = self.load()
        self.assertEqual(data['anchors'][data['fronts'][0]],'F27')
        self.assertEqual(data['anchors'][data['fronts'][1]],'F27')
        self.assertEqual(len(set(data['fronts'])),1)
        expired_row = data['frame_rows'][1]
        self.assertIsNone(data['values'][expired_row][data['anchors'].index('F27')])
        self.assertIsNotNone(data['values'][expired_row][data['anchors'].index('G27')])
        for index,row in enumerate(data['frame_rows']):
            front = data['fronts'][index]
            for earlier in range(max(0,row-2),row+1):
                for value in data['values'][earlier][front:front+data['horizon']]:
                    if value is not None:
                        self.assertLess(data['y_range'][0],value)
                        self.assertGreater(data['y_range'][1],value)

    def test_missing_front_quote_does_not_create_an_artificial_roll(self):
        self.database._connection.execute("DELETE FROM seac_settlements WHERE symbol='CL' AND contract_code='F27' AND trading_date='2026-12-01'")
        data = self.load(kind='OUT')
        self.assertTrue(all(data['anchors'][front]=='F27' for front in data['fronts']))
        row = data['history_dates'].index('2026-12-01')
        self.assertIsNone(data['values'][row][data['anchors'].index('F27')])

    def test_validation_single_frame_and_empty_range(self):
        self.assertEqual(len(self.load(start='2026-12-01',end='2026-12-01')['dates']),1)
        for args in [('CL','MS',0,'2026-12-01','2026-12-02',3),('CL','MS',1,'2026-12-02','2026-12-01',3),
                     ('CL','MS',1,'2026-12-01','2026-12-02',121),('BOX','MS',1,'2026-12-01','2026-12-02',3)]:
            with self.assertRaises(ValueError): movie.validate_settings(*args)
        with self.assertRaises(ValueError): self.load(start='2026-11-28',end='2026-11-29')

    def test_default_horizon_includes_sixteen_active_contracts_after_expired_months(self):
        codes=[movie.month_code(movie.ordinal('Z26')+i) for i in range(24)]
        self.database.save_settlements(pd.DataFrame([
            dict(symbol='CL',contract_code=code,trading_date=pd.Timestamp('2026-12-01').date(),price=70.+i)
            for i,code in enumerate(codes)]))
        data=movie.load_curve_movie('CL','MS',1,'2026-12-01','2026-12-01',database=self.reader)
        self.assertEqual(data['horizon'],16)
        row,front=data['frame_rows'][0],data['fronts'][0]
        self.assertEqual(data['anchors'][front],'F27')
        self.assertEqual(len(data['values'][row][front:front+16]),16)
        self.assertTrue(all(value is not None for value in data['values'][row][front:front+16]))
        with self.assertRaises(ValueError):
            movie.load_curve_movie('CL','MS',1,'2026-12-01','2026-12-01',17,database=self.reader)


class IntradayCurvePlaybackTests(unittest.TestCase):
    def setUp(self):
        expiries = patch.object(movie,'OfficialExpiryLookup')
        expiries.start().return_value.get.return_value = None
        self.addCleanup(expiries.stop)
        self.database = MasterDatabase(':memory:')
        self.addCleanup(self.database.close)
        self.reader = memory_reader(self.database._connection)
        self.times = pd.to_datetime(['2026-11-30T23:49Z','2026-11-30T23:54Z','2026-11-30T23:59Z',
            '2026-12-01T09:01Z','2026-12-01T09:04Z','2026-12-01T09:05Z','2026-12-01T09:11Z',
            '2026-12-01T09:31Z','2026-12-01T23:59Z','2026-12-02T00:01Z'])
        names = ['CLF27-G27','CLG27-H27','CLH27-J27','LCOF7-G7','LCOG7-H7','LCOH7-J7']
        self.database.register_spreads(names)
        for i,name in enumerate(names):
            base = 1.+i*.2 if i<3 else .4+(i-3)*.1
            frame = pd.DataFrame({'timestamp':self.times,'instrument':name,
                                  'price':[base+j*(.01 if i<3 else .005) for j in range(len(self.times))]})
            if name == 'CLG27-H27':
                frame = frame.drop(index=[4,5,6])
            self.database.save_spreads(frame)

    def load(self,timeframe='5min',product='CL',expression='F27-G27'):
        return movie.load_curve_movie(product,'MS',1,'2026-12-01','2026-12-01',3,database=self.reader,
                                      expression=expression,timeframe=timeframe)

    def test_interval_closes_use_only_past_quotes_and_show_actual_quote_times(self):
        # Intraday playback must not depend on settlement history being present.
        with patch.object(self.reader,'settlement_dates',side_effect=AssertionError('Settlement lookup used')):
            data = self.load()
        self.assertEqual(data['source'],'Stored minute prices')
        row = data['history_dates'].index('2026-12-01 09:05 GMT')
        first,second = data['anchors'].index('F27'),data['anchors'].index('G27')
        self.assertAlmostEqual(data['values'][row][first],1.05)
        self.assertAlmostEqual(data['values'][row][second],1.23)
        self.assertEqual(data['quote_times'][row][second],int(pd.Timestamp('2026-12-01T09:01Z').timestamp()))
        for i,label in enumerate(data['history_dates']):
            close = pd.Timestamp(label).timestamp()
            for quote in data['quote_times'][i]:
                if quote is not None:
                    self.assertLessEqual(quote,close)
                    self.assertGreater(quote,close-5*60)

    def test_empty_bins_remain_missing_and_do_not_change_front_contract(self):
        data = self.load()
        row = data['history_dates'].index('2026-12-01 09:15 GMT')
        column = data['anchors'].index('G27')
        self.assertIsNone(data['values'][row][column])
        self.assertIsNone(data['quote_times'][row][column])
        self.assertNotIn('2026-12-01 09:20 GMT',data['dates'])
        self.assertTrue(all(data['anchors'][front]=='F27' for front in data['fronts']))

    def test_last_interval_includes_end_day_quotes_but_not_next_day_prices(self):
        data = self.load()
        self.assertEqual(data['dates'][-1],'2026-12-02 00:00 GMT')
        row = data['frame_rows'][-1]
        column = data['anchors'].index('F27')
        self.assertAlmostEqual(data['values'][row][column],1.08)
        self.assertEqual(data['quote_times'][row][column],int(pd.Timestamp('2026-12-01T23:59Z').timestamp()))

    def test_all_timeframes_and_box_calendar_alignment(self):
        for timeframe in ['1min','5min','10min','15min','30min','60min']:
            with self.subTest(timeframe=timeframe):
                data = self.load(timeframe)
                self.assertTrue(data['dates'])
                self.assertEqual(data['timeframe'],timeframe)
        data = self.load(product='CL-CO')
        row = data['history_dates'].index('2026-12-01 09:05 GMT')
        column = data['anchors'].index('F27')
        self.assertAlmostEqual(data['values'][row][column],1.05-.425)
        with self.assertRaises(ValueError):self.load('2min')
        with self.assertRaisesRegex(ValueError,'Daily settlement'):
            self.load(expression='F27')

    def test_repeated_london_hour_remains_two_distinct_frames(self):
        times = pd.to_datetime(['2026-10-25T00:30Z','2026-10-25T01:30Z'])
        self.database.save_spreads(pd.DataFrame({'timestamp':times,'instrument':'CLF27-G27','price':[1.,2.]}))
        data = movie.load_curve_movie('CL','MS',1,'2026-10-25','2026-10-25',6,database=self.reader,
                                      expression='F27-G27',timeframe='1min')
        self.assertEqual(data['dates'],['2026-10-25 01:30 BST','2026-10-25 01:30 GMT'])

    def test_fly_uses_past_leg_quotes_with_bounded_age_and_provenance(self):
        def load(age):
            return movie.load_curve_movie('CL','MF',1,'2026-12-01','2026-12-01',3,database=self.reader,
                                          expression='F27-2*G27+H27',timeframe='1min',max_quote_age=age)
        data = load(5)
        column = data['anchors'].index('F27')
        row = data['history_dates'].index('2026-12-01 09:05 GMT')
        self.assertAlmostEqual(data['values'][row][column],1.05-1.23)
        self.assertEqual(data['oldest_leg_times'][row][column],int(pd.Timestamp('2026-12-01T09:01Z').timestamp()))
        self.assertEqual(data['reused_legs'][row][column],1)
        self.assertNotIn('2026-12-01 09:11 GMT',data['history_dates'])
        exact = load(0)
        self.assertNotIn('2026-12-01 09:05 GMT',exact['history_dates'])
        boundary = load(3)
        self.assertIsNotNone(boundary['values'][boundary['history_dates'].index('2026-12-01 09:04 GMT')][column])
        self.assertNotIn('2026-12-01 09:05 GMT',boundary['history_dates'])

    def test_missing_curve_contract_can_reuse_recent_quote_but_not_future_quote(self):
        self.database.save_spreads(pd.DataFrame({'timestamp':pd.to_datetime(['2026-12-01T09:08Z']),
                                                 'instrument':['CLG27-H27'],'price':[1.5]}))
        data = movie.load_curve_movie('CL','MS',1,'2026-12-01','2026-12-01',3,database=self.reader,
                                      expression='F27-G27',timeframe='1min',max_quote_age=5)
        column = data['anchors'].index('G27')
        row = data['history_dates'].index('2026-12-01 09:11 GMT')
        self.assertAlmostEqual(data['values'][row][column],1.5)
        self.assertEqual(data['reused_legs'][row][column],1)
        self.assertEqual(data['oldest_leg_times'][row][column],int(pd.Timestamp('2026-12-01T09:08Z').timestamp()))
        row = data['history_dates'].index('2026-12-01 09:05 GMT')
        self.assertAlmostEqual(data['values'][row][column],1.23)

    def test_box_fallback_uses_cl_minus_co_calendar_and_rejects_old_quotes(self):
        self.database._connection.execute("DELETE FROM spread_prices WHERE instrument='LCOF7-G7' AND timestamp >= '2026-12-01 09:04:00+00' AND timestamp <= '2026-12-01 09:05:00+00'")
        data = movie.load_curve_movie('CL-CO','MS',1,'2026-12-01','2026-12-01',3,database=self.reader,
                                      expression='F27-G27',timeframe='1min',max_quote_age=5)
        column = data['anchors'].index('F27')
        row = data['history_dates'].index('2026-12-01 09:05 GMT')
        self.assertAlmostEqual(data['values'][row][column],1.05-.415)
        self.assertEqual(data['reused_legs'][row][column],1)
        for age in [-1,61,1.5,None,True]:
            with self.subTest(age=age), self.assertRaises(ValueError):
                movie.load_curve_movie('CL','MS',1,'2026-12-01','2026-12-01',3,database=self.reader,
                                       timeframe='1min',max_quote_age=age)


if __name__ == '__main__':
    unittest.main()
