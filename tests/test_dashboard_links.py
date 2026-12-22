import unittest
from types import SimpleNamespace
from unittest.mock import patch

from dash import no_update
from dashboard_components.dashboard_links import read_chart_link, read_structure_link, structure_query
from dashboard_components.price_alerts import make_alert


class DashboardLinkTests(unittest.TestCase):
    def test_exact_chart_structure_round_trip_including_outright_and_cross_year(self):
        for product, expression in [('CL-CO', 'Z27-3*F28+3*G28-H28'),
                                    ('CL', 'F27'), ('NG', '-2*F27+2*H27')]:
            self.assertEqual(read_chart_link(structure_query(product, expression)),
                             dict(product=product, expression=expression))

    def test_direct_save_validates_alert_without_writing_server_data(self):
        import alerts_dashboard as dashboard
        client = dashboard.app.server.test_client()
        response = client.post('/alert-bridge/validate', json={
            'id': 'a' * 32, 'product': 'CL', 'structure': 'F27-2*G27+H27',
            'target': '-0.01', 'direction': 'below'})
        self.assertEqual(response.status_code, 200)
        alert = response.get_json()['alert']
        self.assertEqual(alert['target'], -.01)
        self.assertEqual(alert['direction'], 'below')
        self.assertFalse(alert['muted'])
        self.assertEqual(alert['id'], 'a' * 32)
        for invalid in [[], {}, {**alert, 'target': 'invalid'}, {**alert, 'product': 'invalid'}]:
            self.assertEqual(client.post('/alert-bridge/validate', json=invalid).status_code, 400)

    def test_fly_signs_and_product_round_trip(self):
        for product in ['CL', 'CL-CO']:
            linked = read_structure_link(structure_query(product, 'F27-2*G27+H27'))
            self.assertEqual(linked['product'], product)
            self.assertEqual(linked['expression'], 'F27-2*G27+H27')

    def test_named_spaced_structure_expands_for_chart(self):
        linked = read_structure_link(structure_query('CL', 'F27 2MF'))
        self.assertEqual(linked['expression'], 'F27-2*H27+K27')

    def test_missing_link_and_invalid_link(self):
        self.assertIsNone(read_structure_link(''))
        self.assertIsNone(read_structure_link('?product=CL'))
        with self.assertRaises(ValueError):
            read_structure_link('?product=INVALID&structure=F27-G27')

    def test_individual_mute_only_changes_selected_saved_alert(self):
        import alerts_dashboard as dashboard
        saved = [make_alert('CL', 'F27-G27', 0, 'above', alert_id=key) for key in ['one', 'two']]
        trigger = SimpleNamespace(triggered_id={'type': 'alert-mute', 'id': 'one'}, triggered=[{'value': 1}])
        with patch.object(dashboard, 'ctx', trigger):
            muted = dashboard.toggle_alert_mute([1, 0], saved)
            self.assertTrue(muted[0]['muted'])
            self.assertNotIn('muted', muted[1])
            self.assertFalse(dashboard.toggle_alert_mute([1, 0], muted)[0]['muted'])
        self.assertNotIn('muted', saved[0])

    def test_edit_keeps_mute_preference(self):
        import alerts_dashboard as dashboard
        saved = [{**make_alert('CL', 'F27-G27', 0, 'above', alert_id='one'), 'muted': True}]
        trigger = SimpleNamespace(triggered_id='alerts-save', triggered=[{'value': 1}])
        with patch.object(dashboard, 'ctx', trigger):
            result = dashboard.manage_alerts(1, 0, [], [], [], saved, 'one', 'CL', 'F27-G27', .1, 'below')
        self.assertTrue(result[0][0]['muted'])
        self.assertEqual(result[0][0]['target'], .1)
