"""Price plots preserve sequential spacing without daily reference levels."""
import unittest
from unittest.mock import patch

import pandas as pd

import intraday_dashboard as dashboard


class PricePlotTests(unittest.TestCase):
    def test_weekend_gap_and_selected_window_without_daily_levels(self):
        history = pd.DataFrame(
            {"price": [7., 9., 12., 10., 11., 15., 8.]},
            index=pd.to_datetime([
                "2026-12-03T12:00Z", "2026-12-03T16:00Z",
                "2026-12-04T09:00Z", "2026-12-04T12:00Z", "2026-12-04T16:00Z",
                "2026-12-07T09:00Z", "2026-12-07T12:00Z",
            ]),
        )
        start, end = pd.Timestamp('2026-12-04', tz='UTC'), pd.Timestamp('2026-12-07T13:00Z')
        with patch.object(dashboard, 'session_window', return_value=(start, end)), \
             patch.object(dashboard, 'load_session_minutes', return_value=history) as loader:
            figure = dashboard.plot_contract({'product': 'CL', 'expression': 'F27-G27'}, 4)
        loader.assert_called_once_with('CL', 'F27-G27', 4, now=end, calendar_timezone='Europe/London')
        price, = figure.data
        self.assertEqual(list(price.x), [0, 1, 2, 3, 4])
        self.assertEqual(list(price.y), [12., 10., 11., 15., 8.])
        self.assertEqual(price.name, 'Minute price')

    def test_single_point_day_without_reference_annotations(self):
        history = pd.DataFrame({'price': [2.]}, index=pd.to_datetime(['2026-12-07T09:00Z']))
        window = pd.Timestamp('2026-12-07', tz='UTC'), pd.Timestamp('2026-12-07T13:00Z')
        with patch.object(dashboard, 'session_window', return_value=window), \
             patch.object(dashboard, 'load_session_minutes', return_value=history):
            figure = dashboard.plot_contract({'product': 'CL', 'expression': 'F27'}, 1)
        self.assertEqual(len(figure.data), 1)
        self.assertEqual(list(figure.data[0].y), [2.])
        self.assertFalse(figure.layout.annotations)


if __name__ == '__main__':
    unittest.main()
