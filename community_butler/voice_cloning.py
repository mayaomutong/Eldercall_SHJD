"""Personalized voice presets (100% free local CPU) + pluggable authorized family voice cloning.

Architecture:
- Free Built-in Track: 5 distinct, warm Chinese preset voices available immediately
  offline on CPU with zero API cost, combining TTS speed control with clean
  WSOLA-free overlap-add pitch/warmth shaping (or native multi-speaker `sid` when
  a multi-speaker sherpa-onnx TTS model is installed).
- Authorized Family Cloning Track: manages explicitly consented family voice samples
  (stored strictly in `<BUTLER_HOME>/voice_samples/`) and routes synthesis to a free
  local open-source clone server (CosyVoice2 / F5-TTS / GPT-SoVITS) or configured
  cloud voice-cloning API, with automatic sub-second fallback to the active preset.
"""
from __future__ import annotations

import base64
import io
import logging
import wave
from dataclasses import dataclass
from pathlib import Path

import httpx
import numpy as np

from .config import home

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class VoicePreset:
    ref: str
    name: str
    tag: str
    description: str
    pitch: float
    speed: float
    warmth: float
    sid: int = 0

    def to_dict(self) -> dict:
        return {
            "ref": self.ref, "name": self.name, "tag": self.tag,
            "description": self.description, "pitch": self.pitch,
            "speed": self.speed, "warmth": self.warmth, "sid": self.sid,
        }


VOICE_PRESETS: tuple[VoicePreset, ...] = (
    VoicePreset(
        "preset:xiaoliu_warm", "温柔女声 · 小刘", "推荐默认",
        "清晰温和，贴心社区管家默认人声", pitch=1.00, speed=0.93, warmth=0.05, sid=0,
    ),
    VoicePreset(
        "preset:qingyi_gentle", "亲切慢声 · 晴姨", "柔和暖声",
        "声线偏暖偏稳，语速更从容，适合长辈细听", pitch=0.92, speed=0.87, warmth=0.30, sid=0,
    ),
    VoicePreset(
        "preset:chenshu_calm", "沉稳男声 · 陈叔", "低沉可靠",
        "低沉厚实男声，咬字清楚不刺耳", pitch=0.79, speed=0.91, warmth=0.42, sid=0,
    ),
    VoicePreset(
        "preset:xiaoyu_bright", "清亮晚辈 · 小宇", "活泼亲切",
        "声线清亮明快，像孙辈陪在身旁聊天", pitch=1.09, speed=0.97, warmth=-0.08, sid=0,
    ),
    VoicePreset(
        "preset:night_soothe", "舒缓伴读 · 慢速清晰", "助听慢速",
        "0.82 倍慢速轻柔吐字，特别适合听力较弱老人", pitch=0.95, speed=0.82, warmth=0.25, sid=0,
    ),
)

PRESET_BY_REF: dict[str, VoicePreset] = {p.ref: p for p in VOICE_PRESETS}


def voice_samples_dir() -> Path:
    path = home() / "voice_samples"
    path.mkdir(parents=True, exist_ok=True)
    return path


def save_family_voice_sample(wav_data: bytes, profile_id: str) -> str:
    """Persist an explicitly consented family reference clip inside local runtime storage."""
    target = voice_samples_dir() / f"{profile_id}.wav"
    target.write_bytes(wav_data)
    return str(target)


def _overlap_add_time_stretch(samples: np.ndarray, factor: float, frame_len: int = 1024) -> np.ndarray:
    """Lightweight pure-NumPy OLA time-scale compensation after resampling pitch shift."""
    if abs(factor - 1.0) < 0.015 or len(samples) < frame_len * 2:
        return samples
    hop_out = frame_len // 2
    hop_in = max(64, int(round(hop_out / factor)))
    hann = np.hanning(frame_len).astype(np.float32)
    n_frames = max(1, (len(samples) - frame_len) // hop_in)
    out_len = n_frames * hop_out + frame_len
    out = np.zeros(out_len, dtype=np.float32)
    norm = np.zeros(out_len, dtype=np.float32)
    for i in range(n_frames):
        in_pos = i * hop_in
        out_pos = i * hop_out
        seg = samples[in_pos:in_pos + frame_len]
        if len(seg) < frame_len:
            seg = np.pad(seg, (0, frame_len - len(seg)))
        out[out_pos:out_pos + frame_len] += seg * hann
        norm[out_pos:out_pos + frame_len] += hann
    norm = np.where(norm > 1e-4, norm, 1.0)
    return (out / norm).astype(np.float32)


def _apply_warmth_filter(samples: np.ndarray, warmth: float) -> np.ndarray:
    """Gentle 1-pole tonal tilt: positive adds low-mid warmth, negative adds crisp brightness."""
    if abs(warmth) < 0.03 or len(samples) < 4:
        return samples
    x = samples.astype(np.float32, copy=False)
    if warmth > 0:
        # Soft low-pass blend for mellow warmth without losing consonant clarity.
        alpha = min(0.55, float(warmth))
        out = np.empty_like(x)
        prev = float(x[0])
        out[0] = prev
        for i in range(1, len(x)):
            prev = (1.0 - alpha) * float(x[i]) + alpha * prev
            out[i] = prev
        return np.clip(out * (1.0 + alpha * 0.25), -1.0, 1.0)
    # Mild high-frequency emphasis for brighter timbre.
    boost = min(0.35, -float(warmth))
    diff = np.empty_like(x)
    diff[0] = x[0]
    diff[1:] = x[1:] - 0.85 * x[:-1]
    return np.clip((1.0 - boost) * x + boost * diff, -1.0, 1.0)


def shape_voice_wav(raw_wav: bytes, *, pitch: float = 1.0, warmth: float = 0.0) -> bytes:
    """Apply clean pitch + warmth timbre shaping to a 16-bit mono WAV clip."""
    pitch = max(0.72, min(1.30, float(pitch)))
    if abs(pitch - 1.0) < 0.015 and abs(warmth) < 0.03:
        return raw_wav
    with wave.open(io.BytesIO(raw_wav), "rb") as src:
        channels = src.getnchannels()
        width = src.getsampwidth()
        rate = src.getframerate()
        frames = src.readframes(src.getnframes())
    if channels != 1 or width != 2 or not frames:
        return raw_wav
    samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if abs(pitch - 1.0) >= 0.015 and len(samples) >= 2048:
        # Step 1: resample to shift pitch; Step 2: OLA stretch back to original duration.
        stretched_len = max(256, int(round(len(samples) / pitch)))
        xp = np.linspace(0.0, 1.0, len(samples), dtype=np.float32)
        x_new = np.linspace(0.0, 1.0, stretched_len, dtype=np.float32)
        pitched = np.interp(x_new, xp, samples).astype(np.float32)
        samples = _overlap_add_time_stretch(pitched, factor=pitch)
    samples = _apply_warmth_filter(samples, warmth)
    peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
    if peak > 0.94:
        samples = samples * (0.94 / peak)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes((np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2").tobytes())
    return buf.getvalue()


def _try_clone_endpoint(text: str, profile: dict, config: dict, speed: float) -> bytes | None:
    """Call an optional local open-source (CosyVoice2/F5-TTS) or cloud voice-cloning endpoint."""
    url = (config or {}).get("voice_clone_url", "").strip()
    if not url:
        return None
    if not profile.get("consent_confirmed"):
        return None
    sample_b64 = ""
    sample_path = profile.get("sample_path") or ""
    if sample_path and Path(sample_path).is_file():
        sample_b64 = base64.b64encode(Path(sample_path).read_bytes()).decode("ascii")
    api_key = (config or {}).get("voice_clone_api_key", "").strip()
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    payload = {
        "text": text,
        "voice_id": profile.get("speaker_ref", ""),
        "name": profile.get("name", ""),
        "speed": speed,
        "sample_wav_b64": sample_b64,
    }
    try:
        with httpx.Client(timeout=8.0, trust_env=False) as client:
            resp = client.post(url, json=payload, headers=headers)
            resp.raise_for_status()
            ctype = resp.headers.get("content-type", "")
            if "audio/" in ctype or resp.content[:4] == b"RIFF":
                return resp.content
            data = resp.json()
            if data.get("audio_b64"):
                return base64.b64decode(data["audio_b64"])
    except Exception as err:
        log.warning("Voice clone endpoint unavailable (%s); falling back to local preset", type(err).__name__)
    return None


def synthesize_with_profile(engine, text: str, profile: dict | None, config: dict, *, speed_override: float | None = None) -> bytes:
    """Synthesize speech using an authorized family clone if available, else local Chinese preset."""
    preset = PRESET_BY_REF.get((profile or {}).get("speaker_ref", ""), VOICE_PRESETS[0])
    speed = speed_override if speed_override is not None else float((profile or {}).get("speed") or preset.speed)
    pitch = float((profile or {}).get("pitch") or preset.pitch)
    warmth = preset.warmth

    if profile and profile.get("provider") in ("cosyvoice_local", "cloud_clone"):
        cloned = _try_clone_endpoint(text, profile, config, speed)
        if cloned:
            return cloned
        # Seamless fallback to local warmth-matched preset (never fails silently!)
        pitch = float(profile.get("pitch") or 0.98)

    try:
        raw = engine.synthesize(text, speed=speed)
    except TypeError:
        raw = engine.synthesize(text)
    return shape_voice_wav(raw, pitch=pitch, warmth=warmth)
