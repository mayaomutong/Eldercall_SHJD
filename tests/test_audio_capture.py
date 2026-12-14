from collections import deque
import numpy as np
from community_butler.audio_capture import PhraseCutter, diagnostic_clips


def test_pause_comparison_preserves_speech():
    # A short call followed by a 1-second pause splits under the current rule.
    voice = np.ones(8*1600, dtype=np.float32)*0.05
    samples = np.concatenate([np.zeros(4800), voice, np.zeros(16000), voice, np.zeros(32000)])
    current = diagnostic_clips(samples, 8)
    comparison = diagnostic_clips(samples, 14)
    assert len(current) == 2
    assert len(comparison) == 1
    assert sum(np.count_nonzero(c) for c in current) == np.count_nonzero(comparison[0])


def test_cutter_preserves_existing_splits_for_full_phrases():
    rng = np.random.default_rng(101)
    frames = [np.full(1600, level, dtype=np.float32) for level in
              np.concatenate([np.full(180,.05),np.zeros(20),rng.choice([0.,.05],100,p=[.8,.2]).repeat(6)])]
    before=deque(maxlen=3);active=False;clip=[];quiet=0;expected=[]
    for frame in frames:
        voiced=float(np.sqrt(np.mean(frame*frame)))>.008
        if voiced and not active:active,clip,quiet=True,list(before),0
        if active:
            clip.append(frame);quiet=0 if voiced else quiet+1
            if quiet>=8 or len(clip)>=160:
                if len(clip)>=14:expected.append(np.concatenate(clip))
                active,clip,quiet=False,[],0
        before.append(frame)
    cutter=PhraseCutter()
    actual=[clip for frame in frames if (clip:=cutter.push(frame)) is not None]
    assert len(actual)==len(expected)>1
    for a,b in zip(actual,expected):np.testing.assert_array_equal(a,b)


def test_short_greeting_passes_and_single_noise_frame_is_discarded():
    voice = np.full(1600, .05, dtype=np.float32)
    silence = np.zeros_like(voice)
    cutter = PhraseCutter()
    assert all(cutter.push(frame) is None for frame in [voice, *([silence] * 8)])
    cutter.reset()
    quiet_syllable = np.full(1600, .005, dtype=np.float32)
    results = [clip for frame in [quiet_syllable, voice, *([silence] * 8)]
               if (clip := cutter.push(frame)) is not None]
    assert len(results) == 1
    np.testing.assert_array_equal(results[0][:3200], np.concatenate([quiet_syllable, voice]))


def test_reset_discards_audio_and_silence_never_emits():
    cutter=PhraseCutter()
    for _ in range(10):cutter.push(np.ones(1600,dtype=np.float32)*.05)
    cutter.reset()
    for _ in range(200):assert cutter.push(np.zeros(1600,dtype=np.float32)) is None
