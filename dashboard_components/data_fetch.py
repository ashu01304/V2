"""Launch the existing updater independently of dashboard requests."""

import logging
from pathlib import Path
import subprocess
import sys
from threading import Lock


class BackgroundDataFetch:
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else Path(__file__).resolve().parents[1]
        self.process = None
        self.lock = Lock()

    def start(self):
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                return 'Fetching data…', True
            try:
                log_path = self.root / 'data' / 'market_data_fetch.log'
                log_path.parent.mkdir(parents=True, exist_ok=True)
                options = {'creationflags': subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if sys.platform == 'win32' else {'start_new_session': True}
                with log_path.open('ab') as output:
                    self.process = subprocess.Popen(
                        [sys.executable, '-B', '-u', '-m', 'market_data.watch'], cwd=self.root,
                        stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                        close_fds=True, **options,
                    )
                return 'Fetching data…', True
            except OSError:
                logging.getLogger(__name__).exception('Could not start market-data fetch')
                return 'Could not start fetch. Check the dashboard log.', False

    def status(self):
        with self.lock:
            if self.process is None:
                return '', False
            code = self.process.poll()
            if code is None:
                return 'Fetching data…', True
            if code == 0:
                return 'Fetch complete. Press Plot to refresh.', False
            return 'Fetch failed. See data/market_data_fetch.log.', False


data_fetch = BackgroundDataFetch()
