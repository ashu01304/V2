from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch
import unittest

from dash import no_update
from dashboard_components.price_alerts import evaluate_alert, make_alert


class ManualAlertControlTests(unittest.TestCase):
    def test_draft_value_is_visible_but_alert_still_uses_saved_target(self):
        import alerts_dashboard as dashboard
        row = make_alert('CL', 'F27-G27', .1, 'above', alert_id='draft')
        quote = dict(data=dict(bid=.08, ask=.10, timestamp=datetime.now(timezone.utc).isoformat()))
        with patch.object(dashboard, 'WorkflowLiveClient') as client:
            client.return_value.client.live_many.return_value = [quote]
            cards = dashboard.refresh_alerts([row], 1, drafts={'draft': '0.07'})[0]
        control = cards[0].children[1].children[1]
        self.assertEqual(control.children[1].value, '0.07')
        self.assertFalse(control.children[2].disabled)
        self.assertNotIn('blinking', cards[0].children[2].className)
        self.assertEqual(row['target'], .1)

    def test_better_ticks_follow_condition_direction(self):
        now = datetime.now(timezone.utc)
        for direction, target, expected in [('above', .05, '4 ticks better'),
                                             ('below', .12, '3 ticks better'),
                                             ('above', .09, 'Target reached')]:
            alert = make_alert('CL', 'F27-G27', target, direction)
            result = evaluate_alert(alert, dict(bid=.08, ask=.10, timestamp=now.isoformat()), now=now)
            self.assertEqual(result['label'], expected)
            self.assertEqual(result['ticks'], 0)

    def test_price_updates_preserve_last_manual_order_until_sort_is_requested(self):
        import alerts_dashboard as dashboard
        saved = [make_alert('CL', 'F27-G27', target, 'above', alert_id=key) for key, target in [('a', .1), ('b', .2)]]
        quote = dict(data=dict(bid=.18, ask=.20, timestamp=datetime.now(timezone.utc).isoformat()))
        with patch.object(dashboard, 'WorkflowLiveClient') as client:
            client.return_value.client.live_many.return_value = [quote]
            fixed = dashboard.refresh_alerts(saved, 1, display_order=['a', 'b'])[0]
            sorted_cards = dashboard.refresh_alerts(saved, 2, sort='closest', display_order=['a', 'b'])[0]
        self.assertEqual([card.id['id'] for card in fixed], ['a', 'b'])
        self.assertEqual([card.id['id'] for card in sorted_cards], ['b', 'a'])

    def test_confirmation_cannot_overwrite_a_target_changed_elsewhere(self):
        import alerts_dashboard as dashboard
        row = make_alert('CL', 'F27-G27', .2, 'above')
        approved = dict(id=row['id'], target=.3, previous=.1, text=row['text'], direction='above')
        context = SimpleNamespace(triggered_id='alerts-approved-target', triggered=[dict(value=approved)])
        with patch.object(dashboard, 'ctx', context), patch.object(dashboard, 'set_props') as restore:
            result = dashboard.manage_alerts(0, 0, [], [], approved, [row], None, 'CL', '', None, 'above')
        self.assertTrue(all(item is no_update for item in result))
        restore.assert_called_once_with({'type': 'alert-target', 'id': row['id']}, {'value': '0.20'})
