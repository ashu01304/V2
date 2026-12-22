"""Shared session reference rebases history and live quotes without new reads."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import pandas as pd
from dash import no_update

from analysis.session_overlay import make_session_overlay, session_baseline, zero_reference_minute
from dashboard_components import minute_charts as charts


class SessionZeroReferenceTests(unittest.TestCase):
    def setUp(self):
        self.minutes = pd.DataFrame({'price': [10., 12., 16., 20., 23., 27.]},
            index=pd.to_datetime(['2026-11-24T23:00Z', '2026-11-24T23:02Z', '2026-11-24T23:04Z',
                                  '2026-11-25T23:00Z', '2026-11-25T23:02Z', '2026-11-25T23:04Z']))
        self.selection = {'symbol': 'CL', 'expression': 'F27-G27'}
        self.data = {'selection': self.selection, 'past_days': 8,
                     'timestamps': [t.isoformat() for t in self.minutes.index],
                     'prices': self.minutes.price.tolist()}
        self.quote = {'timestamp': '2026-11-25T23:05Z', 'value': 29.}

    def test_each_session_and_live_marker_use_the_selected_reference(self):
        original = self.minutes.copy(deep=True)
        figure = make_session_overlay(self.minutes, 'CL', 'F27-G27', zero_at=2, live_quote=self.quote)
        self.assertEqual(figure.data[0].y[2], 0)
        self.assertEqual(figure.data[1].y[2], 0)
        self.assertEqual(figure.data[0].y[0], -2)
        self.assertEqual(figure.data[1].y[4], 4)
        self.assertEqual(figure.data[-1].y[0], 6)
        line = next(s for s in figure.layout.shapes if s.name == 'zero-reference')
        self.assertEqual((line.x0, line.x1), (2, 2))
        pd.testing.assert_frame_equal(original, self.minutes)

    def test_nearest_observation_ties_choose_earlier_and_bounds_are_clamped(self):
        self.assertEqual(session_baseline(pd.Series([10., 12.], index=[0, 2]), 1), (10., 0))
        self.assertEqual(session_baseline(pd.Series([10., 12.], index=[1, 4]), 3), (12., 4))
        self.assertEqual(zero_reference_minute(-10), 0)
        self.assertEqual(zero_reference_minute(9999), 1379)
        with self.assertRaises(ValueError):
            zero_reference_minute(float('nan'))

    def test_shared_callback_rebases_from_loaded_data_and_keeps_reference_on_refresh(self):
        figure = charts.update_overlay_chart(self.data, ['yes']).to_plotly_json()
        index = next(i for i, s in enumerate(figure['layout']['shapes']) if s.get('name') == 'zero-reference')
        with patch.object(charts, 'load_session_minutes', side_effect=AssertionError('Unexpected reload')), \
             patch.object(charts, 'ctx', SimpleNamespace(triggered_id='popup-overlay-chart')):
            updated = charts.redraw_overlay_chart(self.data, ['yes'], {f'shapes[{index}].x0': 2}, figure)
            self.assertEqual(updated.data[0].y[2], 0)
            self.assertEqual(updated.layout.meta['zeroAt'], 2)
            self.assertEqual(updated.layout.uirevision, figure['layout']['uirevision'])
            self.assertIs(charts.redraw_overlay_chart(self.data, ['yes'], {'xaxis.range[0]': 50}, figure), no_update)
        with patch.object(charts, 'ctx', SimpleNamespace(triggered_id='popup-overlay-data')):
            refreshed = charts.redraw_overlay_chart(self.data, ['yes'], None, updated.to_plotly_json())
            self.assertEqual(refreshed.layout.meta['zeroAt'], 2)
            other = {**self.data, 'selection': {**self.selection, 'expression': 'G27-H27'}}
            self.assertEqual(charts.redraw_overlay_chart(other, ['yes'], None, updated.to_plotly_json()).layout.meta['zeroAt'], 0)

    def test_switching_off_restores_prices_and_switching_on_keeps_reference(self):
        zero = charts.update_overlay_chart(self.data, ['yes'], 2).to_plotly_json()
        with patch.object(charts, 'ctx', SimpleNamespace(triggered_id='popup-overlay-zero-base')):
            level = charts.redraw_overlay_chart(self.data, [], None, zero)
            self.assertEqual(level.data[0].y[2], 12)
            self.assertFalse(level.layout.meta['zeroReference'])
            self.assertFalse(level.layout.shapes)
            restored = charts.redraw_overlay_chart(self.data, ['yes'], None, level.to_plotly_json())
            self.assertEqual(restored.layout.meta['zeroAt'], 2)
            self.assertEqual(restored.data[0].y[2], 0)

    def test_live_refresh_uses_the_same_reference_without_loading_history(self):
        figure = charts.update_overlay_chart(self.data, ['yes'], 2).to_plotly_json()
        with patch.object(charts, 'fetch_live_quote', return_value=self.quote), \
             patch.object(charts, 'load_session_minutes', side_effect=AssertionError('Unexpected reload')):
            payload, _ = charts.refresh_minute_live_markers(1, self.selection, self.data, ['yes'], {}, figure)
        self.assertEqual(payload['zero_at'], 2)
        self.assertEqual(payload['overlay']['y'], [6])


if __name__ == '__main__':
    unittest.main()
