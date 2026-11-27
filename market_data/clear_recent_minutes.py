"""Back up and clear a recent minute window, including queued live closes."""

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import sqlite3
from uuid import uuid4

import duckdb

from .config import DATABASE_PATH, DATA_DIR
from .publication import atomic_publish, writer_lock


def clear_minutes(database_path=DATABASE_PATH, spool_path=DATA_DIR / 'live_minute_buffer.sqlite3',
                  *, days=7, now=None, apply=False):
    if not isinstance(days, int) or days < 1:
        raise ValueError('Days must be a positive whole number.')
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError('The reference time must include a timezone.')
    end = now.astimezone(timezone.utc).replace(second=0, microsecond=0) + timedelta(minutes=1)
    start = end - timedelta(days=days)
    target, spool = Path(database_path).resolve(), Path(spool_path).resolve()
    if not target.is_file():
        raise FileNotFoundError(target)
    token = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S') + '_' + uuid4().hex[:8]
    backup = target.with_name(f'{target.stem}.before_minute_clear_{token}.duckdb')
    spool_backup = spool.with_name(f'{spool.stem}.before_minute_clear_{token}.sqlite3')
    working = target.with_name(f'.minute_clear_{token}.duckdb')
    report = dict(start=start.isoformat(), end_exclusive=end.isoformat(), applied=False)
    # The recorder holds the buffer lock for its entire lifetime. Fail immediately
    # rather than clearing data underneath an active recorder or another writer.
    with writer_lock(spool, timeout=0), writer_lock(target, timeout=0):
        with duckdb.connect(str(target), read_only=True) as db:
            report['minute_rows'] = db.execute(
                'SELECT COUNT(*) FROM spread_prices WHERE timestamp>=? AND timestamp<?', [start, end]).fetchone()[0]
            report['live_markers'] = db.execute(
                'SELECT COUNT(*) FROM live_spread_keys WHERE timestamp>=? AND timestamp<?', [start, end]).fetchone()[0]
            total = db.execute('SELECT COUNT(*) FROM spread_prices').fetchone()[0]
            settlements = db.execute('SELECT COUNT(*), BIT_XOR(HASH(symbol,contract_code,trading_date,price)) FROM seac_settlements').fetchone()
        buffer = None
        try:
            report['buffer_rows'] = 0
            if spool.exists():
                buffer = sqlite3.connect(str(spool), timeout=5)
                exists = buffer.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='quoted_minute_closes'").fetchone()
                if exists:
                    report['buffer_rows'] = buffer.execute(
                        'SELECT COUNT(*) FROM quoted_minute_closes WHERE minute>=? AND minute<?',
                        [int(start.timestamp()), int(end.timestamp())]).fetchone()[0]
            if not apply:
                return report
            shutil.copy2(target, backup)
            report['backup'] = str(backup)
            if buffer is not None:
                with closing(sqlite3.connect(str(spool_backup))) as destination:
                    buffer.backup(destination)
                report['buffer_backup'] = str(spool_backup)
            shutil.copy2(backup, working)
            with duckdb.connect(str(working)) as db:
                db.execute('BEGIN TRANSACTION')
                db.execute('DELETE FROM live_spread_keys WHERE timestamp>=? AND timestamp<?', [start, end])
                db.execute('DELETE FROM spread_prices WHERE timestamp>=? AND timestamp<?', [start, end])
                remaining = db.execute('SELECT COUNT(*) FROM spread_prices').fetchone()[0]
                after = db.execute('SELECT COUNT(*), BIT_XOR(HASH(symbol,contract_code,trading_date,price)) FROM seac_settlements').fetchone()
                if remaining != total - report['minute_rows'] or after != settlements:
                    raise RuntimeError('Cleanup validation failed; master was not changed.')
                db.execute('COMMIT')
                db.execute('CHECKPOINT')
            # Clear the durable queue first: if publication fails, missing queued
            # live rows are recoverable from its backup, and cannot refill the window.
            if buffer is not None and report['buffer_rows']:
                with buffer:
                    buffer.execute('DELETE FROM quoted_minute_closes WHERE minute>=? AND minute<?',
                                   [int(start.timestamp()), int(end.timestamp())])
            atomic_publish(working, target)
            report['applied'] = True
            report['remaining_minute_rows'] = remaining
            report['settlement_rows_unchanged'] = settlements[0]
            return report
        finally:
            if buffer is not None:
                buffer.close()
            working.unlink(missing_ok=True)


def main():
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--days', type=int, default=7)
    parser.add_argument('--apply', action='store_true', help='Apply cleanup; otherwise only show row counts.')
    args = parser.parse_args()
    print(json.dumps(clear_minutes(days=args.days, apply=args.apply), indent=2))


if __name__ == '__main__':
    main()
