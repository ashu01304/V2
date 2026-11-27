import unittest
from unittest.mock import patch

import pandas as pd

from dashboard_components.seac_experiment import (
    align_to_today, daily_minute_bars, live_coordinates, rolling_statistics, weekday_offset,
)


class SeacWeekdayTests(unittest.TestCase):
    def test_friday_to_monday_is_one_step_and_expiry_is_zero(self):
        self.assertEqual(weekday_offset('2026-11-13', '2026-11-16'), -1)
        self.assertEqual(weekday_offset('2026-11-16', '2026-11-16'), 0)
        self.assertEqual(weekday_offset('2026-11-17', '2026-11-16'), 1)

    def test_historical_and_unfinished_years_share_weekday_axis(self):
        frames = {
            2026: pd.DataFrame({'date': pd.to_datetime(['2026-11-13', '2026-11-14', '2026-11-16']),
                                'value': [1., 999., 2.]}, index=[0, 1, 2]),
            2025: pd.DataFrame({'date': pd.to_datetime(['2025-11-14', '2025-11-17', '2025-11-21']),
                                'value': [3., 4., 5.]}, index=[0, 1, 2])}
        with patch('dashboard_components.seac_experiment.OfficialExpiryLookup') as lookup:
            lookup.return_value.get.side_effect = lambda product, code: {
                'Z26': '2026-11-20', 'Z25': '2025-11-21'}[code]
            aligned = align_to_today({'series': frames}, 'CL', 'Z26-F27', pd.Timestamp('2026-11-16'))
            narrow = align_to_today({'series': frames}, 'CL', 'Z26-F27', pd.Timestamp('2026-11-16'), 2)
        self.assertEqual(aligned['series'][2026].index.tolist(), [-5, -4])
        self.assertEqual(aligned['series'][2025].index.tolist(), [-5, -4, 0])
        self.assertEqual(aligned['window_bounds'], [-94, 86])
        self.assertEqual(narrow['window_bounds'], [-6, -2])

    def test_monday_rolling_window_uses_thursday_and_friday(self):
        # Expiry Monday: Thursday=-2, Friday=-1, Monday=0.
        source = pd.DataFrame({2026: [2., 4., 100.]}, index=[-2, -1, 0])
        means, _ = rolling_statistics(source, [0], 2, include_current=False)
        self.assertEqual(means.iloc[0], 3.)

    def test_live_marker_uses_selected_window_and_includes_its_boundary(self):
        now = pd.Timestamp.now(tz='UTC')
        if now.weekday() >= 5:
            self.skipTest('The live marker intentionally excludes weekend quotes')
        day = now.tz_localize(None).normalize()
        config = dict(expiry=str(day + pd.offsets.BDay(10)),
                      reference_day=str(day + pd.offsets.BDay(3)), window=2,
                      view='overlay', flags=[], points=[])
        quote = dict(timestamp=now.isoformat(), value=.1)
        self.assertEqual(live_coordinates(config, quote), ([], []))
        x, y = live_coordinates({**config, 'window': 3}, quote)
        self.assertEqual(x, [-10])
        self.assertEqual(y, [.1])

    def test_daily_candles_exclude_weekends_and_fetch_weekday_window(self):
        daily_minute_bars.cache_clear()
        self.addCleanup(daily_minute_bars.cache_clear)
        response = dict(data=pd.DataFrame({
            'timestamp': pd.to_datetime(['2026-11-13T12:00Z', '2026-11-14T12:00Z',
                                         '2026-11-15T12:00Z', '2026-11-16T12:00Z']),
            'price': [1., 999., 999., 2.]}), recipe=[], diagnostics={})
        with patch('dashboard_components.seac_experiment.DataClient') as client:
            client.return_value.__enter__.return_value.minute.return_value = response
            bars, _ = daily_minute_bars('CL', 'Z26-F27', '2026-11-16', '2026-11-20', (1,), window=2)
            request = client.return_value.__enter__.return_value.minute.call_args.kwargs
        self.assertEqual(pd.to_datetime(bars.timestamp).dt.dayofweek.tolist(), [4, 0])
        self.assertEqual(request['start'], pd.Timestamp('2026-11-16', tz='UTC') - pd.offsets.BDay(2))
        self.assertEqual(request['end'], pd.Timestamp('2026-11-19', tz='UTC'))


if __name__ == '__main__':
    unittest.main()
