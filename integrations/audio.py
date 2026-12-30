"""Observable PCM channel quality, reset on each finalized utterance."""

import math
from array import array


class Levels:
    def __init__(self):
        self.count = 0
        self.energy = 0
        self.clips = 0

    def frame(self, pcm):
        samples = array("h")
        samples.frombytes(bytes(pcm))
        self.count += len(samples)
        self.energy += sum(x * x for x in samples)
        self.clips += sum(abs(x) >= 32760 for x in samples)

    def take(self):
        count = self.count
        rms = (self.energy / max(1, count)) ** 0.5
        result = {
            "sample_ms": round(count * 1000 / 16000),
            "rms_dbfs": round(20 * math.log10(max(rms, 1) / 32768), 1),
            "clipped_samples": self.clips,
        }
        self.__init__()
        return result
