from contextlib import ExitStack
from pathlib import Path
import shutil
from uuid import uuid4
import unittest
from unittest.mock import patch

import duckdb
import pandas as pd

from market_data.database import MasterDatabase
from market_data.sync import update


class RebuildTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parent
        directory = (root / ('rebuild_test_' + uuid4().hex)).resolve()
        assert directory.parent == root
        directory.mkdir()
        self.addCleanup(shutil.rmtree, directory)
        self.path = directory / 'master.duckdb'
        database = MasterDatabase(self.path)
        database._connection.execute("INSERT INTO spread_prices VALUES ('2026-10-01 00:00:00Z', 'CLZ26-F27', 999)")
        database._connection.execute("INSERT INTO seac_settlements VALUES ('CL', 'Z26', '2026-10-01', 999)")
        database.finish()
        database.close()

    def sources(self, empty=False):
        stack = ExitStack()
        self.addCleanup(stack.close)
        for module in ('spreads', 'settlements'):
            stack.enter_context(patch('market_data.sync.' + module + '.download',
                                     side_effect=lambda path: Path(path).write_text('fixture')))
        rows = [] if empty else [(['CLZ26-F27'], None),
                                (pd.Timestamp('2026-10-02', tz='UTC').to_pydatetime(), [1.25])]
        stack.enter_context(patch('market_data.sync.spreads.rows', side_effect=lambda _: (row for row in rows)))
        stack.enter_context(patch('market_data.sync.settlements.rows',
                                 side_effect=lambda _: iter([('CL', 'Z26', '2026-10-02', 70.)])))

    def prices(self, path):
        connection = duckdb.connect(str(path), read_only=True)
        try:
            return (connection.execute('SELECT price FROM spread_prices ORDER BY timestamp').fetchall(),
                    connection.execute('SELECT price FROM seac_settlements ORDER BY trading_date').fetchall())
        finally:
            connection.close()

    def test_rebuild_replaces_old_rows_and_preserves_backup(self):
        self.sources()
        update(self.path, rebuild=True)
        self.assertEqual(self.prices(self.path), ([(1.25,)], [(70.,)]))
        backups = list(self.path.parent.glob('master.before_rebuild_*.duckdb'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(self.prices(backups[0]), ([(999.,)], [(999.,)]))

    def test_empty_download_does_not_replace_original(self):
        self.sources(empty=True)
        original = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'nonempty'):
            update(self.path, rebuild=True)
        self.assertEqual(self.path.read_bytes(), original)

    def test_download_failure_does_not_replace_original(self):
        original = self.path.read_bytes()
        with patch('market_data.sync.spreads.download', side_effect=RuntimeError('download failed')):
            with self.assertRaisesRegex(RuntimeError, 'download failed'):
                update(self.path, rebuild=True)
        self.assertEqual(self.path.read_bytes(), original)

    def test_normal_update_still_retains_old_history(self):
        self.sources()
        update(self.path)
        self.assertEqual(self.prices(self.path), ([(999.,), (1.25,)], [(999.,), (70.,)]))


if __name__ == '__main__':
    unittest.main()
