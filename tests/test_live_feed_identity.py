from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from market_data.live_feed import LiveFeed, update_instrument


def event(item, instrument, bid='.75', ask='.77'):
    values = dict(instrumentId=instrument, bidPrice=bid, askPrice=ask,
                  bidQuantity='10', askQuantity='20')
    return SimpleNamespace(getItemName=lambda: item, getValue=values.get, isSnapshot=lambda: False)


class LiveIdentityTests(unittest.TestCase):
    def test_payload_identity_overrides_swapped_subscription_item(self):
        update = event('657742799048791708-2', '3905701166848556219')
        self.assertEqual(update_instrument(update, {'TT-657742799048791708', 'TT-3905701166848556219'}),
                         'TT-3905701166848556219')

    def test_missing_invalid_and_unrequested_identity_are_rejected(self):
        for instrument in (None, '', '1.23e18', '999', '１２３'):
            with self.subTest(instrument=instrument):
                with self.assertRaises(ValueError):
                    update_instrument(event('123-2', instrument), {'TT-123'})

    def test_listener_and_recorder_use_payload_identity(self):
        feed = LiveFeed()
        feed.metadata = {
            'TT-123': dict(product='CL', route='CL', weights={'CL:V27': 1, 'CL:X27': -1}),
            'TT-456': dict(product='CL', route='CL', weights={'CL:V27': 1, 'CL:Z27': -1})}
        feed.recorder = Mock()
        client = Mock()
        with patch('market_data.live_feed.credentials', return_value={'CL': ('test', 'secret')}), \
             patch('lightstreamer.client.LightstreamerClient', return_value=client):
            feed._synchronize(feed.generation)
        subscription = client.subscribe.call_args.args[0]
        listener = next(listener for listener in subscription.getListeners()
                        if hasattr(listener, 'onItemUpdate'))
        listener.onSubscription()
        feed.groups['0'] = 'CONNECTED:WS-STREAMING'
        listener.onItemUpdate(event('123-2', '456', bid='1.44', ask='1.47'))
        self.assertNotIn('TT-123', feed.books)
        self.assertEqual(feed.books['TT-456']['bid'], 1.44)
        self.assertEqual(feed.books['TT-456']['source_item'], '123-2')
        self.assertEqual(feed.recorder.record.call_args.args[0], feed.metadata['TT-456'])
        listener.onItemUpdate(event('123-2', None))
        listener.onItemUpdate(event('123-2', '999'))
        self.assertEqual(set(feed.books), {'TT-456'})
        self.assertEqual(feed.recorder.record.call_count, 1)


if __name__ == '__main__':
    unittest.main()
