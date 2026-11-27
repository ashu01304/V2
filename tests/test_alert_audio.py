from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, patch
import struct
import unittest
import wave

from dashboard_components.alert_audio import NativeAlertSound, bell_wave


class NativeAudioTests(unittest.TestCase):
    def test_bells_produce_finite_mono_pcm_with_expected_lengths(self):
        for bells in (1, 3):
            with wave.open(BytesIO(bell_wave(bells))) as audio:
                self.assertEqual(audio.getnchannels(), 1)
                self.assertEqual(audio.getsampwidth(), 2)
                self.assertEqual(audio.getframerate(), 22050)
                self.assertAlmostEqual(audio.getnframes() / 22050, .54 + (bells - 1) * .38, places=4)
                samples = struct.unpack('<' + 'h' * audio.getnframes(), audio.readframes(audio.getnframes()))
                self.assertGreater(max(samples), 1000)
                self.assertLess(max(map(abs, samples)), 32767)

    def test_only_one_or_three_bells_are_accepted(self):
        sound = NativeAlertSound()
        sound.available = True
        for bells in (0, 2, 4, '3', True, None):
            with self.assertRaises(ValueError):
                sound.play(bells)

    def test_sound_endpoint_uses_local_player(self):
        import alerts_dashboard as dashboard
        sound = SimpleNamespace(available=True, play=Mock())
        with patch.object(dashboard, 'native_alert_sound', sound):
            client = dashboard.app.server.test_client()
            self.assertTrue(client.get('/alert-sound').get_json()['available'])
            self.assertEqual(client.post('/alert-sound', json={'bells': 3}).status_code, 200)
            sound.play.assert_called_once_with(3)
            sound.available = False
            self.assertEqual(client.post('/alert-sound', json={'bells': 1}).status_code, 503)
