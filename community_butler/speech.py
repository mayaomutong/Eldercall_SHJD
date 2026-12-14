from __future__ import annotations

import io
import json
import logging
import re
import threading
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

ASR_DIR = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
SHANGHAI_ASR_DIR = "sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25"
SHANGHAI_ASR_FILES = (
    "conv_frontend.onnx", "encoder.int8.onnx", "decoder.int8.onnx",
    "tokenizer/merges.txt", "tokenizer/vocab.json", "tokenizer/tokenizer_config.json",
)
VOICE_MODEL = "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx"
CAMPPLUS_VOICE_MODEL = "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
SEG_DIR = "sherpa-onnx-pyannote-segmentation-3-0"
TTS_DIR = "vits-melo-tts-zh_en"
SILERO_VAD_MODEL = "silero_vad.onnx"
GTCRN_DENOISER_MODEL = "gtcrn_simple.onnx"


def wav_bytes(samples, rate=16000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def read_wav(raw: bytes, max_seconds=20):
    if len(raw) > 16000 * 2 * max_seconds + 4096:
        raise ValueError("音频片段过大")
    try:
        with wave.open(io.BytesIO(raw), "rb") as source:
            if source.getnchannels() != 1 or source.getsampwidth() != 2 or source.getframerate() != 16000 or source.getcomptype() != "NONE":
                raise ValueError("需要 16kHz、单声道、16 位 PCM WAV")
            count = source.getnframes()
            if not 1600 <= count <= 16000 * max_seconds:
                raise ValueError("音频长度应为 0.1–20 秒")
            data = source.readframes(count)
            if len(data) != count * 2:
                raise ValueError("音频不完整")
            return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768
    except (wave.Error, EOFError) as error:
        raise ValueError("无效的 WAV 文件") from error


def match_voice(vector, voices, threshold=0.62, margin=0.12, preferred_members=None, model=VOICE_MODEL):
    """Match a speaker embedding against enrolled voices with optional household prior.

    Safety invariants:
    - Always enforces the absolute ``threshold`` (never accepts weak matches).
    - Keeps the full ``margin`` between two residents of the same household.
    - When ``preferred_members`` is provided and the top match belongs to this
      household while the runner-up is from another household, uses a slightly
      relaxed cross-household margin (0.65 * margin) to reduce false rejections
      in large communities.
    """
    if vector is None:
        return None, 0.0
    candidate = np.asarray(vector, dtype=np.float32)
    norm = np.linalg.norm(candidate)
    if norm < 1e-8 or not np.isfinite(candidate).all():
        return None, 0.0
    candidate = candidate / norm
    groups = {}
    for row in voices:
        if row["model"] != model:
            continue
        value = np.asarray(json.loads(row["vector"]), dtype=np.float32)
        if value.shape == candidate.shape:
            vnorm = np.linalg.norm(value)
            if vnorm > 1e-8:
                groups.setdefault(row["member_id"], []).append(value / vnorm)
    scores = []
    for member, values in groups.items():
        mean = np.mean(values, axis=0)
        mean /= max(np.linalg.norm(mean), 1e-8)
        centroid_score = float(np.dot(candidate, mean))
        if len(values) > 1:
            best_sample = max(float(np.dot(candidate, v)) for v in values)
            score = 0.7 * centroid_score + 0.3 * best_sample
        else:
            score = centroid_score
        scores.append((score, member))
    scores.sort(reverse=True)
    if not scores:
        return None, 0.0
    best, member = scores[0]
    second, second_member = scores[1] if len(scores) > 1 else (-1.0, None)
    effective_margin = margin
    if preferred_members and member in preferred_members and second_member not in preferred_members:
        effective_margin = margin * 0.65
    if best < threshold or best - second < effective_margin:
        return None, best
    return member, best


class SessionSpeakerClusterer:
    """Lightweight online speaker clustering for un-enrolled voices within one session.

    Allows the household terminal to automatically distinguish different people
    ("说话人 1", "说话人 2", ...) even when nobody has pre-enrolled a voiceprint,
    while keeping real-name profiles and long-term memories strictly separate.
    """

    def __init__(self, threshold: float = 0.56, max_speakers: int = 8):
        self.threshold = threshold
        self.max_speakers = max_speakers
        self._clusters: list[tuple[int, np.ndarray, int]] = []  # (index, unit_centroid, count)

    def assign(self, vector) -> tuple[str, str, float] | None:
        if vector is None:
            return None
        cand = np.asarray(vector, dtype=np.float32)
        norm = float(np.linalg.norm(cand))
        if norm < 1e-8 or not np.isfinite(cand).all():
            return None
        cand = cand / norm

        best_idx = -1
        best_sim = -1.0
        for pos, (spk_num, centroid, _count) in enumerate(self._clusters):
            if centroid.shape != cand.shape:
                continue
            sim = float(np.dot(cand, centroid))
            if sim > best_sim:
                best_sim = sim
                best_idx = pos

        if best_idx >= 0 and best_sim >= self.threshold:
            spk_num, centroid, count = self._clusters[best_idx]
            # Exponential moving average keeps centroid stable while adapting slightly.
            weight = 0.25 if count >= 3 else 1.0 / (count + 1)
            updated = (1.0 - weight) * centroid + weight * cand
            updated /= max(float(np.linalg.norm(updated)), 1e-8)
            self._clusters[best_idx] = (spk_num, updated, count + 1)
            return f"guest-{spk_num}", f"说话人 {spk_num}", best_sim

        if len(self._clusters) < self.max_speakers:
            spk_num = len(self._clusters) + 1
            self._clusters.append((spk_num, cand.copy(), 1))
            return f"guest-{spk_num}", f"说话人 {spk_num}", 1.0

        # If cluster cap reached, map to closest existing cluster.
        spk_num, _, _ = self._clusters[max(0, best_idx)]
        return f"guest-{spk_num}", f"说话人 {spk_num}", max(0.0, best_sim)


@dataclass
class Utterance:
    text: str
    vector: list[float] | None
    start: float
    end: float
    overlap: bool = False
    multiple_speakers: bool = False


class SpeechEngine:
    def __init__(self, config):
        self.config = config
        self.root = Path(config["models_dir"])
        self.lock = threading.RLock()  # Kept for load serialization & compatibility.
        self._diar_lock = threading.Lock()
        self._asr_lock = threading.Lock()
        self._speaker_lock = threading.Lock()
        self._tts_lock = threading.Lock()
        self._denoiser_lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="speech")
        self.asr = self.extractor = self.diarizer = self.tts = self.denoiser = None
        self.loaded_asr_profile = None
        self.voice_model_name = VOICE_MODEL

    def readiness(self):
        files = {
            "asr": [self.root / ASR_DIR / "model.int8.onnx", self.root / ASR_DIR / "tokens.txt"],
            "speaker": [self.root / VOICE_MODEL],
            "diarization": [self.root / SEG_DIR / "model.onnx"],
            "tts": [self.root / TTS_DIR / x for x in ("model.onnx", "lexicon.txt", "tokens.txt")],
        }
        ready = {key: all(p.is_file() for p in paths) for key, paths in files.items()}
        ready["asr"] = ready["asr"] or self.asr_profile() == "wu"
        return ready

    def frontend_readiness(self):
        return {
            "vad": (self.root / SILERO_VAD_MODEL).is_file(),
            "denoiser": (self.root / GTCRN_DENOISER_MODEL).is_file(),
            "campplus": (self.root / CAMPPLUS_VOICE_MODEL).is_file(),
        }

    def asr_profile(self):
        if self.loaded_asr_profile:
            return self.loaded_asr_profile
        root = self.root / SHANGHAI_ASR_DIR
        return "wu" if all((root / name).is_file() for name in SHANGHAI_ASR_FILES) else "mandarin"

    def load(self):
        if self.asr is not None:
            return
        with self.lock:
            if self.asr is not None:
                return
            if not all(self.readiness().values()):
                raise RuntimeError("语音模型不完整，请先运行模型安装脚本并检查服务器模型目录")
            import sherpa_onnx as s
            threads = int(self.config.get("threads", 4))
            profile = self.asr_profile()
            if profile == "wu":
                wu = self.root / SHANGHAI_ASR_DIR
                asr = s.OfflineRecognizer.from_qwen3_asr(
                    conv_frontend=str(wu / "conv_frontend.onnx"),
                    encoder=str(wu / "encoder.int8.onnx"),
                    decoder=str(wu / "decoder.int8.onnx"),
                    tokenizer=str(wu / "tokenizer"), num_threads=threads,
                )
            else:
                asr = s.OfflineRecognizer.from_sense_voice(
                    model=str(self.root / ASR_DIR / "model.int8.onnx"),
                    tokens=str(self.root / ASR_DIR / "tokens.txt"),
                    num_threads=threads, language="zh", use_itn=True)
            voice_file = self.root / VOICE_MODEL
            embedding = s.SpeakerEmbeddingExtractorConfig(model=str(voice_file), num_threads=max(1, threads // 2))
            extractor = s.SpeakerEmbeddingExtractor(embedding)
            segmentation = s.OfflineSpeakerSegmentationModelConfig(
                pyannote=s.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(self.root / SEG_DIR / "model.onnx")),
                num_threads=max(1, threads // 2))
            diarizer = s.OfflineSpeakerDiarization(s.OfflineSpeakerDiarizationConfig(
                segmentation=segmentation, embedding=embedding,
                clustering=s.FastClusteringConfig(num_clusters=-1, threshold=0.5),
                min_duration_on=0.25, min_duration_off=0.4))
            tts_root = self.root / TTS_DIR
            tts = s.OfflineTts(s.OfflineTtsConfig(
                model=s.OfflineTtsModelConfig(
                    vits=s.OfflineTtsVitsModelConfig(
                        model=str(tts_root / "model.onnx"),
                        lexicon=str(tts_root / "lexicon.txt"),
                        tokens=str(tts_root / "tokens.txt"),
                        dict_dir=str(tts_root / "dict") if (tts_root / "dict").is_dir() else "",
                    ),
                    num_threads=threads),
                rule_fsts=",".join(str(tts_root / f) for f in ("phone.fst", "date.fst", "number.fst") if (tts_root / f).exists()),
                max_num_sentences=1))
            denoiser = None
            gtcrn_path = self.root / GTCRN_DENOISER_MODEL
            if gtcrn_path.is_file() and hasattr(s, "OfflineSpeechDenoiser"):
                try:
                    denoiser = s.OfflineSpeechDenoiser(s.OfflineSpeechDenoiserConfig(
                        model=s.OfflineSpeechDenoiserModelConfig(
                            gtcrn=s.OfflineSpeechDenoiserGtcrnModelConfig(model=str(gtcrn_path)),
                            num_threads=2,
                        )
                    ))
                except Exception:
                    log.warning("Optional GTCRN denoiser failed to initialize", exc_info=True)
            self.asr, self.extractor, self.diarizer, self.tts, self.denoiser = asr, extractor, diarizer, tts, denoiser
            self.loaded_asr_profile = profile

    def warmup(self):
        """Asynchronously load ONNX models on server start to avoid cold-start stalls."""
        def _run():
            try:
                if all(self.readiness().values()):
                    self.load()
                    log.info("Speech models warmed up (asr=%s, denoiser=%s)",
                             self.loaded_asr_profile, self.denoiser is not None)
            except Exception:
                log.warning("Speech model warmup skipped", exc_info=True)
        threading.Thread(target=_run, daemon=True, name="speech-warmup").start()

    def denoise(self, samples):
        """Apply optional server-side GTCRN speech enhancement for noisy legacy clips."""
        if self.denoiser is None or len(samples) < 1600:
            return samples
        with self._denoiser_lock:
            enhanced = self.denoiser(samples, 16000)
            cleaned = np.asarray(enhanced.samples, dtype=np.float32)
            return cleaned if len(cleaned) >= 1600 else samples

    def embedding(self, samples):
        self.load()
        # Allow shorter commands (down to 0.6s) to still produce a speaker vector.
        if len(samples) < 9600:
            return None
        with self._speaker_lock:
            stream = self.extractor.create_stream()
            stream.accept_waveform(16000, samples)
            stream.input_finished()
            if not self.extractor.is_ready(stream):
                return None
            vector = np.asarray(self.extractor.compute(stream), dtype=np.float32)
        vector /= max(np.linalg.norm(vector), 1e-8)
        return vector.tolist()

    def enroll(self, samples):
        self.load()
        if len(samples) < 16000 * 5:
            raise ValueError("请录制至少 5 秒清晰的单人讲话")
        with self._diar_lock:
            segments = self.diarizer.process(samples).sort_by_start_time()
        if not segments or len({s.speaker for s in segments}) != 1:
            raise ValueError("录音中没有清晰的单一讲话者，请在安静环境重录")
        voiced = np.concatenate([samples[int(s.start * 16000):int(s.end * 16000)] for s in segments])
        if len(voiced) < 16000 * 4:
            raise ValueError("有效讲话过短，请连续说几句完整的话")
        return self.embedding(voiced)

    def analyze(self, samples, *, already_denoised=False):
        self.load()
        audio = samples if already_denoised else self.denoise(samples)
        with self._diar_lock:
            segments = self.diarizer.process(audio).sort_by_start_time()
        if not segments and len(audio) >= 6400 and float(np.sqrt(np.mean(audio * audio))) > 0.004:
            # Fallback when pyannote misses a short or quiet denoised clip.
            asr_future = self._pool.submit(self.transcribe, audio)
            spk_future = self._pool.submit(self.embedding, audio)
            text = asr_future.result()
            vector = spk_future.result() if text else None
            return [Utterance(text, vector, 0.0, len(audio) / 16000.0)] if text else []
        multiple = len({s.speaker for s in segments}) > 1
        if segments and not multiple:
            # A terminal clip can contain a pause between the address and question.
            # Decode the phrase and extract voiceprint concurrently to cut latency.
            start, end = segments[0].start, segments[-1].end
            voiced = np.concatenate([audio[int(s.start * 16000):int(s.end * 16000)] for s in segments])
            clip = audio[int(start * 16000):int(end * 16000)]
            if len(voiced) < 4800:
                return []
            asr_future = self._pool.submit(self.transcribe, clip)
            spk_future = self._pool.submit(self.embedding, voiced)
            text = asr_future.result()
            vector = spk_future.result() if text else None
            return [Utterance(text, vector, start, end)] if text else []
        output = []
        for index, segment in enumerate(segments):
            overlap = any(
                other.speaker != segment.speaker and min(other.end, segment.end) - max(other.start, segment.start) > 0.05
                for i, other in enumerate(segments) if i != index
            )
            start, end = int(segment.start * 16000), int(segment.end * 16000)
            clip = np.ascontiguousarray(audio[max(0, start):min(len(audio), end)])
            if len(clip) < 4800:
                continue
            if overlap:
                text = self.transcribe(clip)
                vector = None
            else:
                asr_future = self._pool.submit(self.transcribe, clip)
                spk_future = self._pool.submit(self.embedding, clip)
                text = asr_future.result()
                vector = spk_future.result() if text else None
            if text:
                output.append(Utterance(text, vector, segment.start, segment.end, overlap, multiple))
        return output

    def transcribe(self, clip):
        with self._asr_lock:
            stream = self.asr.create_stream()
            stream.accept_waveform(16000, clip)
            self.asr.decode_stream(stream)
            return re.sub(r"<\|.*?\|>", "", stream.result.text).strip()

    def synthesize(self, text, speed=None):
        self.load()
        rate = float(speed if speed is not None else self.config.get("tts_speed", 0.92))
        rate = max(0.72, min(1.25, rate))
        with self._tts_lock:
            audio = self.tts.generate(text, sid=int(self.config.get("tts_speaker", 0)), speed=rate)
        return wav_bytes(np.asarray(audio.samples), audio.sample_rate)
