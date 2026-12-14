"""Bounded phrase cutting shared by the terminal and administrator diagnostics."""
from collections import deque

import numpy as np


class PhraseCutter:
    # Frames are 100 ms of mono audio at 16 kHz.
    def __init__(self, energy_threshold=0.008, silence_frames=8):
        self.threshold = energy_threshold
        self.silence_frames = silence_frames
        self.before = deque(maxlen=3)
        self.reset()

    def reset(self):
        self.before.clear()
        self.active, self.clip, self.quiet, self.speech_frames = False, [], 0, 0
        self.previous_support = False

    def push(self, frame):
        energy = float(np.sqrt(np.mean(frame * frame)))
        voiced = energy > self.threshold
        supports_speech = energy > self.threshold / 2
        result = None
        if voiced and not self.active:
            self.active, self.clip, self.quiet = True, list(self.before), 0
            self.speech_frames = int(self.previous_support)
        if self.active:
            self.clip.append(frame)
            self.speech_frames += int(supports_speech)
            self.quiet = 0 if voiced else self.quiet + 1
            if self.quiet >= self.silence_frames or len(self.clip) >= 160:
                # Retain quiet syllables near the onset without triggering on one loud frame.
                if self.speech_frames >= 2:
                    result = np.concatenate(self.clip)
                self.active, self.clip, self.quiet, self.speech_frames = False, [], 0, 0
        self.before.append(frame)
        self.previous_support = supports_speech
        return result


def diagnostic_clips(samples, silence_frames=8):
    """Feed a fixed recording through terminal cutting; never persist raw audio."""
    cutter = PhraseCutter(silence_frames=silence_frames)
    padded = np.pad(samples, (0, (-len(samples)) % 1600 + silence_frames * 1600))
    clips = []
    for start in range(0, len(padded), 1600):
        result = cutter.push(padded[start:start + 1600])
        if result is not None:
            clips.append(result)
    return clips
