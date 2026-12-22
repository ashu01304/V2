"""OHLC aggregation from cached minute prices for all requested timeframes."""
import unittest
from unittest.mock import patch

import pandas as pd

import intraday_dashboard as dashboard


class TradeReplayTests(unittest.TestCase):
    def job(self, missing=False):
        config = dashboard.ExperimentConfig(start_date='2026-12-01', end_date='2026-12-03',
            test_start='2026-12-03', entry_times=('09:00',), holding_minutes=(10,),
            tp_ticks=(5,), sl_ticks=(5,), side_modes=('long', 'short'), minimum_ranking_trades=1)
        plan, audit = dashboard.dashboard_backtest_plan(config, 'front', ['CL:spread:F27'], None)
        index = pd.date_range('2026-12-01', '2026-12-04', freq='min', tz='UTC')
        history = pd.Series([70 + (i % 60)*.01 for i in range(len(index))], index=index)
        if missing:
            history = history.drop(pd.date_range('2026-12-01T09:01Z', periods=4, freq='min'))
        histories = {plan.iloc[0]['structure']: history}
        results = dashboard.run_grid(plan, histories, config)
        return dict(config=config, histories=histories, results=results, plan=plan)

    def test_long_short_entries_targets_exits_and_single_trade(self):
        job = self.job()
        for side, exit_reason in [('long', 'TP'), ('short', 'SL')]:
            trades = job['results']['trades']
            selected = [trades[trades['side_mode'].eq(side)].iloc[0]['strategy_id']]
            figure = dashboard.trade_replay_figure(job, selected)
            traces = {t.name: t for t in figure.data}
            self.assertEqual(len(traces[side.title()+' entry'].x), 3)
            self.assertEqual(len(traces['Exit'].x), 3)
            self.assertEqual(figure.layout.meta['closed_count'], 3)
            self.assertIn(exit_reason, traces['Exit'].text[0])
            self.assertIn('TP:', traces['Exit'].customdata[0])
            first = dashboard.strategy_trades(job, selected, 'all').iloc[0]
            self.assertAlmostEqual(traces['TP'].y[0], first['tp_price'])
            self.assertAlmostEqual(traces['SL'].y[0], first['sl_price'])
            self.assertEqual(traces['Exit'].x[0]-traces[side.title()+' entry'].x[0], 5)
            trade_id = str(dashboard.strategy_trades(job, selected, 'all').index[1])
            single = dashboard.trade_replay_figure(job, selected, 'all', trade_id)
            self.assertEqual(single.layout.meta['trade_count'], 1)
            self.assertLess(len(single.data[0].x), len(figure.data[0].x))
            test = dashboard.trade_replay_figure(job, selected, 'test')
            self.assertEqual(test.layout.meta['trade_count'], 1)

    def test_gaps_still_close_with_tp_sl(self):
        job = self.job(missing=True)
        trades = job['results']['trades']
        first = trades.iloc[0]
        figure = dashboard.trade_replay_figure(job, [first['strategy_id']], 'all', str(trades.index[0]))
        self.assertEqual(first['status'], 'closed')
        self.assertEqual(first['exit_reason'], 'TP')
        self.assertIn('Exit', {t.name for t in figure.data})

    def test_cell_selection_and_missing_history(self):
        self.assertEqual(dashboard.select_backtest_row({'row_id':'stable-id','row':0}), ['stable-id'])
        job = self.job()
        selected = [job['results']['trades'].iloc[0]['strategy_id']]
        job['histories'] = {}
        self.assertFalse(dashboard.trade_replay_figure(job, selected).data)

    def test_complete_history_includes_no_entry_days_without_daily_breaks(self):
        job = self.job()
        structure = job['plan'].iloc[0]['structure']
        # No entry quote on the middle day; its other prices must still appear.
        history = job['histories'][structure].drop(pd.date_range('2026-12-02T09:00Z', periods=2, freq='min'))
        job['histories'][structure] = history
        job['results'] = dashboard.run_grid(job['plan'], job['histories'], job['config'])
        selected = [job['results']['trades'].iloc[0]['strategy_id']]
        figure = dashboard.trade_replay_figure(job, selected)
        expected = history.loc[(history.index >= pd.Timestamp('2026-12-01T00:00Z')) &
                               (history.index < pd.Timestamp('2026-12-04T00:00Z'))]
        self.assertEqual(list(figure.data[0].y), expected.to_list())
        self.assertEqual(list(figure.data[0].x), list(range(len(expected))))
        self.assertEqual(figure.layout.meta['trade_count'], 2)
        self.assertEqual(figure.layout.meta['source_count'], len(expected))
        self.assertTrue(any('02 Dec 2026 09:02' in d[0] for d in figure.data[0].customdata))
        for period, count in [('train', 2878), ('test', 1440)]:
            subset = dashboard.trade_replay_figure(job, selected, period)
            self.assertEqual(len(subset.data[0].y), count)
            self.assertNotIn(None, subset.data[0].x)

    def test_only_actual_contract_rolls_split_price_history(self):
        job = self.job()
        original = job['plan'].iloc[0]['structure']
        rolled = 'CL G27 1MS'
        job['plan'].loc[job['plan']['date'].ge('2026-12-02'), 'structure'] = rolled
        job['plan'].loc[job['plan']['date'].ge('2026-12-02'), 'months'] = '["G27", "H27"]'
        job['histories'][rolled] = job['histories'][original]+10
        job['results'] = dashboard.run_grid(job['plan'], job['histories'], job['config'])
        selected = [job['results']['trades'].iloc[0]['strategy_id']]
        figure = dashboard.trade_replay_figure(job, selected)
        self.assertEqual(figure.layout.meta['source_count'], 4320)
        self.assertEqual(list(figure.data[0].x).count(None), 1)
        self.assertEqual(figure.data[0].x[1440], None)
        self.assertEqual(len(figure.layout.shapes), 1)
        self.assertIn('Contract roll', figure.layout.annotations[0].text)
        self.assertEqual(len(next(t for t in figure.data if t.name == 'Long entry').x), 3)

    def test_loader_requests_full_date_range_when_boundaries_fall_on_weekends(self):
        from market_data.config import DATABASE_PATH
        config = dashboard.ExperimentConfig(start_date='2026-12-05', end_date='2026-12-13', test_start='2026-12-11')
        plan, _ = dashboard.dashboard_backtest_plan(config, 'front', ['CL:spread:F27'], None)
        frame = pd.DataFrame({'timestamp': pd.to_datetime(['2026-12-05T12:00Z']), 'price': [70.]})
        with patch('market_data.minute_resolver.resolve', return_value={'data':frame,'recipe':{}}) as resolver:
            histories, _ = dashboard.load_histories(plan, config, DATABASE_PATH, database=object())
        self.assertEqual(len(histories),1)
        self.assertLessEqual(resolver.call_args.kwargs['start'],pd.Timestamp('2026-12-05T00:00Z'))
        self.assertGreater(resolver.call_args.kwargs['end'],pd.Timestamp('2026-12-14T00:00Z'))


class DeadlineExitTests(unittest.TestCase):
    def simulate(self, observations, **kwargs):
        config = dashboard.ExperimentConfig(round_trip_cost_ticks=2., session_flat_time=kwargs.get('flat'))
        series = pd.Series([v for _, v in observations], index=pd.to_datetime([t for t, _ in observations], utc=True))
        spec = dict(exit_mode='hybrid', hold_minutes=10, tp_ticks=5, sl_ticks=5)
        trade, error = dashboard.simulate_trade(series, '2026-12-01', '09:00', 'CL', 'long', spec, 2, config)
        self.assertIsNone(error)
        self.assertEqual(trade['status'], 'closed')
        return trade

    def test_only_tp_sl_deadline_method_is_available(self):
        values = ['2026-12-01', '2026-12-03', '09:00', '09:00', 15, '10, 20', '5, 10', '5',
                  0]
        config = dashboard.dashboard_backtest_config(values)
        self.assertEqual(len(values), len(dashboard.BT_STATES))
        self.assertEqual(config.exit_modes, ('hybrid',))
        self.assertEqual(config.side_modes, ('long','short'))
        self.assertIsNone(config.test_start)
        self.assertIsNone(config.session_flat_time)
        for sides in [('both',), ('long',), ('long','short','both')]:
            with self.assertRaises(ValueError):
                dashboard.ExperimentConfig(side_modes=sides).validate()
        self.assertEqual(len(dashboard.scenarios(config)), 4)
        self.assertTrue(all(s['tp_ticks'] and s['sl_ticks'] for s in dashboard.scenarios(config)))
        for mode in [('fixed',), ('fixed', 'hybrid'), ('barrier',)]:
            with self.assertRaises(ValueError):
                dashboard.ExperimentConfig(exit_modes=mode).validate()

    def test_dashboard_scores_full_selected_range_without_training_split(self):
        config = dashboard.dashboard_backtest_config(['2026-12-01','2026-12-03','09:00','09:00',15,'10','5','5',0])
        plan,_ = dashboard.dashboard_backtest_plan(config,'front',['CL:spread:F27'],None)
        history = pd.Series(70.,index=pd.date_range('2026-12-01','2026-12-04',freq='min',tz='UTC'))
        results = dashboard.run_grid(plan,{plan.iloc[0]['structure']:history},config)
        scores = dashboard.score_results(results,config)
        self.assertEqual(set(results['trades']['period']),{'all'})
        self.assertEqual(set(scores['period']),{'all'})
        self.assertEqual(len(scores),len(results['strategies']))
        self.assertTrue(scores['trades'].eq(3).all())

    def test_first_barrier_wins_and_gaps_do_not_prevent_exit(self):
        trade = self.simulate([('2026-12-01T09:00Z',100),('2026-12-01T09:04Z',99.94),('2026-12-01T09:06Z',100.10)])
        self.assertEqual(trade['exit_reason'], 'SL')
        self.assertEqual(trade['exit_time'], pd.Timestamp('2026-12-01T09:04Z'))
        self.assertAlmostEqual(trade['net_ticks'], -8.)

    def test_deadline_wins_and_never_uses_future_quotes(self):
        trade = self.simulate([('2026-12-01T09:00Z',100),('2026-12-01T09:03Z',100.02),('2026-12-01T09:11Z',200)])
        self.assertEqual(trade['exit_reason'], 'TIME_HOLD')
        self.assertEqual(trade['exit_time'], pd.Timestamp('2026-12-01T09:10Z'))
        self.assertEqual(trade['exit_price_time'], pd.Timestamp('2026-12-01T09:03Z'))
        self.assertEqual(trade['exit_price_age_minutes'], 7)
        self.assertAlmostEqual(trade['exit_price'],100.02)
        self.assertAlmostEqual(trade['net_ticks'],0.)
        self.assertEqual(trade['exit_fill_method'],'last_observed_at_deadline')

    def test_no_later_quotes_still_exits_at_deadline_with_costs(self):
        trade = self.simulate([('2026-12-01T09:00Z',100)])
        self.assertEqual(trade['exit_time'],pd.Timestamp('2026-12-01T09:10Z'))
        self.assertEqual(trade['exit_price'],100)
        self.assertEqual(trade['exit_price_age_minutes'],10)
        self.assertEqual(trade['net_ticks'],-2)
        self.assertEqual(trade['holding_actual_minutes'],10)

    def test_exact_deadline_price_and_session_cutoff(self):
        trade = self.simulate([('2026-12-01T09:00Z',100),('2026-12-01T09:10Z',100.01)])
        self.assertEqual(trade['exit_fill_method'],'observed')
        self.assertEqual(trade['exit_price_age_minutes'],0)
        trade = self.simulate([('2026-12-01T09:00Z',100),('2026-12-01T09:06Z',200)],flat='09:05')
        self.assertEqual(trade['exit_reason'],'SESSION_CLOSE')
        self.assertEqual(trade['exit_time'],pd.Timestamp('2026-12-01T09:05Z'))
        self.assertEqual(trade['exit_price'],100)


class EntryTimeSearchTests(unittest.TestCase):
    def test_best_trades_thresholds_are_inclusive_for_win_rate_and_strict_for_profit(self):
        scores = pd.DataFrame([
            dict(strategy_id='pass',win_rate=65.,net_usd=1.,profit_factor=1.51),
            dict(strategy_id='all-wins',win_rate=100.,net_usd=1.,profit_factor=float('inf')),
            dict(strategy_id='low-win',win_rate=64.99,net_usd=1.,profit_factor=2.),
            dict(strategy_id='breakeven',win_rate=70.,net_usd=0.,profit_factor=2.),
            dict(strategy_id='pf-boundary',win_rate=70.,net_usd=1.,profit_factor=1.5),
            dict(strategy_id='missing',win_rate=70.,net_usd=1.,profit_factor=float('nan'))])
        self.assertEqual(list(dashboard.qualifying_trade_strategies(scores)['strategy_id']),['pass','all-wins'])

    def test_best_trades_includes_every_matching_strategy_without_top_three_limit(self):
        scores = pd.DataFrame([dict(strategy_id=str(i),win_rate=70.,net_usd=10.,profit_factor=2.,eligible=False)
                               for i in range(9)])
        self.assertEqual(len(dashboard.qualifying_trade_strategies(scores)),9)

    def test_scan_range_inclusive_and_step_alignment(self):
        self.assertEqual(dashboard.scanned_entry_times('09:00','10:00',15),
                         ('09:00','09:15','09:30','09:45','10:00'))
        self.assertEqual(dashboard.scanned_entry_times('09:00','09:40',15),('09:00','09:15','09:30'))
        self.assertEqual(dashboard.scanned_entry_times('09:00','09:00',1),('09:00',))
        for start,end,step in [('10:00','09:00',15),('25:00','26:00',15),('',None,15),
                               ('09:00','10:00',0),('09:00','10:00',1.5),('09:00','10:00',True)]:
            with self.assertRaises(ValueError):
                dashboard.scanned_entry_times(start,end,step)

    def test_rank_distinct_slots_with_best_exit_settings_per_time(self):
        rows=[]
        for product in ['CL','BOX']:
            for side in ['long','short']:
                for clock,score in [('09:00',1.),('09:15',3.),('09:30',2.),('09:45',-1.)]:
                    for tp in [5,10]:
                        rows.append(dict(strategy_id=f'{product}-{side}-{clock}-{tp}',instrument=product,
                            side_mode=side,entry_clock=clock,tp_ticks=tp,sl_ticks=5,hold_minutes=30,
                            score=score if tp==10 else score-.5,eligible=True,trades=10,max_closed_drawdown_usd=10))
        rows.append(dict(rows[0],strategy_id='too-few-trades',entry_clock='10:00',score=100,eligible=False,trades=1))
        ranked=dashboard.best_entry_slots(pd.DataFrame(rows))
        self.assertEqual(len(ranked),12)
        for _, group in ranked.groupby(['instrument','side_mode']):
            self.assertEqual(list(group['entry_clock']),['09:15','09:30','09:00'])
            self.assertEqual(list(group['slot_rank']),[1,2,3])
            self.assertTrue(group['tp_ticks'].eq(10).all())
        self.assertNotIn('too-few-trades',ranked['strategy_id'].tolist())
        scores=pd.DataFrame(rows); scores['eligible']=False
        self.assertTrue(dashboard.best_entry_slots(scores).empty)


class BoxPriceParityTests(unittest.TestCase):
    def test_box_spread_and_fly_use_the_same_prices_as_main_plot(self):
        import json
        from market_data.database import MasterDatabase
        from tests.helpers import memory_reader
        from market_data.workflow_client import load_session_minutes
        database = MasterDatabase(':memory:')
        self.addCleanup(database.close)
        times = pd.date_range('2026-12-01T09:00Z',periods=20,freq='min')
        instruments = {'CLF27-G27': [1+i*.02 for i in range(20)],
                       'CLG27-H27': [2+i*.01 for i in range(20)],
                       'LCOF7-G7': [.4+i*.005 for i in range(20)],
                       'LCOG7-H7': [.7+i*.002 for i in range(20)],
                       'WTCL-LCOF7': [900.]*20, 'WTCL-LCOG7': [100.]*20}
        database.register_spreads(list(instruments))
        for name,prices in instruments.items():
            frame = pd.DataFrame({'timestamp':times,'instrument':name,'price':prices})
            if name == 'LCOF7-G7':
                frame = frame.drop(index=2)
            database.save_spreads(frame)
        database._connection.execute("INSERT INTO live_spread_keys VALUES ('2026-12-01 09:04:00+00', 'CLF27-G27')")
        reader = memory_reader(database._connection)
        config = dashboard.ExperimentConfig(start_date='2026-12-01',end_date='2026-12-02',test_start='2026-12-02')
        for expression in ['F27-G27','F27-2*G27+H27']:
            plan,_ = dashboard.dashboard_backtest_plan(config,'selected',[],{'product':'CL-CO','expression':expression})
            self.assertTrue(plan['structure'].str.startswith('CL-CO ').all())
            histories,coverage = dashboard.load_histories(plan,config,dashboard.ROOT/'intraday_dashboard.py',database=reader)
            actual = histories[plan.iloc[0]['structure']]
            plot = load_session_minutes('CL-CO',expression,2,now=pd.Timestamp('2026-12-02T23:59Z'),
                                                   database=reader,calendar_timezone='Europe/London')
            pd.testing.assert_series_equal(actual,plot['price'],check_names=False)
            self.assertEqual(len(actual),19)
            self.assertNotIn(times[2],actual.index)
            self.assertIn(times[4],actual.index)
            recipe = json.loads(coverage.iloc[0]['recipe'])
            self.assertFalse(any('WTCL-LCO' in name for name in recipe))
            self.assertTrue(any(name.startswith('CL') for name in recipe))
            self.assertTrue(any(name.startswith('LCO') for name in recipe))


class FixedContractPickerTests(unittest.TestCase):
    def test_catalog_and_selection_extend_beyond_first_three_months(self):
        catalog = dashboard.contract_catalog()
        self.assertIn('CO:spread:M27',catalog)
        self.assertIn('BOX:fly:Z28',catalog)
        visible = dashboard.visible_contracts(catalog,['CL','CO','BOX'],['spread','fly'],2027)
        self.assertEqual(len(visible),72)
        config = dashboard.ExperimentConfig(start_date='2026-12-01',end_date='2027-02-15')
        selected = ['CL:spread:H27','CO:spread:M27','BOX:fly:Z28']
        plan,_ = dashboard.dashboard_backtest_plan(config,'front',selected,None)
        self.assertEqual(set(plan['instrument']),set(selected))
        self.assertTrue(plan.groupby('instrument')['structure'].nunique().eq(1).all())
        self.assertTrue(plan.groupby('instrument')['months'].nunique().eq(1).all())
        self.assertIn('CL-CO Z28 1MF',plan['structure'].tolist())
        for _, rows in plan.groupby('instrument'):
            self.assertNotIn('\u2192',dashboard.contract_display_name(rows))
        with self.assertRaises(ValueError):
            dashboard.dashboard_backtest_plan(config,'front',['CL:spread:1'],None)

    def test_picker_preserves_other_years_and_remembers_deliberate_clear(self):
        from types import SimpleNamespace
        def edit(trigger,saved,products=['CO'],kinds=['spread'],year=2027):
            context = SimpleNamespace(triggered_id=trigger,triggered=[{'value':1}])
            with patch.object(dashboard,'ctx',context):
                return dashboard.update_contract_picker(products,kinds,year,[],[],0,0,0,saved,'2026-12-08')[0]
        selected = edit(None,None)
        self.assertEqual(len(selected),18)
        selected = edit({'type':'bt-contract-tile','contract':'CO:spread:M27'},selected)
        self.assertIn('CO:spread:M27',selected)
        self.assertEqual(len(selected),19)
        self.assertIs(edit('bt-picker-year',selected,year=2028),dashboard.no_update)
        selected = edit('bt-picker-select',selected,products=['BOX'],kinds=['fly'],year=2028)
        self.assertEqual(len(selected),31)
        self.assertTrue(all(f'BOX:fly:{m}28' in selected for m in dashboard.MONTHS))
        self.assertEqual(edit('bt-picker-clear',selected),[])
        self.assertIs(edit('bt-contracts',[]),dashboard.no_update)


class BacktestReplacementTests(unittest.TestCase):
    def setUp(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        self.started, self.release = Event(), Event()
        self.addCleanup(self.release.set)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(lambda: self.pool.shutdown(wait=True,cancel_futures=True))
        self.pool_patch = patch.object(dashboard,'BACKTEST_POOL',self.pool)
        self.pool_patch.start()
        self.addCleanup(self.pool_patch.stop)
        self.registry_patch = patch.dict(dashboard.BACKTEST_JOBS,{},clear=True)
        self.registry_patch.start()
        self.addCleanup(self.registry_patch.stop)
        self.config = dashboard.ExperimentConfig(start_date='2026-12-01',end_date='2026-12-03',test_start='2026-12-03',
            entry_times=('09:00',),holding_minutes=(10,),tp_ticks=(5,),sl_ticks=(5,),minimum_ranking_trades=1)
        self.plan,self.audit = dashboard.dashboard_backtest_plan(self.config,'front',['CL:spread:F27'],None)
        self.history = pd.Series(70.,index=pd.date_range('2026-12-01','2026-12-04',freq='min',tz='UTC'))

    def test_replacement_interrupts_reader_and_old_results_cannot_publish(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        reader = SimpleNamespace(_connection=Mock())
        reader._connection.interrupt.side_effect = self.release.set
        calls = []
        def loader(plan,config,*args,**kwargs):
            calls.append(config.round_trip_cost_ticks)
            if len(calls)==1:
                kwargs['on_reader'](reader)
                self.started.set()
                try:
                    if not self.release.wait(5): raise AssertionError('Reader was not interrupted')
                    kwargs['cancel_check']()
                finally:
                    kwargs['on_reader'](None)
            return {self.plan.iloc[0]['structure']:self.history},pd.DataFrame()
        with patch.object(dashboard,'load_histories',side_effect=loader):
            old_id = dashboard.start_dashboard_backtest('owner',self.config,self.plan,self.audit,1)
            old = dashboard.BACKTEST_JOBS[old_id]
            self.assertTrue(self.started.wait(2))
            from dataclasses import replace
            new_config = replace(self.config,round_trip_cost_ticks=3)
            new_id = dashboard.start_dashboard_backtest('owner',new_config,self.plan,self.audit,2)
            new = dashboard.BACKTEST_JOBS[new_id]
            old['future'].result(timeout=5)
            new['future'].result(timeout=5)
        self.assertEqual(calls,[0.,3])
        reader._connection.interrupt.assert_called_once()
        self.assertEqual(old['status'],'cancelled')
        self.assertNotIn('results',old)
        self.assertEqual(new['status'],'done')
        self.assertTrue(new['results']['trades']['cost_ticks'].eq(3).all())
        # Late validation of the first click cannot replace the newer job.
        self.assertEqual(dashboard.start_dashboard_backtest('owner',self.config,self.plan,self.audit,1),new_id)
        with patch.object(dashboard,'ctx',SimpleNamespace(triggered_id='bt-poll')):
            state,_,disabled = dashboard.manage_dashboard_backtest(2,5,{'id':old_id,'status':'running'},'owner',None,None,None)
        self.assertEqual(state['id'],new_id)
        self.assertFalse(disabled)

    def test_rapid_replacement_cancels_queued_job_and_starts_only_latest(self):
        from dataclasses import replace
        calls = []
        def loader(plan,config,*args,**kwargs):
            calls.append(config.round_trip_cost_ticks)
            if len(calls)==1:
                self.started.set()
                if not self.release.wait(5): raise AssertionError('Test did not release old worker')
                kwargs['cancel_check']()
            return {self.plan.iloc[0]['structure']:self.history},pd.DataFrame()
        with patch.object(dashboard,'load_histories',side_effect=loader):
            old_id = dashboard.start_dashboard_backtest('owner',self.config,self.plan,self.audit,1)
            self.assertTrue(self.started.wait(2))
            queued_id = dashboard.start_dashboard_backtest('owner',replace(self.config,round_trip_cost_ticks=1),self.plan,self.audit,2)
            latest_id = dashboard.start_dashboard_backtest('owner',replace(self.config,round_trip_cost_ticks=2),self.plan,self.audit,3)
            self.assertTrue(dashboard.BACKTEST_JOBS[queued_id]['future'].cancelled())
            self.release.set()
            dashboard.BACKTEST_JOBS[old_id]['future'].result(timeout=5)
            dashboard.BACKTEST_JOBS[latest_id]['future'].result(timeout=5)
        self.assertEqual(calls,[0.,2])
        self.assertEqual(dashboard.BACKTEST_JOBS[latest_id]['status'],'done')

    def test_cancellation_stops_simulation_and_scoring_at_checkpoints(self):
        from unittest.mock import Mock
        histories = {self.plan.iloc[0]['structure']:self.history}
        checks = iter([None,None,dashboard.BacktestCancelled()])
        def cancel_check():
            result = next(checks)
            if result is not None:
                raise result
        with patch.object(dashboard,'simulate_trade',wraps=dashboard.simulate_trade) as simulate:
            with self.assertRaises(dashboard.BacktestCancelled):
                dashboard.run_grid(self.plan,histories,self.config,cancel_check=cancel_check)
            self.assertEqual(simulate.call_count,1)
        results = dashboard.run_grid(self.plan,histories,self.config)
        with self.assertRaises(dashboard.BacktestCancelled):
            dashboard.score_results(results,self.config,cancel_check=Mock(side_effect=dashboard.BacktestCancelled))


if __name__ == '__main__':
    unittest.main()
