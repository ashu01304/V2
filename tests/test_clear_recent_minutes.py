from datetime import datetime, timezone
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import unittest
from uuid import uuid4

import duckdb

from market_data.clear_recent_minutes import clear_minutes
from market_data.database import MasterDatabase
from market_data.publication import writer_lock


class ClearMinuteTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parent
        self.directory = (root / ('clear_test_' + uuid4().hex)).resolve()
        assert self.directory.parent == root
        self.directory.mkdir()
        self.addCleanup(shutil.rmtree, self.directory)
        self.target = self.directory / 'master.duckdb'
        self.spool = self.directory / 'buffer.sqlite3'
        self.now = datetime(2026, 11, 16, 12, 0, 30, tzinfo=timezone.utc)
        database = MasterDatabase(self.target)
        for stamp in ('2026-11-01 12:00:00Z', '2026-11-10 12:00:00Z', '2026-11-17 12:00:00Z'):
            database._connection.execute('INSERT INTO spread_prices VALUES (?, ?, ?)', [stamp, 'CLZ26-F27', 1.])
            database._connection.execute('INSERT INTO live_spread_keys VALUES (?, ?)', [stamp, 'CLZ26-F27'])
        database._connection.execute("INSERT INTO seac_settlements VALUES ('CL','Z26','2026-11-10',70)")
        database.finish()
        database.close()
        with closing(sqlite3.connect(str(self.spool))) as db, db:
            db.execute('CREATE TABLE quoted_minute_closes (minute INTEGER, product TEXT, contract TEXT, price REAL, observed_at REAL)')
            for day in (1, 10, 17):
                stamp = datetime(2026, 11, day, 12, tzinfo=timezone.utc).timestamp()
                db.execute('INSERT INTO quoted_minute_closes VALUES (?,?,?,?,?)', [stamp, 'CL', 'Z26-F27', 1., stamp])

    def test_preview_does_not_change_files(self):
        before = self.target.read_bytes(), self.spool.read_bytes()
        report = clear_minutes(self.target, self.spool, now=self.now)
        self.assertFalse(report['applied'])
        self.assertEqual((report['minute_rows'], report['buffer_rows'], report['live_markers']), (1, 1, 1))
        self.assertEqual((self.target.read_bytes(), self.spool.read_bytes()), before)

    def test_apply_preserves_old_future_and_seac_rows_and_backs_up_both_files(self):
        report = clear_minutes(self.target, self.spool, now=self.now, apply=True)
        self.assertTrue(report['applied'])
        with duckdb.connect(str(self.target), read_only=True) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM spread_prices').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM live_spread_keys').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT price FROM seac_settlements').fetchone()[0], 70.)
        with duckdb.connect(report['backup'], read_only=True) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM spread_prices').fetchone()[0], 3)
        with closing(sqlite3.connect(str(self.spool))) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM quoted_minute_closes').fetchone()[0], 2)
        with closing(sqlite3.connect(report['buffer_backup'])) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM quoted_minute_closes').fetchone()[0], 3)

    def test_active_recorder_lock_prevents_cleanup(self):
        with writer_lock(self.spool, timeout=0):
            with self.assertRaises(TimeoutError):
                clear_minutes(self.target, self.spool, now=self.now, apply=True)


if __name__ == '__main__':
    unittest.main()
