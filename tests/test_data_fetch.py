"""Background fetch launch and dashboard status without running the updater."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from dash import Dash, html

from dashboard_components.data_fetch import BackgroundDataFetch
from dashboard_components import seac_experiment as seac


class DataFetchTests(unittest.TestCase):
    def test_launch_is_nonblocking_uses_current_python_and_deduplicates(self):
        with TemporaryDirectory() as directory, patch('dashboard_components.data_fetch.subprocess.Popen') as spawn:
            child = spawn.return_value
            child.poll.return_value = None
            fetch = BackgroundDataFetch(directory)
            self.assertTrue(fetch.start()[1])
            command = spawn.call_args.args[0]
            self.assertEqual(command, [sys.executable, '-B', '-u', '-m', 'market_data.watch'])
            options = spawn.call_args.kwargs
            self.assertEqual(options['cwd'], Path(directory))
            self.assertEqual(options['stdin'], subprocess.DEVNULL)
            self.assertEqual(options['stderr'], subprocess.STDOUT)
            self.assertNotEqual(options['stdout'], subprocess.PIPE)
            if sys.platform == 'win32':
                self.assertTrue(options['creationflags'] & subprocess.CREATE_NO_WINDOW)
                self.assertTrue(options['creationflags'] & subprocess.CREATE_NEW_PROCESS_GROUP)
            self.assertTrue(fetch.start()[1])
            spawn.assert_called_once()
            child.wait.assert_not_called()
            child.communicate.assert_not_called()
            child.poll.return_value = 0
            self.assertEqual(fetch.status(), ('Fetch complete. Press Plot to refresh.', False))
            child.poll.return_value = 1
            self.assertIn('failed', fetch.status()[0])
            self.assertFalse(fetch.status()[1])
            self.assertTrue(fetch.start()[1])
            self.assertEqual(spawn.call_count, 2)

    def test_launch_error_is_reported_without_leaving_button_disabled(self):
        with TemporaryDirectory() as directory, patch('dashboard_components.data_fetch.subprocess.Popen', side_effect=OSError('launch failed')):
            fetch = BackgroundDataFetch(directory)
            with self.assertLogs('dashboard_components.data_fetch', level='ERROR'):
                message, running = fetch.start()
            self.assertIn('Could not start', message)
            self.assertFalse(running)

    def test_dashboard_only_starts_on_button_click_and_polls_without_restarting(self):
        app = Dash(__name__)
        app.layout = html.Div()
        seac.register_seac_callbacks(app)
        key = next(key for key in app.callback_map if 'seac-fetch-status.children' in key)
        callback = app.callback_map[key]['callback'].__wrapped__
        with patch.object(seac, 'data_fetch') as fetch:
            fetch.start.return_value = ('Fetching data', True)
            fetch.status.return_value = ('Done', False)
            with patch.object(seac, 'ctx', SimpleNamespace(triggered_id='seac-fetch-data')):
                self.assertEqual(callback(1, 0), ('Fetching data', True, False))
            with patch.object(seac, 'ctx', SimpleNamespace(triggered_id='seac-fetch-poll')):
                self.assertEqual(callback(1, 1), ('Done', False, True))
            fetch.start.assert_called_once()
            fetch.status.assert_called_once()


if __name__ == '__main__':
    unittest.main()
