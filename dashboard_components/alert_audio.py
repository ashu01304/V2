"""Local Windows bells, independent of browser autoplay permissions."""
from functools import lru_cache
from io import BytesIO
from math import exp, pi, sin
import struct
from threading import Lock, Thread
import wave

try:
    import winsound
except ImportError:
    winsound = None


@lru_cache(maxsize=2)
def bell_wave(bells):
    if bells not in (1, 3):
        raise ValueError('Use one or three bells.')
    rate, spacing, duration = 22050, .38, .54
    samples = []
    for index in range(round((duration + (bells - 1) * spacing) * rate)):
        time = index / rate
        value = 0.
        for bell in range(bells):
            age = time - bell * spacing
            if not 0 <= age < duration:
                continue
            envelope = age / .008 if age < .008 else exp(-10.6 * (age - .008))
            phase = 2 * pi * (1318.51 * age + 78.4 * .025 * (1 - exp(-age / .025)))
            tone = sin(phase) + .25 * sin(2 * phase) + .12 * sin(3 * phase) + .04 * sin(4 * phase)
            value += .24 * envelope * tone / 1.41
        samples.append(struct.pack('<h', round(max(-1., min(1., value)) * 32767)))
    output = BytesIO()
    with wave.open(output, 'wb') as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(b''.join(samples))
    return output.getvalue()


class NativeAlertSound:
    def __init__(self):
        self.available = winsound is not None
        self._lock = Lock()
        self._pending = 0
        self._playing = False

    def play(self, bells):
        if not self.available:
            raise RuntimeError('Windows audio is unavailable.')
        if type(bells) is not int or bells not in (1, 3):
            raise ValueError('Use one or three bells.')
        with self._lock:
            self._pending = max(self._pending, bells)
            if not self._playing:
                self._playing = True
                Thread(target=self._drain, daemon=True).start()

    def _drain(self):
        while True:
            with self._lock:
                bells, self._pending = self._pending, 0
                if not bells:
                    self._playing = False
                    return
            try:
                winsound.PlaySound(bell_wave(bells), winsound.SND_MEMORY | winsound.SND_NODEFAULT)
            except RuntimeError:
                with self._lock:
                    self._playing = False
                    self._pending = 0
                return
