"""Calendar-window aggregation, source coverage and native-flow safeguards."""
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd

from analysis.intraday_heatmap import bounds, build_heatmap
from market_data.intraday_heatmap import api_instrument, load_api, load_stored


def bars(day='2026-11-27', minutes=60, base=5):
    index = pd.date_range(f'{day}T07:00Z', periods=minutes//base, freq=f'{base}min')
    opening = 10 + np.arange(len(index))*.01
    return pd.DataFrame(dict(open=opening, high=opening+.02, low=opening-.01, close=opening+.01,
        buy_volume=2., sell_volume=5., volume=7.), index=index)


def report(frame=None, **kwargs):
    options = dict(start_date='2026-11-27', end_date='2026-11-27', start_time='07:00', end_time='08:00',
                   base_minutes=5, now=pd.Timestamp('2026-11-30T12:00Z'))
    options.update(kwargs)
    return build_heatmap(bars() if frame is None else frame, **options)


class HeatmapTests(unittest.TestCase):
    def test_complete_ohlc_flow_and_divergence(self):
        result = report()
        row = result['rows'][0]
        cell = row['cells'][0]
        self.assertEqual(cell['state'], 'complete')
        self.assertAlmostEqual(cell['open'], 10)
        self.assertAlmostEqual(cell['close'], 10.06)
        self.assertEqual(cell['move'], 6)
        self.assertEqual(cell['net'], -18)
        self.assertAlmostEqual(cell['nf'], -3/7)
        self.assertEqual(cell['volume'], 42)
        self.assertTrue(cell['divergence'])
        self.assertEqual(row['volume'], 84)
        self.assertAlmostEqual(row['range_ticks'], 14)
        self.assertEqual(result['metadata']['complete_cells'], 2)

    def test_missing_source_bar_uses_available_endpoints(self):
        result = report(bars().drop(bars().index[2]))
        cell = result['rows'][0]['cells'][0]
        self.assertEqual(cell['state'], 'partial')
        self.assertEqual(cell['observed'], 5)
        self.assertEqual(cell['move'], 6)
        self.assertIsNone(cell['net'])
        self.assertTrue(result['rows'][0]['partial_volume'])
        self.assertEqual(result['rows'][0]['cells'][1]['state'], 'complete')

    def test_price_only_and_invalid_flow(self):
        frame = bars()
        result = report(frame.drop(columns=['buy_volume', 'sell_volume', 'volume']))
        self.assertIsNone(result['rows'][0]['cells'][0]['net'])
        self.assertIsNone(result['rows'][0]['volume'])
        frame.loc[:, ['buy_volume', 'sell_volume', 'volume']] = 0
        result = report(frame)
        self.assertEqual(result['rows'][0]['cells'][0]['net'], 0)
        self.assertIsNone(result['rows'][0]['cells'][0]['nf'])
        frame.iloc[0, frame.columns.get_loc('buy_volume')] = -1
        self.assertIsNone(report(frame)['rows'][0]['cells'][0]['net'])

    def test_closed_bars_future_and_forming(self):
        result = report(now=pd.Timestamp('2026-11-27T07:17Z'))
        self.assertEqual(result['rows'][0]['cells'][0]['state'], 'forming')
        self.assertEqual(result['rows'][0]['cells'][0]['observed'], 3)
        self.assertEqual(result['rows'][0]['cells'][1]['state'], 'future')
        self.assertEqual(result['rows'][0]['cells'][0]['move'], 3)

    def test_sparse_and_empty_windows_are_distinct(self):
        frame = bars().iloc[[2, 4]]
        result = report(frame)
        cell, empty = result['rows'][0]['cells']
        self.assertEqual(cell['state'], 'partial')
        self.assertEqual(cell['move'], 3)
        self.assertAlmostEqual(cell['open'], 10.02)
        self.assertAlmostEqual(cell['close'], 10.05)
        self.assertIsNone(empty['move'])
        self.assertEqual(empty['state'], 'missing')
        self.assertEqual(result['metadata']['priced_cells'], 1)
        self.assertEqual(result['metadata']['partial_cells'], 1)

    def test_one_stored_price_gives_zero_change(self):
        frame = bars().iloc[[2]].copy()
        frame['close'] = frame.open
        cell = report(frame)['rows'][0]['cells'][0]
        self.assertEqual(cell['move'], 0)
        self.assertEqual(cell['state'], 'partial')

    def test_invalid_endpoint_uses_next_available_price(self):
        frame = bars()
        frame.iloc[0, frame.columns.get_loc('open')] = np.nan
        frame.iloc[5, frame.columns.get_loc('close')] = np.nan
        cell = report(frame)['rows'][0]['cells'][0]
        self.assertEqual(cell['move'], 4)

    def test_latest_dates_weekends_and_window_boundaries(self):
        frame = pd.concat([bars('2026-11-26'), bars('2026-11-27'), bars('2026-11-28')])
        result = report(frame, start_date='2026-11-26', end_date='2026-11-28', max_dates=1)
        self.assertEqual([r['date'] for r in result['rows']], ['2026-11-27'])
        self.assertAlmostEqual(result['rows'][0]['cells'][1]['open'], 10.06)
        self.assertEqual(result['metadata']['windows'], 2)

    def test_local_daylight_saving_and_one_minute_aggregation(self):
        start = bounds('2026-07-01', '2026-07-01', '07:00', '08:00', 'Europe/London')[4]
        self.assertEqual(start.hour, 6)
        frame = bars('2026-07-01', base=1)
        frame.index -= pd.Timedelta(hours=1)
        result = report(frame, start_date='2026-07-01', end_date='2026-07-01', base_minutes=1)
        self.assertEqual(result['metadata']['complete_cells'], 2)
        self.assertEqual(result['rows'][0]['cells'][0]['expected'], 30)

    def test_nonfinite_prices_and_omitted_short_tail(self):
        frame = bars()
        frame.iloc[0, 0] = np.inf
        result = report(frame, end_time='08:05')
        self.assertEqual(result['rows'][0]['cells'][0]['state'], 'partial')
        self.assertEqual(result['metadata']['omitted_tail_minutes'], 5)

    def test_validation(self):
        for options in [dict(interval=1), dict(interval=120), dict(tick=0), dict(max_dates=0), dict(start_time='07:01'),
                        dict(start_time='20:00'), dict(timezone='unknown'), dict(end_date='2025-01-01')]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                report(**options)

    def test_five_minute_windows_preserve_sparse_endpoints_across_dates(self):
        frame = pd.concat([bars('2026-11-26', minutes=60, base=1), bars('2026-11-27', minutes=60, base=1)])
        frame = frame.drop(frame.index[[1, 2, 3, 60, 61]])
        result = report(frame, start_date='2026-11-26', interval=5, base_minutes=1)
        self.assertEqual(result['metadata']['windows'], 12)
        for row in result['rows']:
            for column, cell in zip(result['columns'], row['cells']):
                clock = frame.index.hour*60+frame.index.minute
                values = frame[(frame.index.date == pd.Timestamp(row['date']).date()) &
                               (clock >= column['start']) & (clock < column['end'])]
                self.assertEqual(cell['observed'], len(values))
                self.assertAlmostEqual(cell['move'], (values.close.iloc[-1]-values.open.iloc[0])/.01)

    def test_api_shorthand_never_combines_volume(self):
        self.assertEqual(api_instrument(dict(symbol='CL', expression='H27-J27')), 'CLH27-J27')
        self.assertEqual(api_instrument(dict(symbol='CL', expression='2*H27-2*J27')), '')
        self.assertEqual(api_instrument(dict(symbol='CL-CO', expression='H27')), '')

    def test_api_pages_backwards_deduplicates_and_warns_on_limit(self):
        frame = bars().reset_index(names='timestamp')
        factory = MagicMock()
        fetch = MagicMock()
        fetch.return_value.to_frame.return_value = frame
        result, info = load_api('CLH27-J27', start_date='2026-11-26', end_date='2026-11-27', start_time='07:00',
            end_time='08:00', timezone='Europe/London', now=pd.Timestamp('2026-11-30T12:00Z'),
            client_factory=factory, page_loader=fetch, max_pages=1)
        self.assertEqual(len(result), 12)
        self.assertIn('request limit', info['notes'][0])
        self.assertEqual(fetch.call_args.kwargs['interval'], '5M')
        fetch.reset_mock()
        result, info = load_api('CLH27-J27', start_date='2026-11-26', end_date='2026-11-27', start_time='07:00',
            end_time='08:00', timezone='Europe/London', now=pd.Timestamp('2026-11-30T12:00Z'),
            client_factory=factory, page_loader=fetch)
        self.assertEqual(len(result), 12)
        self.assertEqual(fetch.call_count, 2)
        self.assertLess(fetch.call_args_list[1].kwargs['end'], fetch.call_args_list[0].kwargs['end'])
        self.assertIn('did not advance', info['notes'][0])

    def test_stored_loader_does_not_add_volume(self):
        with patch('market_data.intraday_heatmap.DataClient') as client:
            client.return_value.__enter__.return_value.minute.return_value = {
                'data': pd.DataFrame({'timestamp': bars().index, 'price': bars().open.values})}
            frame, info = load_stored(dict(symbol='CL', expression='H27-J27'), pd.Timestamp('2026-11-27T07:00Z'), pd.Timestamp('2026-11-27T08:00Z'))
        self.assertEqual(set(frame.columns), {'open', 'high', 'low', 'close'})
        self.assertEqual(info['base_minutes'], 1)


if __name__ == '__main__':
    unittest.main()
