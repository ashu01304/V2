"""Shared selector transitions and independent per-dashboard instances."""
import unittest
from unittest.mock import patch

from dash import Dash, dcc, html

from dashboard_components.contract_selector import ContractSelector
from dashboard_components.price_alerts import builder_cell, make_alert


class ContractSelectorTests(unittest.TestCase):
    def setUp(self):
        self.patch = patch('dashboard_components.contract_selector.contract_months',
                           side_effect=lambda product, cells=None: ['F27', 'G27', 'H27', *(code for code in (cells or {}) if code not in ['F27', 'G27', 'H27'])])
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.selector = ContractSelector('test')
        self.state = {'product': 'CL', 'cells': {'F27': builder_cell(2, 'fly', 1)}, 'selected': None}

    def test_move_keeps_quantity_and_structure_and_replaces_destination(self):
        state = {**self.state, 'cells': {**self.state['cells'], 'G27': builder_cell(3, 'spread', 1)}}
        updated, result, *_ = self.selector.change('CL', 'fly', 2, state, 'test-month-move', move={'source': 'F27', 'target': 'G27'})
        self.assertNotIn('F27', updated['cells'])
        self.assertEqual(updated['cells']['G27'], builder_cell(2, 'fly', 1))
        self.assertEqual(result['expression'], '2*G27-4*H27+2*J27')
        self.assertIn('F27', state['cells'])  # Never mutate the caller's state.

    def test_invalid_moves_are_rejected(self):
        for source, target in [('F27', 'F27'), ('G27', 'H27'), ('F27', 'Z99')]:
            with self.subTest(source=source, target=target), self.assertRaises(ValueError):
                self.selector.change('CL', 'fly', 2, self.state, 'test-month-move', move={'source': source, 'target': target})

    def test_8060_retains_whole_count_validation(self):
        selector = ContractSelector('seac', commit_on_close=True, whole_counts=True)
        state = {**self.state, 'selected': 'F27'}
        with self.assertRaisesRegex(ValueError, 'whole number'):
            selector.change('CL', 'fly', 1.5, state, 'seac-close-month')

    def test_draft_edits_save_on_close_in_8060_mode(self):
        selector = ContractSelector('seac', default_kind='outright', commit_on_close=True)
        state, *_ = selector.change('CL', 'outright', 0, {}, {'type': 'seac-month', 'code': 'F27'})
        draft, result, *_ = selector.change('CL', 'fly', 2, state, 'seac-builder-count')
        self.assertEqual(result['expression'], '')
        saved, result, *_ = selector.change('CL', 'fly', 2, draft, 'seac-close-month')
        self.assertEqual(result['expression'], '2*F27-4*G27+2*H27')
        self.assertIsNone(saved['selected'])

    def test_immediate_edits_clear_and_product_switch(self):
        state, *_ = self.selector.change('CL', 'spread', 1, {}, {'type': 'test-month', 'code': 'G27'})
        state, result, *_ = self.selector.change('CL', 'defly', -2, state, 'test-builder-count')
        self.assertEqual(result['expression'], '-2*G27+6*H27-6*J27+2*K27')
        for trigger, product in [('test-builder-clear', 'CL'), ('test-product', 'NG')]:
            updated, result, *_ = self.selector.change(product, 'fly', 1, state, trigger)
            self.assertEqual(updated['cells'], {})
            self.assertEqual(result['expression'], '')

    def test_saved_alert_restores_the_original_construction_and_editor(self):
        cells = {'F27': builder_cell(-2, 'fly', 1)}
        alert = {**make_alert('CL', '-2*F27+4*G27-2*H27', 0, 'above'), 'builder_cells': cells}
        state, result, kind, count = self.selector.change('CL', 'spread', 1, {}, 'test-builder-load', load={'alert': alert})
        self.assertEqual(state['cells'], cells)
        self.assertEqual(state['selected'], 'F27')
        self.assertEqual((kind, count), ('fly', -2))
        self.assertEqual(result['expression'], alert['structure'])

    def test_alert_save_reset_token_clears_the_form(self):
        state, result, *_ = self.selector.change('CL', 'fly', 2, self.state,
                                                'test-builder-load', load={'token': 'saved'})
        self.assertEqual(state['cells'], {})
        self.assertIsNone(state['selected'])
        self.assertEqual(result['expression'], '')

    def test_two_instances_register_assets_once_and_have_distinct_ids(self):
        app = Dash(__name__)
        other = ContractSelector('other')
        app.layout = html.Div([dcc.Dropdown(['CL'], 'CL', id='test-product'), self.selector.layout(),
                               dcc.Dropdown(['CL'], 'CL', id='other-product'), other.layout()])
        self.selector.register(app)
        other.register(app)
        self.assertEqual(app.config.external_scripts.count('/contract-selector-assets/selector.js'), 1)
        client = app.server.test_client()
        self.assertEqual(client.get('/_dash-layout').status_code, 200)
        for name in ('selector.js', 'selector.css'):
            with client.get('/contract-selector-assets/' + name) as response:
                self.assertEqual(response.status_code, 200)
        self.assertEqual(client.get('/contract-selector-assets/unknown').status_code, 404)


if __name__ == '__main__':
    unittest.main()
