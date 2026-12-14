"""Low-latency, noise-resilient audio frontend with smart endpointing & two-stage barge-in.

Signal processing pipeline (16 kHz mono, 32 ms / 512-sample frames):
1. 80 Hz first-order high-pass filter: removes DC offset, power hum, HVAC & fan rumble.
2. Noise suppression:
   - Primary: GTCRN neural online speech denoiser (``gtcrn_simple.onnx`` via sherpa-onnx),
     fed continuously through an exact FIFO buffer with zero padding/gaps.
   - Fallback: mathematically proper 50% Overlap-Add (OLA) STFT Wiener spectral denoiser
     using sqrt-Hann analysis/synthesis windows (eliminating frame-boundary modulation).
3. Gentle speech-band automatic gain stabilization (soft AGC) so soft elderly voices at
   1–2 m distance remain clear without clipping loud transients.
4. Voice Activity Detection:
   - Primary: Silero VAD neural classifier (``silero_vad.onnx``) at 32 ms granularity.
   - Fallback: adaptive noise-floor SNR + zero-crossing rate gate.
5. Two-stage echo-aware BargeInDetector (Stage 1: 30 ms ducking -> Stage 2: 180 ms hard stop).
"""
from __future__ import annotations

import logging
import math
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .speech import GTCRN_DENOISER_MODEL, SILERO_VAD_MODEL

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000
FRAME_SAMPLES = 512  # 32 ms at 16 kHz (aligned with Silero VAD window)


class HighPassFilter:
    """First-order 80 Hz DC/rumble removal filter (zero-dependency, stateful)."""

    def __init__(self, cutoff_hz: float = 80.0, sample_rate: int = SAMPLE_RATE):
        rc = 1.0 / (2.0 * math.pi * cutoff_hz)
        dt = 1.0 / sample_rate
        self.alpha = rc / (rc + dt)
        self._prev_x = 0.0
        self._prev_y = 0.0

    def reset(self):
        self._prev_x = 0.0
        self._prev_y = 0.0

    def process(self, samples: np.ndarray) -> np.ndarray:
        if len(samples) == 0:
            return samples
        x = samples.astype(np.float32, copy=False)
        out = np.empty_like(x, dtype=np.float32)
        alpha = self.alpha
        px, py = self._prev_x, self._prev_y
        for i in range(len(x)):
            xi = float(x[i])
            py = alpha * (py + xi - px)
            out[i] = py
            px = xi
        self._prev_x, self._prev_y = px, py
        return out


class SpectralDenoiserFallback:
    """50% Overlap-Add (OLA) STFT Wiener spectral noise suppressor (pure NumPy).

    Uses sqrt-Hann analysis and synthesis windows with hop_size = fft_size // 2 so that
    overlapping windows sum to exact unity (COLA condition), avoiding frame-boundary
    choppiness while tracking stationary background noise in real time.
    """

    def __init__(self, fft_size: int = 512, floor_gain: float = 0.14):
        self.fft_size = fft_size
        self.hop = fft_size // 2
        self.floor_gain = floor_gain
        # sqrt-Hann satisfies COLA for 50% overlap (sin^2 + cos^2 == 1).
        hann = np.hanning(fft_size + 1)[:-1].astype(np.float32)
        self.window = np.sqrt(np.maximum(hann, 0.0)).astype(np.float32)
        self.noise_psd: np.ndarray | None = None
        self.prev_gain: np.ndarray | None = None
        self._in_tail = np.zeros(self.hop, dtype=np.float32)
        self._out_tail = np.zeros(self.hop, dtype=np.float32)

    def reset(self):
        self.noise_psd = None
        self.prev_gain = None
        self._in_tail.fill(0.0)
        self._out_tail.fill(0.0)

    def _process_block(self, block: np.ndarray, is_speech: bool) -> np.ndarray:
        spec = np.fft.rfft(block * self.window)
        mag2 = (spec.real ** 2 + spec.imag ** 2).astype(np.float32)
        if self.noise_psd is None:
            self.noise_psd = mag2.copy() + 1e-9
        elif not is_speech:
            alpha = np.where(mag2 < self.noise_psd, 0.22, 0.045).astype(np.float32)
            self.noise_psd = (1.0 - alpha) * self.noise_psd + alpha * mag2 + 1e-9
        else:
            # Allow slow downward noise-floor tracking even during speech.
            lower = mag2 < self.noise_psd
            self.noise_psd = np.where(lower, 0.92 * self.noise_psd + 0.08 * mag2, self.noise_psd)
        # Decision-directed Wiener gain with temporal smoothing to avoid musical noise.
        post_snr = mag2 / (self.noise_psd + 1e-9)
        inst_gain = np.maximum(post_snr - 1.5, 0.0) / (post_snr + 1e-9)
        inst_gain = np.clip(inst_gain, self.floor_gain, 1.0)
        if self.prev_gain is None:
            gain = inst_gain
        else:
            gain = 0.55 * self.prev_gain + 0.45 * inst_gain
        self.prev_gain = gain
        return np.fft.irfft(spec * gain, n=self.fft_size).astype(np.float32) * self.window

    def process(self, frame: np.ndarray, is_speech: bool) -> np.ndarray:
        if len(frame) != self.fft_size:
            return frame
        # Process two overlapping 512-sample blocks (hop=256) to emit an exact 512-sample frame.
        half1 = frame[:self.hop]
        half2 = frame[self.hop:]

        block1 = np.concatenate([self._in_tail, half1])
        synth1 = self._process_block(block1, is_speech)
        out1 = self._out_tail + synth1[:self.hop]
        mid_tail = synth1[self.hop:]

        block2 = np.concatenate([half1, half2])
        synth2 = self._process_block(block2, is_speech)
        out2 = mid_tail + synth2[:self.hop]

        self._in_tail = half2.copy()
        self._out_tail = synth2[self.hop:].copy()
        return np.clip(np.concatenate([out1, out2]), -1.0, 1.0)


@dataclass
class FrontendFrameResult:
    cleaned: np.ndarray
    rms: float
    noise_floor: float
    snr_db: float
    speech_detected: bool
    clip: np.ndarray | None = None
    denoised_by_neural: bool = False


class SmartAudioFrontend:
    """Noise-resilient 32 ms streaming frontend with neural GTCRN + Silero VAD (or OLA DSP fallback)."""

    def __init__(
        self,
        models_dir: str | Path | None = None,
        *,
        vad_threshold: float = 0.46,
        energy_threshold: float = 0.008,
        enable_denoiser: bool = True,
        short_pause_ms: int = 1050,
        normal_pause_ms: int = 480,
        max_clip_seconds: float = 15.0,
    ):
        self.models_dir = Path(models_dir) if models_dir else None
        self.vad_threshold = float(vad_threshold)
        self.base_energy_threshold = float(energy_threshold)
        self.enable_denoiser = bool(enable_denoiser)
        self.short_pause_frames = max(6, round(short_pause_ms / 32))
        self.normal_pause_frames = max(4, round(normal_pause_ms / 32))
        self.max_frames = max(50, round(max_clip_seconds * SAMPLE_RATE / FRAME_SAMPLES))

        self.hpf = HighPassFilter(80.0, SAMPLE_RATE)
        self.fallback_denoiser = SpectralDenoiserFallback(FRAME_SAMPLES)
        self.neural_denoiser = None
        self.neural_vad = None
        self._denoiser_in = np.zeros(0, dtype=np.float32)
        self._denoiser_out = np.zeros(0, dtype=np.float32)
        self._denoiser_shift = FRAME_SAMPLES

        self._init_neural_models()

        # Adaptive noise floor & utterance buffering state.
        self.noise_floor = max(0.002, self.base_energy_threshold * 0.45)
        self.pre_roll: deque[np.ndarray] = deque(maxlen=11)  # ~352 ms pre-speech buffer
        self.reset_utterance()

    def _init_neural_models(self):
        if not self.models_dir:
            return
        try:
            import sherpa_onnx as s
        except ImportError:
            return

        if self.enable_denoiser:
            gtcrn_path = self.models_dir / GTCRN_DENOISER_MODEL
            if gtcrn_path.is_file() and hasattr(s, "OnlineSpeechDenoiser"):
                try:
                    cfg = s.OnlineSpeechDenoiserConfig()
                    cfg.model.gtcrn.model = str(gtcrn_path)
                    cfg.model.num_threads = 2
                    self.neural_denoiser = s.OnlineSpeechDenoiser(cfg)
                    self._denoiser_shift = getattr(self.neural_denoiser, "frame_shift_in_samples", FRAME_SAMPLES)
                    log.info("Loaded local GTCRN real-time speech denoiser (%s, shift=%d)",
                             gtcrn_path, self._denoiser_shift)
                except Exception:
                    log.warning("Failed to load GTCRN denoiser; using OLA DSP fallback", exc_info=True)
                    self.neural_denoiser = None

        vad_path = self.models_dir / SILERO_VAD_MODEL
        if vad_path.is_file() and hasattr(s, "VoiceActivityDetector"):
            try:
                vcfg = s.VadModelConfig()
                vcfg.silero_vad.model = str(vad_path)
                vcfg.silero_vad.threshold = self.vad_threshold
                vcfg.silero_vad.min_silence_duration = 0.25
                vcfg.silero_vad.min_speech_duration = 0.16
                vcfg.silero_vad.window_size = FRAME_SAMPLES
                vcfg.sample_rate = SAMPLE_RATE
                self.neural_vad = s.VoiceActivityDetector(vcfg, buffer_size_in_seconds=30)
                log.info("Loaded local Silero VAD (%s)", vad_path)
            except Exception:
                log.warning("Failed to load Silero VAD; using adaptive SNR VAD", exc_info=True)
                self.neural_vad = None

    @property
    def mode_summary(self) -> str:
        parts = []
        parts.append("GTCRN 神经降噪" if self.neural_denoiser else "OLA 维纳谱降噪")
        parts.append("Silero 神经检测" if self.neural_vad else "自适应人声检测")
        return " · ".join(parts)

    def reset_utterance(self):
        self.active = False
        self.clip_frames: list[np.ndarray] = []
        self.quiet_frames = 0
        self.speech_frames = 0
        self.pre_roll.clear()
        if self.neural_vad is not None:
            try:
                self.neural_vad.reset()
            except Exception:
                pass

    def reset_all(self):
        self.hpf.reset()
        self.fallback_denoiser.reset()
        self._denoiser_in = np.zeros(0, dtype=np.float32)
        self._denoiser_out = np.zeros(0, dtype=np.float32)
        self.reset_utterance()

    def seed_preroll(self, frames: list[np.ndarray]):
        """Inject captured barge-in frames so interrupted speech isn't clipped."""
        self.reset_utterance()
        if not frames:
            return
        self.active = True
        self.clip_frames = [f.astype(np.float32, copy=True) for f in frames]
        self.speech_frames = len(self.clip_frames)
        self.quiet_frames = 0

    def _denoise_frame(self, hp_frame: np.ndarray, rough_speech: bool) -> tuple[np.ndarray, bool]:
        if not self.enable_denoiser:
            return hp_frame, False
        if self.neural_denoiser is not None:
            try:
                self._denoiser_in = np.concatenate([self._denoiser_in, hp_frame])
                while len(self._denoiser_in) >= self._denoiser_shift:
                    chunk = self._denoiser_in[:self._denoiser_shift]
                    self._denoiser_in = self._denoiser_in[self._denoiser_shift:]
                    res = self.neural_denoiser.run(chunk, SAMPLE_RATE)
                    if len(res.samples):
                        self._denoiser_out = np.concatenate([
                            self._denoiser_out,
                            np.asarray(res.samples, dtype=np.float32),
                        ])
                if len(self._denoiser_out) >= len(hp_frame):
                    out = self._denoiser_out[:len(hp_frame)]
                    self._denoiser_out = self._denoiser_out[len(hp_frame):]
                    return out, True
                # Startup latency of first 1-2 GTCRN frames (~16 ms): return soft silence, never pad mid-stream.
                return np.zeros_like(hp_frame), True
            except Exception:
                log.warning("GTCRN frame failed; falling back to OLA DSP denoiser", exc_info=True)
                self.neural_denoiser = None
        return self.fallback_denoiser.process(hp_frame, rough_speech), False

    @staticmethod
    def _normalize_clip(clip: np.ndarray) -> np.ndarray:
        """Gently boost quiet elderly speech for ASR & voiceprint without amplifying silence."""
        if len(clip) == 0:
            return clip
        peak = float(np.max(np.abs(clip)))
        rms = float(np.sqrt(np.mean(clip * clip)))
        if rms < 0.004 or peak < 1e-5:
            return clip
        # Target comfortable speech RMS (~0.085), capped at 3.5x gain and 0.92 peak ceiling.
        gain = min(3.5, 0.085 / max(rms, 1e-4), 0.92 / peak)
        if gain > 1.08:
            return np.clip(clip * gain, -1.0, 1.0).astype(np.float32)
        return clip

    def _detect_speech(self, cleaned: np.ndarray, rms: float) -> bool:
        adaptive_gate = max(self.base_energy_threshold, self.noise_floor * 2.35)
        if self.neural_vad is not None and len(cleaned) == FRAME_SAMPLES:
            try:
                self.neural_vad.accept_waveform(cleaned)
                neural_hit = bool(self.neural_vad.is_speech_detected())
                while not self.neural_vad.empty():
                    self.neural_vad.pop()
                return neural_hit and rms > max(0.0022, self.noise_floor * 1.30)
            except Exception:
                log.warning("Silero VAD frame error; reverting to adaptive VAD", exc_info=True)
                self.neural_vad = None
        if rms <= adaptive_gate:
            return False
        zcr = float(np.mean(np.abs(np.diff(np.signbit(cleaned)))))
        return 0.008 <= zcr <= 0.42

    def push(self, raw_frame: np.ndarray, *, capture_utterance: bool = True) -> FrontendFrameResult:
        """Process one 32 ms (512-sample) 16 kHz float32 mono frame."""
        hp = self.hpf.process(raw_frame)
        raw_rms = float(np.sqrt(np.mean(hp * hp))) if len(hp) else 0.0
        rough_speech = raw_rms > max(self.base_energy_threshold, self.noise_floor * 2.3)
        cleaned, used_neural = self._denoise_frame(hp, rough_speech)
        rms = float(np.sqrt(np.mean(cleaned * cleaned))) if len(cleaned) else 0.0

        speech = self._detect_speech(cleaned, rms)

        if not speech:
            rate = 0.14 if rms < self.noise_floor else 0.025
            self.noise_floor = max(0.0012, min(0.08, (1.0 - rate) * self.noise_floor + rate * rms))

        snr_db = 20.0 * math.log10(max(rms, 1e-6) / max(self.noise_floor, 1e-6))

        emitted: np.ndarray | None = None
        if capture_utterance:
            if speech and not self.active:
                self.active = True
                self.clip_frames = list(self.pre_roll)
                self.quiet_frames = 0
                self.speech_frames = 0
            if self.active:
                self.clip_frames.append(cleaned)
                if speech:
                    self.speech_frames += 1
                    self.quiet_frames = 0
                else:
                    self.quiet_frames += 1
                target_quiet = self.short_pause_frames if self.speech_frames < 26 else self.normal_pause_frames
                if self.quiet_frames >= target_quiet or len(self.clip_frames) >= self.max_frames:
                    if self.speech_frames >= 5:
                        emitted = self._normalize_clip(np.concatenate(self.clip_frames))
                    self.active = False
                    self.clip_frames = []
                    self.quiet_frames = 0
                    self.speech_frames = 0
            self.pre_roll.append(cleaned)

        return FrontendFrameResult(
            cleaned=cleaned,
            rms=rms,
            noise_floor=self.noise_floor,
            snr_db=snr_db,
            speech_detected=speech,
            clip=emitted,
            denoised_by_neural=used_neural,
        )


class BargeInDetector:
    """Anti-noise, echo-envelope-aware two-stage barge-in controller.

    Designed for real desktop speakers + ambient household noise:
    - Ignores the first ``grace_ms`` of playback while room echo stabilizes.
    - Compares mic energy against a trailing peak-hold speaker ``echo_envelope``
      (not instantaneous RMS, which dips between words and lets echo tails leak).
    - Checks speech-band (300–3000 Hz) spectral concentration so clicks, bumps,
      chair scrapes, dishes, and fan hiss cannot false-trigger interruption.
    - Stage 1 ("duck"):   ~160 ms (5 frames) of confirmed strong voice.
    - Stage 2 ("interrupt"): ~384 ms (12 of 15 frames) of sustained clear voice.
    """

    def __init__(
        self,
        confirm_frames: int = 12,
        window_frames: int = 15,
        duck_frames: int = 5,
        echo_ratio: float = 2.6,
        min_rms: float = 0.045,
        min_speech_band_ratio: float = 0.50,
        grace_ms: float = 350.0,
    ):
        self.confirm_frames = confirm_frames
        self.window_frames = window_frames
        self.duck_frames = duck_frames
        self.echo_ratio = echo_ratio
        self.min_rms = min_rms
        self.min_speech_band_ratio = min_speech_band_ratio
        self.grace_ms = grace_ms
        self._freqs = np.fft.rfftfreq(FRAME_SAMPLES, 1.0 / SAMPLE_RATE)
        self._speech_mask = (self._freqs >= 300.0) & (self._freqs <= 3000.0)
        self.reset()

    def reset(self):
        self.history: deque[bool] = deque(maxlen=self.window_frames)
        self.captured: deque[np.ndarray] = deque(maxlen=18)
        self.ducked = False
        self.calm_frames = 0
        self.last_debug: dict = {}

    def _speech_band_ratio(self, samples: np.ndarray) -> float:
        if len(samples) != FRAME_SAMPLES:
            return 1.0
        spec = np.fft.rfft(samples)
        power = spec.real ** 2 + spec.imag ** 2
        total = float(np.sum(power)) + 1e-10
        in_band = float(np.sum(power[self._speech_mask]))
        return in_band / total

    def update(
        self,
        frame_result: FrontendFrameResult,
        playback_envelope: float,
        *,
        playback_elapsed_ms: float = 1000.0,
    ) -> tuple[str, list[np.ndarray]]:
        if playback_elapsed_ms < self.grace_ms:
            return "none", []

        echo_threshold = max(
            self.min_rms,
            frame_result.noise_floor * 5.0,
            playback_envelope * self.echo_ratio + 0.024,
        )
        band_ratio = self._speech_band_ratio(frame_result.cleaned) if frame_result.rms > echo_threshold else 0.0
        strong_user_voice = (
            frame_result.speech_detected
            and frame_result.rms > echo_threshold
            and band_ratio >= self.min_speech_band_ratio
        )
        self.last_debug = {
            "rms": round(frame_result.rms, 4),
            "threshold": round(echo_threshold, 4),
            "playback_env": round(playback_envelope, 4),
            "noise_floor": round(frame_result.noise_floor, 4),
            "band_ratio": round(band_ratio, 3),
            "hit": strong_user_voice,
        }
        self.history.append(strong_user_voice)
        if strong_user_voice or self.ducked:
            self.captured.append(frame_result.cleaned)

        hits = sum(self.history)
        if hits >= self.confirm_frames:
            frames = list(self.captured)
            self.reset()
            return "interrupt", frames

        if strong_user_voice and not self.ducked and hits >= self.duck_frames:
            self.ducked = True
            self.calm_frames = 0
            return "duck", []

        if self.ducked:
            if not strong_user_voice:
                self.calm_frames += 1
                if self.calm_frames >= 7:
                    self.reset()
                    return "restore", []
            else:
                self.calm_frames = 0
        return "none", []
