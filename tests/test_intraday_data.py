"""Shared minute queries used by both standalone figures and the main popup."""

from tests.helpers import memory_reader
import unittest
from unittest.mock import patch

import duckdb
import pandas as pd

from market_data.workflow_client import load_candles, session_window


class IntradayQueryTests(unittest.TestCase):
    @patch('market_data.workflow_client.session_window', return_value=(pd.Timestamp('2026-10-15T00:00Z'), pd.Timestamp('2026-10-16T00:00Z')))
    def test_candles_align_legs_before_aggregation_and_limit_newest_bars(self, window):
        connection = duckdb.connect(":memory:")
        try:
            connection.execute("CREATE TABLE spread_prices(timestamp TIMESTAMPTZ, instrument VARCHAR, price DOUBLE)")
            connection.execute('CREATE VIEW spread_instruments AS SELECT DISTINCT instrument FROM spread_prices')
            times = pd.to_datetime([
                "2026-10-15T10:00Z", "2026-10-15T10:01Z",
                "2026-10-15T10:15Z", "2026-10-15T10:16Z",
            ], utc=True)
            rows = []
            for timestamp, cl, co in zip(times, [10, 11, 12, 13], [9, 9.5, 10, 10.5]):
                rows.extend([(timestamp.to_pydatetime(), "CLZ26-F27", cl),
                             (timestamp.to_pydatetime(), "LCOZ6-F7", co)])
            # This unmatched leg must not create an artificial high.
            rows.append((pd.Timestamp("2026-10-15T10:02Z").to_pydatetime(), "CLZ26-F27", 99))
            connection.executemany("INSERT INTO spread_prices VALUES (?, ?, ?)", rows)
            db = memory_reader(connection)
            candles = load_candles("CL-CO", "Z26-F27", 15, max_candles=2, database=db)
            self.assertEqual(candles["open"].tolist(), [1, 2])
            self.assertEqual(candles["high"].tolist(), [1.5, 2.5])
            self.assertEqual(candles["low"].tolist(), [1, 2])
            self.assertEqual(candles["close"].tolist(), [1.5, 2.5])
            latest = load_candles("CL-CO", "Z26-F27", 15, max_candles=1, database=db)
            self.assertEqual(len(latest), 1)
            self.assertEqual(latest.index[0], pd.Timestamp("2026-10-15T10:15Z"))
        finally:
            connection.close()

    def test_shared_calendar_days_include_today_and_london_dst(self):
        start, end = session_window(12, pd.Timestamp('2026-11-30T14:00Z'), calendar_timezone='Europe/London')
        self.assertEqual(start, pd.Timestamp('2026-11-19T00:00Z'))
        self.assertEqual(end, pd.Timestamp('2026-11-30T14:00Z'))
        start, _ = session_window(3, pd.Timestamp('2026-10-26T14:00Z'), calendar_timezone='Europe/London')
        self.assertEqual(start, pd.Timestamp('2026-10-23T23:00Z'))

    def test_explicit_days_keep_all_candles_instead_of_old_count_limit(self):
        with patch('market_data.workflow_client.DataClient') as client:
            client.return_value.minute.return_value = {'data': pd.DataFrame({
                'timestamp': pd.to_datetime(['2026-11-27T07:00Z', '2026-11-27T07:15Z']),
                'open': [1, 2], 'high': [1, 2], 'low': [1, 2], 'close': [1, 2]})}
            candles = load_candles('CL', 'F27-G27', 15, max_candles=1, past_days=12, calendar_timezone='Europe/London')
        self.assertEqual(len(candles), 2)

    def test_exact_minute_snapshots_require_all_legs_and_do_not_fill_gaps(self):
        connection = duckdb.connect(":memory:")
        reader = memory_reader(connection)
        try:
            connection.execute("CREATE TABLE spread_prices(timestamp TIMESTAMPTZ, instrument VARCHAR, price DOUBLE)")
            connection.executemany("INSERT INTO spread_prices VALUES (?, ?, ?)", [
                ("2026-10-19T12:45:00Z", "CLZ26-F27", .5),
                ("2026-10-19T12:45:00Z", "LCOZ6-F7", .2),
                ("2026-10-19T12:30:00Z", "CLZ26-F27", .4),
                ("2026-10-19T12:31:00Z", "LCOZ6-F7", .1),
                ("2026-10-19T12:00:00Z", "CLZ26-F27", .3),
                ("2026-10-19T12:00:00Z", "LCOZ6-F7", .15),
                ("2026-10-19T12:45:00Z", "CLF27-G27", .8),
                ("2026-10-19T12:45:00Z", "LCOF7-G7", float("nan")),
            ])
            targets = list(pd.to_datetime(["2026-10-19T12:45Z", "2026-10-19T12:30Z", "2026-10-19T12:00Z"], utc=True))
            result = reader.expression_snapshots([
                ("first", "CL-CO", "Z26-F27"), ("second", "CL-CO", "F27-G27")], [*targets, targets[0]])
            self.assertEqual(len(result), 3)
            self.assertAlmostEqual(result[targets[0]]["first"], .3)
            self.assertEqual(result[targets[1]], {})
            self.assertAlmostEqual(result[targets[2]]["first"], .15)
            self.assertNotIn("second", result[targets[0]])
            self.assertEqual(reader.expression_snapshots([], targets), {target: {} for target in targets})
            with self.assertRaisesRegex(ValueError, "timezone-aware"):
                reader.expression_snapshots([], ["2026-10-19T12:45:00"])
            with self.assertRaisesRegex(ValueError, "whole minutes"):
                reader.expression_snapshots([], ["2026-10-19T12:45:10Z"])
        finally:
            reader.close()


if __name__ == "__main__":
    unittest.main()
