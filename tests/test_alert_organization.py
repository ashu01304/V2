import unittest
from types import SimpleNamespace
from unittest.mock import patch

from dashboard_components.price_alerts import make_alert, select_alerts, upsert_alert


class AlertOrganizationTests(unittest.TestCase):
    def alert(self, structure='F27-G27', target=.1, direction='above', product='CL', key='old'):
        return make_alert(product, structure, target, direction, alert_id=key)

    def test_equivalent_structure_updates_target_and_keeps_mute_and_id(self):
        original = {**self.alert('F27 1MF'), 'muted': True}
        rows, updated = upsert_alert([original], self.alert('F27-2*G27+H27', .2, key='new'))
        self.assertTrue(updated)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], 'old')
        self.assertEqual(rows[0]['target'], .2)
        self.assertTrue(rows[0]['muted'])

    def test_opposite_conditions_and_quantities_remain_separate(self):
        rows, updated = upsert_alert([self.alert()], self.alert(direction='below'))
        self.assertFalse(updated)
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0]['id'], rows[1]['id'])
        rows, _ = upsert_alert(rows, self.alert('2*F27-2*G27', key='two'))
        self.assertEqual(len(rows), 3)

    def test_existing_duplicates_collapse_when_updated(self):
        rows, _ = upsert_alert([self.alert(key='one'), self.alert(key='two')], self.alert(target=.3))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], 'one')
        self.assertEqual(rows[0]['target'], .3)

    def test_alert_form_updates_same_condition_but_adds_opposite_condition(self):
        import alerts_dashboard as dashboard
        context = SimpleNamespace(triggered_id='alerts-save', triggered=[{'value': 1}])
        saved = [{**self.alert(), 'muted': True}]
        with patch.object(dashboard, 'ctx', context):
            updated = dashboard.manage_alerts(1, 0, [], [], [], saved, None, 'CL', 'F27 1MS', .2, 'above')[0]
            opposite = dashboard.manage_alerts(2, 0, [], [], [], updated, None, 'CL', 'F27-G27', .05, 'below')[0]
        self.assertEqual(len(updated), 1)
        self.assertTrue(updated[0]['muted'])
        self.assertEqual(updated[0]['target'], .2)
        self.assertEqual(len(opposite), 2)

    def test_updates_allowed_at_limit_and_new_alerts_rejected(self):
        # Quantities are part of the structure's identity.
        saved = [self.alert(f'{i}*F27-{i}*G27', key=str(i)) for i in range(1, 65)]
        rows, updated = upsert_alert(saved, self.alert(target=.4, key='new'))
        self.assertTrue(updated)
        self.assertEqual(len(rows), 64)
        with self.assertRaises(ValueError):
            upsert_alert(saved, self.alert(direction='below'))

    def test_edit_merges_with_an_existing_condition(self):
        rows, _ = upsert_alert([self.alert(key='a'), self.alert(direction='below', key='b')],
                               self.alert(direction='below', target=.4, key='a'), editing='a')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['direction'], 'below')

    def test_search_matches_full_month_product_and_structure(self):
        rows = [(self.alert('H27 1MF', product='CL-CO'), {'price': .09})]
        self.assertEqual(len(select_alerts(rows, 'cl-co march fly')), 1)
        self.assertEqual(len(select_alerts(rows, 'H27')), 1)
        self.assertEqual(select_alerts(rows, 'april'), [])

    def test_symbol_search_matches_exact_products_case_insensitively(self):
        products = ['CL', 'CO', 'CL-CO', 'G', 'NG', 'HO', 'RB']
        rows = [(self.alert('H27 1MF', product=product, key=product), {'price': .09}) for product in products]
        for product in products:
            with self.subTest(product=product):
                self.assertEqual([row['product'] for row, _ in select_alerts(rows, product.lower())], [product])
        self.assertEqual([row['product'] for row, _ in select_alerts(rows, 'cl march fly')], ['CL'])
        self.assertEqual([row['product'] for row, _ in select_alerts(rows, 'CL-CO March fly')], ['CL-CO'])
        self.assertEqual([row['product'] for row, _ in select_alerts(rows, 'cl, ng')], ['CL', 'NG'])
        self.assertEqual(len(select_alerts(rows, 'H27')), len(products))

    def test_single_letter_symbol_does_not_match_month_names_or_other_symbols(self):
        rows = [(self.alert('Q27-U27', product=product, key=product), {'price': .09})
                for product in ['CL', 'G', 'NG']]
        self.assertEqual([row['product'] for row, _ in select_alerts(rows, 'g')], ['G'])
        self.assertEqual(len(select_alerts(rows, 'august')), 3)

    def test_closest_uses_absolute_gap_including_already_reached_and_missing_quotes(self):
        rows = [(self.alert(target=target, key=key), {'price': price})
                for key, target, price in [('far', -.5, .1), ('missing', .09, None), ('near', .11, .1), ('met', .1, .1)]]
        self.assertEqual([row['id'] for row, _ in select_alerts(rows, sort='closest')],
                         ['met', 'near', 'far', 'missing'])
        self.assertEqual([row['id'] for row, _ in select_alerts(rows)], ['far', 'missing', 'near', 'met'])
