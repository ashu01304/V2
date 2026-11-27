import unittest

from dashboard_components.price_alerts import builder_cell, builder_expression, make_alert, readable_structure


class ReadableStructureTests(unittest.TestCase):
    def describe(self, expression, product='CL'):
        return readable_structure(make_alert(product, expression, 0, 'above'))

    def test_screenshot_defly_uses_april_month_name(self):
        self.assertEqual(self.describe('J27-3*K27+3*M27-N27', 'CL-CO'), '1 Apr 2027 defly')

    def test_old_raw_expression_recovers_difference_of_flies(self):
        self.assertEqual(self.describe('H27-2*J27+2*M27-N27'), '1 Mar 2027 fly − 1 May 2027 fly')

    def test_signed_quantity(self):
        self.assertEqual(self.describe('-2*J27+6*K27-6*M27+2*N27'), '−2 Apr 2027 defly')

    def test_spacing_is_explicit(self):
        self.assertEqual(self.describe('H27 2MF'), '1 Mar 2027 fly (2-month spacing)')

    def test_year_boundary_is_unambiguous(self):
        self.assertEqual(self.describe('CL Z27 1MF - CL F28 1MF'), '1 Dec 2027 fly − 1 Jan 2028 fly')

    def test_saved_builder_construction_is_preserved(self):
        cells = {'H27': builder_cell(1, 'fly', 1), 'J27': builder_cell(-1, 'fly', 1)}
        alert = {**make_alert('CL', builder_expression(cells), 0, 'above'), 'builder_cells': cells}
        self.assertEqual(readable_structure(alert), '1 Mar 2027 fly − 1 Apr 2027 fly')

    def test_incorrect_saved_builder_never_changes_the_label(self):
        alert = {**make_alert('CL', 'H27-J27', 0, 'above'),
                 'builder_cells': {'H27': builder_cell(1, 'defly', 1)}}
        self.assertEqual(readable_structure(alert), '1 Mar 2027 spread')
