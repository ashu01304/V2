"""Exact chart navigation without production database reads or live servers."""
import ast
from pathlib import Path
import unittest
from threading import Lock
from unittest.mock import Mock, patch

import pandas as pd
import plotly.graph_objects as go
from dash import ALL, Dash, Input, Output, State, ctx, dcc, html, no_update, set_props

from dashboard_components import main_chart_link as links
from dashboard_components.dashboard_links import read_chart_link, structure_query
from dashboard_components import seac_experiment as seac


class MainChartLinkTests(unittest.TestCase):
    def test_exact_structure_round_trip_including_outright_and_cross_year(self):
        for product, expression in [('CL-CO', 'Z27-3*F28+3*G28-H28'),
                                    ('CL', 'F27'), ('NG', '-2*F27+2*H27')]:
            self.assertEqual(read_chart_link(structure_query(product, expression)),
                             dict(product=product, expression=expression))
        self.assertEqual(read_chart_link(structure_query('CL', 'CL F27 2MF'))['expression'],
                         'F27-2*H27+K27')

    def test_invalid_links_do_not_load_a_database(self):
        with patch.object(links, 'MarketData') as database:
            self.assertIsNone(links.load_linked_chart(''))
            for product, expression in [('INVALID', 'F27'), ('CL', 'F27 garbage'),
                                        ('CL', 'CO F27 OUT'), ('CL', 'F27-F27')]:
                with self.assertRaises(ValueError):
                    links.load_linked_chart(structure_query(product, expression))
            database.assert_not_called()

    def test_custom_structure_is_calculated_directly_and_resources_are_closed(self):
        result = {'series': {2027: pd.DataFrame({'value': [.2, .3]}, index=[-2, -1])},
                  'combined': pd.DataFrame({2027: [.2, .3]}, index=[-2, -1])}
        with patch.object(links, 'MarketData') as database, \
             patch.object(links, 'Seasonality') as seasonality, \
             patch.object(links, 'SeasonalityPlotter') as plotter:
            seasonality.return_value.working_day_expression_seasonality.return_value = result
            plotter.return_value.build_seasonality_figure.return_value = go.Figure()
            figure, selected = links.load_linked_chart(
                structure_query('CL-CO', 'F27-3*G27+3*H27-J27'), {'CL-CO': 8})
            seasonality.return_value.working_day_expression_seasonality.assert_called_once_with(
                'CL-CO', 'F27-3*G27+3*H27-J27', 2020, 2027, 400)
            self.assertEqual(selected['expression'], 'F27-3*G27+3*H27-J27')
            self.assertEqual(selected['symbol'], 'CL-CO')
            self.assertEqual(selected['years'], [2027])
            database.return_value.close.assert_called_once()
            seasonality.return_value.close.assert_called_once()

    def test_missing_history_opens_explicit_no_data_figure(self):
        with patch.object(links, 'MarketData'), patch.object(links, 'Seasonality') as seasonality:
            seasonality.return_value.working_day_expression_seasonality.return_value = {'series': {}}
            figure, selected = links.load_linked_chart(structure_query('CL', 'F27-G27'))
            self.assertIsNone(selected)
            self.assertIn('No historical settlement data', figure.layout.annotations[0].text)

    def test_8057_link_includes_pending_month_editor_changes(self):
        app = Dash(__name__)
        seac.register_seac_callbacks(app)
        key = next(key for key in app.callback_map if 'seac-open-main.href' in key)
        callback = app.callback_map[key]['callback'].__wrapped__
        url, title = callback('CL-CO', [{'F27': {'count': 1, 'structure': 'fly'}}],
                              'F27', 2, 'defly')
        self.assertTrue(url.startswith('http://127.0.0.1:8050/?'))
        self.assertEqual(read_chart_link(url.split('?', 1)[1])['expression'],
                         '2*F27-6*G27+6*H27-2*J27')
        self.assertIsNone(callback('CL', [{'F27': 0}], None, 1, 'fly')[0])

    def test_main_popup_callback_opens_url_without_a_matrix_entry(self):
        app = Dash(__name__)
        app.layout = html.Div([dcc.Location(id='main-url'),
                               dcc.Graph(id='seasonality-chart'), html.Div(id='chart-modal'),
                               dcc.Store(id='selected-cell'), dcc.Store(id='product-year-preferences'),
                               html.Button(id='close-modal'), html.Div(id='modal-backdrop')])
        source = ast.parse(Path('dashboard.py').read_text(encoding='utf-8'))
        callback = next(node for node in source.body if isinstance(node, ast.FunctionDef)
                        and node.name == 'toggle_chart')
        selected = dict(symbol='CL-CO', expression='F27-3*G27+3*H27-J27', years=[2027])
        load = Mock(return_value=(go.Figure(), selected))
        namespace = dict(app=app, Input=Input, Output=Output, State=State, ALL=ALL, ctx=ctx,
                         no_update=no_update, set_props=set_props, load_linked_chart=load,
                         message_figure=links.message_figure, log_dashboard=Mock())
        exec(compile(ast.Module(body=[callback], type_ignores=[]), 'dashboard.py', 'exec'), namespace)
        key = next(key for key in app.callback_map if 'seasonality-chart.figure' in key)
        query = structure_query('CL-CO', selected['expression'])
        payload = {
            'output': key,
            'outputs': [{'id': 'seasonality-chart', 'property': 'figure'},
                        {'id': 'chart-modal', 'property': 'style'},
                        {'id': 'selected-cell', 'property': 'data'}],
            'inputs': [{'id': [], 'property': 'active_cell', 'value': []},
                       {'id': 'close-modal', 'property': 'n_clicks', 'value': 0},
                       {'id': 'modal-backdrop', 'property': 'n_clicks', 'value': 0},
                       {'id': 'main-url', 'property': 'search', 'value': query}],
            'state': [{'id': 'selected-cell', 'property': 'data', 'value': None},
                      {'id': 'product-year-preferences', 'property': 'data', 'value': {}}],
            'changedPropIds': ['main-url.search']}
        client = app.server.test_client()
        response = client.post('/_dash-update-component', json=payload)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = response.get_json()['response']
        self.assertEqual(body['chart-modal']['style']['display'], 'flex')
        self.assertEqual(body['selected-cell']['data'], selected)
        load.assert_called_once_with(query, {})
        # Dash's first load may have no triggered input; the URL must still open.
        payload['changedPropIds'] = []
        response = client.post('/_dash-update-component', json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['response']['selected-cell']['data'], selected)
        # A later ordinary table click takes priority over the original URL.
        table_id = {'type': 'contracts-table', 'product': 'CL'}
        result = {'series': {2027: []}, 'combined': pd.DataFrame({2027: [1]}, index=[-10])}
        namespace.update(state_lock=Lock(),
                         dashboard_state={'results': {('CL', 'F27-G27'): result},
                                          'displays': {'CL': pd.DataFrame({'Contract': ['F27']})}},
                         universe={'contracts': {'F27': {'1MS': 'F27-G27'}}},
                         plotter=Mock())
        namespace['plotter'].build_seasonality_figure.return_value = go.Figure()
        import json
        table_key = json.dumps(table_id, separators=(',', ':'), sort_keys=True)
        payload['inputs'][0] = [dict(id=table_id, property='active_cell',
                                     value={'row': 0, 'column_id': '1MS'})]
        payload['changedPropIds'] = [table_key + '.active_cell']
        response = client.post('/_dash-update-component', json=payload)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(response.get_json()['response']['selected-cell']['data']['expression'], 'F27-G27')
        self.assertEqual(load.call_count, 2)


if __name__ == '__main__':
    unittest.main()
