from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from dashboard_components.price_alerts import (builder_cell, builder_expression, cells_from_alert,
                                              evaluate_alert, format_price, make_alert)


class PriceAlertTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 18, 12, tzinfo=timezone.utc)
        self.quote = dict(bid=.08, ask=.10, timestamp=self.now.isoformat())

    def alert(self, target=.09, direction='above'):
        return make_alert('CL', 'Z26 1MS', target, direction)

    def test_accepts_named_and_custom_structures(self):
        named = self.alert()
        custom = make_alert('CL', 'Z26-F27', .09, 'above')
        self.assertEqual(named['text'], custom['text'])
        self.assertEqual(make_alert('CL-CO', 'Z26 1MF', -.03, 'below')['product'], 'CL-CO')

    def test_rejects_invalid_target_product_and_outright(self):
        for arguments in [('CL', 'Z26 1MS', None), ('CL', 'Z26 1MS', float('nan')),
                          ('CL', 'Z26 1MS', float('inf')), ('CL', 'Z26', 1),
                          ('CL', 'CO Z26 1MS', 1), ('XXX', 'Z26 1MS', 1)]:
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                make_alert(*arguments, 'above')

    def test_above_and_below_include_equality(self):
        for direction in ('above', 'below'):
            result = evaluate_alert(self.alert(direction=direction), self.quote, now=self.now)
            self.assertEqual(result['state'], 'met')
            self.assertAlmostEqual(result['price'], .09)

    def test_old_bid_and_ask_preferences_always_use_midpoint(self):
        for basis in ('bid', 'ask'):
            result = evaluate_alert(dict(self.alert(), basis=basis), self.quote, now=self.now)
            self.assertAlmostEqual(result['price'], .09)
            self.assertEqual(result['state'], 'met')

    def test_negative_and_zero_targets_use_tick_distance(self):
        for target in (0, -.1):
            alert = self.alert(target=target)
            far = evaluate_alert(alert, dict(self.quote, bid=target-.21, ask=target-.19), now=self.now)
            near = evaluate_alert(alert, dict(self.quote, bid=target-.03, ask=target-.01), now=self.now)
            self.assertGreater(far['ticks'], near['ticks'])
            self.assertEqual(near['state'], 'watching')
            self.assertNotEqual(near['color'], '#35d99b')

    def test_stale_future_missing_sentinel_and_crossed_quotes_are_grey(self):
        cases = [None, {}, dict(self.quote, timestamp=(self.now-timedelta(seconds=121)).isoformat()),
                 dict(self.quote, timestamp=(self.now+timedelta(seconds=10)).isoformat()),
                 dict(self.quote, bid=-100), dict(self.quote, bid=.11, ask=.10),
                 dict(self.quote, ask=float('nan')), dict(self.quote, ask=None)]
        for quote in cases:
            with self.subTest(quote=quote):
                result = evaluate_alert(self.alert(), quote, now=self.now)
                self.assertEqual(result['state'], 'unavailable')
                self.assertIsNone(result['price'])

    def test_missing_side_is_not_replaced_with_cached_value(self):
        result = evaluate_alert(self.alert(), dict(self.quote, ask=None, value=99), now=self.now)
        self.assertEqual(result['state'], 'unavailable')

    def test_threshold_can_reset_when_price_moves_away(self):
        alert = self.alert(target=.05)
        self.assertEqual(evaluate_alert(alert, self.quote, now=self.now)['state'], 'met')
        self.assertEqual(evaluate_alert(alert, dict(self.quote, bid=.02, ask=.03), now=self.now)['state'], 'watching')

    def test_midpoint_and_target_precision_are_not_rounded_to_full_ticks(self):
        self.assertEqual(format_price(.085, 'CL'), '0.085')
        self.assertEqual(format_price(.005, 'CL'), '0.005')
        self.assertEqual(format_price(.09, 'CL'), '0.09')
        self.assertEqual(format_price(.1, 'HO'), '0.1000')

    def test_colour_boundaries_for_both_directions(self):
        for direction, sign in [('above', -1), ('below', 1)]:
            for ticks, level in [(0, 'met'), (-1, 'met'), (.5, 'near'), (1, 'near'),
                                 (1.5, 'approaching'), (2, 'approaching'), (2.01, 'far'), (3, 'far')]:
                with self.subTest(direction=direction, ticks=ticks):
                    price = -.1 + sign*ticks*.01
                    result = evaluate_alert(self.alert(target=-.1, direction=direction),
                                            dict(self.quote, bid=price-.005, ask=price+.005), now=self.now)
                    self.assertEqual(result['level'], level)


class AlertDashboardTests(unittest.TestCase):
    def test_routes_and_assets_are_available(self):
        from alerts_dashboard import app
        client = app.server.test_client()
        for route in ('/', '/_dash-layout', '/_dash-dependencies', '/assets/alerts.css'):
            with client.get(route) as response:
                self.assertEqual(response.status_code, 200)

    def test_duplicate_structure_alerts_share_one_live_request(self):
        from alerts_dashboard import refresh_alerts
        alerts = [make_alert('CL', 'Z26 1MS', target, 'above') for target in (.05, .1)]
        quote = dict(bid=.08, ask=.10, timestamp=datetime.now(timezone.utc).isoformat())
        with patch('alerts_dashboard.WorkflowLiveClient') as client:
            client.return_value.client.live_many.return_value = [dict(data=quote)]
            cards, summary, status = refresh_alerts(alerts, 1)
        self.assertEqual(len(cards), 2)
        self.assertEqual(summary, '2 alerts \u00b7 1 reached')
        client.return_value.client.live_many.assert_called_once_with([alerts[0]['text']])

    def test_add_edit_and_delete_keep_browser_records_consistent(self):
        import alerts_dashboard as dashboard
        def context(trigger):
            return patch.object(dashboard, 'ctx', SimpleNamespace(triggered_id=trigger, triggered=[dict(value=1)]))
        with context('alerts-save'):
            added = dashboard.manage_alerts(1, 0, [], [], [], [], None, 'CL', 'Z26 1MS', .1, 'above')
        records = added[0]
        key = records[0]['id']
        with context({'type': 'alert-edit', 'id': key}):
            editing = dashboard.manage_alerts(1, 0, [], [1], [], records, None, 'CL', '', None, 'above')
        self.assertEqual(editing[2], key)
        with context('alerts-save'):
            updated = dashboard.manage_alerts(2, 0, [], [], [], records, key, 'CL', 'Z26 1MS', .2, 'below')
        self.assertEqual(len(updated[0]), 1)
        self.assertEqual(updated[0][0]['target'], .2)
        with context({'type': 'alert-delete', 'id': key}):
            removed = dashboard.manage_alerts(2, 0, [1], [], [], updated[0], None, 'CL', '', None, 'above')
        self.assertEqual(removed[0], [])

    def test_inline_price_updates_save_zero_and_preserve_contract(self):
        import alerts_dashboard as dashboard
        row = make_alert('CL', 'Z26 1MS', .1, 'above')
        row['basis'] = 'bid'  # legacy saved data
        approved = dict(id=row['id'], target=0, previous=.1, text=row['text'], direction=row['direction'])
        context = SimpleNamespace(triggered_id='alerts-approved-target', triggered=[dict(value=approved)])
        with patch.object(dashboard, 'ctx', context):
            result = dashboard.manage_alerts(0, 0, [], [], approved, [row], None,
                                             'CL', '', None, 'above')
        self.assertEqual(result[0][0]['target'], 0)
        self.assertEqual(result[0][0]['basis'], 'mid')
        self.assertEqual(result[0][0]['text'], row['text'])


class AlertMonthBuilderTests(unittest.TestCase):
    def test_spread_fly_defly_and_year_rollover(self):
        for kind, expression in [('spread', 'Z26-F27'), ('fly', 'Z26-2*F27+G27'),
                                 ('defly', 'Z26-3*F27+3*G27-H27')]:
            with self.subTest(kind=kind):
                self.assertEqual(builder_expression({'Z26': builder_cell(1, kind, 1)}), expression)

    def test_spacing_negative_counts_and_combined_selections(self):
        self.assertEqual(builder_expression({'Z26': builder_cell(-2, 'fly', 2)}), '-2*Z26+4*G27-2*J27')
        self.assertEqual(builder_expression({'Z26': builder_cell(1, 'spread', 1),
                                             'F27': builder_cell(-1, 'spread', 1)}), 'Z26-2*F27+G27')

    def test_existing_typed_alert_restores_month_cells(self):
        alert = make_alert('CL', 'Z26 1MF', .1, 'above')
        cells = cells_from_alert(alert)
        self.assertEqual(cells['Z26'], dict(count=1, kind='fly', gap=1))
        restored = make_alert('CL', builder_expression(cells), .1, 'above')
        self.assertEqual(restored['text'], alert['text'])

    def test_saved_builder_preserves_construction_choices(self):
        cells = {'Z26': builder_cell(1, 'spread', 1), 'F27': builder_cell(-1, 'spread', 1)}
        alert = dict(make_alert('CL', builder_expression(cells), .1, 'above'), builder_cells=cells)
        self.assertEqual(cells_from_alert(alert), cells)

    def test_invalid_spacing_and_counts_are_rejected(self):
        for count, gap in [(None, 1), (float('nan'), 1), (1, 0), (1, 25), (1, 1.5)]:
            with self.subTest(count=count, gap=gap), self.assertRaises(ValueError):
                builder_cell(count, 'spread', gap)

    def test_changing_product_and_clearing_selection_reset_expression(self):
        import alerts_dashboard as dashboard
        old = dict(product='CL', cells={'Z26': builder_cell(1, 'fly', 1)}, selected='Z26')
        for trigger, product in [('alerts-product', 'CO'), ('alerts-builder-clear', 'CL')]:
            context = SimpleNamespace(triggered_id=trigger, triggered_prop_ids={trigger+'.value': trigger}, triggered=[dict(value=1)])
            with patch.object(dashboard, 'ctx', context), patch.object(dashboard, 'contract_months', return_value=['Z26', 'F27', 'G27']):
                result = dashboard.update_builder(product, 'fly', 1, 1, None, [], [], 0, old)
            self.assertEqual(result[0]['cells'], {})
            self.assertEqual(result[3], '')

    def test_old_nonadjacent_selection_keeps_its_expression_without_spacing_control(self):
        alert = make_alert('CL', 'Z26 2MF', .1, 'above')
        alert['builder_cells'] = {'Z26': builder_cell(1, 'fly', 2)}
        cells = cells_from_alert(alert)
        self.assertTrue(all(item['gap'] == 1 for item in cells.values()))
        self.assertEqual(builder_expression(cells), 'Z26-2*G27+J27')

    def test_closing_popup_preserves_the_selected_expression(self):
        import alerts_dashboard as dashboard
        state = dict(product='CL', cells={'Z26': builder_cell(1, 'fly', 1)}, selected='Z26')
        context = SimpleNamespace(triggered_id='alerts-close-month', triggered_prop_ids={}, triggered=[dict(value=1)])
        with patch.object(dashboard, 'ctx', context), patch.object(dashboard, 'contract_months', return_value=['Z26', 'F27', 'G27']):
            result = dashboard.update_builder('CL', 'fly', 1, 0, None, [], [], 1, state)
        self.assertEqual(result[3], 'Z26-2*F27+G27')
        self.assertEqual(result[7], {'display': 'none'})


if __name__ == '__main__':
    unittest.main()
