from __future__ import annotations

import base64
import io
import logging
import math
import queue
import sys
import threading
import time
import wave
from collections import deque
from datetime import datetime
from pathlib import Path

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QProcess, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QKeySequence, QPainter, QPainterPath, QPen, QRadialGradient, QShortcut
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QMenu, QMessageBox, QPushButton, QToolButton, QVBoxLayout, QWidget,
)

from .audio_frontend import BargeInDetector, FRAME_SAMPLES, SAMPLE_RATE, SmartAudioFrontend
from .calendar_ui import GuardianHealthDialog, HouseholdScheduleDialog, SCHEDULE_KINDS, prompt_guardian_pin
from .chat_log import ConversationLogger
from .client import API
from .config import resolve_models_dir
from .family_contact import FamilyContact, FamilyContactDialog
from .speech import wav_bytes
from .store import uid
from .voice_picker_ui import VoicePickerDialog

log = logging.getLogger(__name__)

try:
    import sounddevice as sd
except (ImportError, OSError):
    sd = None


def require_audio():
    if sd is None:
        raise RuntimeError("麦克风和扬声器依赖不可用。请完成 scripts\\install.ps1 安装，再重开工作台。")
    return sd


class InterruptiblePlayer:
    """Chunked, gain-controlled audio player supporting sub-30 ms ducking & instant barge-in."""

    def __init__(self, output_device=None):
        self.output_device = output_device
        self._lock = threading.Lock()
        self._abort_event = threading.Event()
        self._playing = False
        self._volume = 1.0
        self._duck_gain = 1.0
        self._target_duck = 1.0
        self._started_at = 0.0
        self._rms_window: deque[float] = deque(maxlen=11)  # ~330 ms trailing peak-hold for acoustic echo
        self.current_rms = 0.0
        self.echo_envelope = 0.0

    @property
    def is_playing(self) -> bool:
        return self._playing

    @property
    def elapsed_ms(self) -> float:
        if not self._playing or not self._started_at:
            return 0.0
        return (time.monotonic() - self._started_at) * 1000.0

    def set_volume(self, value: float):
        with self._lock:
            self._volume = max(0.35, min(1.65, float(value)))

    def adjust_volume(self, delta: float) -> float:
        with self._lock:
            self._volume = max(0.35, min(1.65, self._volume + delta))
            return self._volume

    def duck(self, level: float = 0.15):
        with self._lock:
            self._target_duck = max(0.05, min(1.0, level))

    def restore(self):
        with self._lock:
            self._target_duck = 1.0

    def abort(self):
        self._abort_event.set()

    def play_pcm(self, audio: np.ndarray, sample_rate: int, should_stop) -> bool:
        """Play mono float32 audio synchronously with live ducking & abort checks.

        Returns True if playback finished naturally, False if interrupted/stopped.
        """
        require_audio()
        self._abort_event.clear()
        with self._lock:
            self._duck_gain = 1.0
            self._target_duck = 1.0
        self._playing = True
        self._started_at = time.monotonic()
        self._rms_window.clear()
        self.current_rms = 0.0
        self.echo_envelope = 0.0
        block = max(256, int(sample_rate * 0.03))  # ~30 ms chunks for responsive ducking/barge-in
        completed = True
        try:
            with sd.OutputStream(samplerate=sample_rate, channels=1, dtype="float32",
                                 blocksize=block, device=self.output_device) as stream:
                offset = 0
                total = len(audio)
                while offset < total:
                    if self._abort_event.is_set() or should_stop():
                        completed = False
                        break
                    chunk = audio[offset:offset + block]
                    offset += block
                    with self._lock:
                        # Smooth gain glide per 30 ms block to avoid clicks/pops.
                        self._duck_gain += (self._target_duck - self._duck_gain) * 0.65
                        gain = self._volume * self._duck_gain
                    scaled = np.clip(chunk * gain, -1.0, 1.0).astype(np.float32, copy=False)
                    rms = float(np.sqrt(np.mean(scaled * scaled))) if len(scaled) else 0.0
                    self.current_rms = rms
                    self._rms_window.append(rms)
                    self.echo_envelope = max(self._rms_window) if self._rms_window else rms
                    stream.write(scaled.reshape(-1, 1))
        finally:
            self._playing = False
            self._started_at = 0.0
            self._rms_window.clear()
            self.current_rms = 0.0
            self.echo_envelope = 0.0
        return completed


class VoiceWorker(QThread):
    state = Signal(str)
    level = Signal(float)
    problem = Signal(str)
    captions = Signal(str, str)
    feedback = Signal(str)
    care_status = Signal(bool)
    care_state_changed = Signal(dict)
    speaker_changed = Signal(dict)
    action_triggered = Signal(dict)
    noise_telemetry = Signal(float, bool)
    latency_reported = Signal(dict)
    reminder_due = Signal(dict)
    today_schedules = Signal(list)

    def __init__(self, config):
        require_audio()
        super().__init__()
        self.config = config
        self.stop_event = threading.Event()
        self.paused = threading.Event()
        self.muted = threading.Event()
        self.frames: queue.Queue[np.ndarray] = queue.Queue(maxsize=96)
        self.clips: queue.Queue[tuple] = queue.Queue(maxsize=2)
        self.api = API(
            config["server_url"], config["token"],
            config.get("ca_file", ""), ca_pem=config.get("ca_pem", ""),
        )
        self.player = InterruptiblePlayer(config.get("output_device"))
        self.barge_in_enabled = bool(config.get("barge_in", True))
        self.tts_speed = float(config.get("tts_speed", 0.92))
        self.models_dir = resolve_models_dir(config.get("models_dir"))
        self.frontend = SmartAudioFrontend(
            self.models_dir,
            vad_threshold=float(config.get("vad_threshold", 0.48)),
            energy_threshold=float(config.get("energy_threshold", 0.008)),
            enable_denoiser=bool(config.get("noise_suppression", True)),
        )
        self.barge_detector = BargeInDetector()
        self.chat_logger = ConversationLogger()

        self.session_id = None
        self.offset = 0.0
        self.processor = None
        self.generation = 0
        self.last_ping = 0.0
        self.last_error_cue = 0.0
        self.last_care_poll = 0.0
        self.last_reminder_poll = 0.0
        self.care_cursor = 0
        self.reply_to_care = threading.Event()
        self._last_audio_b64 = ""
        self._last_reply_text = ""
        self._last_telemetry = 0.0
        self._pending_seed_lock = threading.Lock()
        self._pending_seed: list[np.ndarray] = []

    def interrupt(self, seed_frames: list[np.ndarray] | None = None, notice: str = ""):
        """Immediately halt TTS playback / in-flight turn and return to listening."""
        self.generation += 1
        self.player.abort()
        self.barge_detector.reset()
        # Drain stale queued clips from before the interruption.
        while not self.clips.empty():
            try:
                self.clips.get_nowait()
            except queue.Empty:
                break
        if seed_frames:
            with self._pending_seed_lock:
                self._pending_seed = list(seed_frames)
        if not self.paused.is_set() and not self.stop_event.is_set():
            self.state.emit("listening")
            if notice:
                self.feedback.emit(notice)

    def replay_last(self):
        """Replay the most recent spoken answer locally with zero server latency."""
        if not self._last_audio_b64 or self.paused.is_set() or self.stop_event.is_set():
            return False
        encoded = self._last_audio_b64
        gen = self.generation

        def _play():
            self.play_audio(encoded, gen)
            if gen == self.generation and not self.paused.is_set() and not self.stop_event.is_set():
                self.state.emit("listening")

        threading.Thread(target=_play, daemon=True, name="replay-audio").start()
        return True

    def pause(self):
        if self.paused.is_set():
            self.paused.clear()
            self.state.emit("listening" if self.session_id else "connecting")
        else:
            self.paused.set()
            self.reply_to_care.clear()
            self.generation += 1
            self.player.abort()
            try:
                sd.stop()
            except Exception:
                pass
            self.state.emit("paused")
        if self.session_id:
            old_session = self.session_id
            self.session_id = None
            threading.Thread(target=self._close, args=(old_session,), daemon=True).start()

    def _close(self, session):
        try:
            self.api.call("POST", "/v1/sessions/close", {"session_id": session}, timeout=3)
        except Exception:
            pass

    def stop(self):
        self.stop_event.set()
        self.paused.set()
        self.generation += 1
        self.player.abort()
        try:
            sd.stop()
        except Exception:
            pass
        if self.session_id:
            threading.Thread(target=self._close, args=(self.session_id,), daemon=True).start()
        self.api.close()

    def callback(self, data, frames, timing, status):
        if self.paused.is_set() or not self.session_id:
            return
        if self.muted.is_set() and not self.barge_in_enabled:
            return
        try:
            self.frames.put_nowait(data[:, 0].copy())
        except queue.Full:
            pass

    def run(self):
        self.processor = threading.Thread(target=self.process_clips, daemon=True, name="voice-turn")
        self.processor.start()
        try:
            with sd.InputStream(
                samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                blocksize=FRAME_SAMPLES, device=self.config.get("input_device"),
                callback=self.callback,
            ):
                while not self.stop_event.is_set():
                    if self.paused.is_set() or not self.session_id:
                        self.frontend.reset_utterance()
                        self.barge_detector.reset()
                        while not self.frames.empty():
                            try:
                                self.frames.get_nowait()
                            except queue.Empty:
                                break
                        self.stop_event.wait(0.08)
                        continue
                    # Apply any pre-roll captured during a barge-in interruption.
                    with self._pending_seed_lock:
                        if self._pending_seed:
                            self.frontend.seed_preroll(self._pending_seed)
                            self._pending_seed.clear()
                    try:
                        frame = self.frames.get(timeout=0.15)
                    except queue.Empty:
                        continue

                    speaking_now = self.player.is_playing
                    if speaking_now and not self.barge_in_enabled:
                        self.frontend.reset_utterance()
                        self.level.emit(min(1.0, self.player.current_rms * 14))
                        continue

                    result = self.frontend.push(frame, capture_utterance=not speaking_now)
                    display_energy = max(result.rms * 16, self.player.current_rms * 12)
                    self.level.emit(min(1.0, display_energy))

                    now_mono = time.monotonic()
                    if now_mono - self._last_telemetry >= 0.45:
                        self._last_telemetry = now_mono
                        self.noise_telemetry.emit(result.snr_db, result.denoised_by_neural)

                    if speaking_now and self.barge_in_enabled:
                        event, captured = self.barge_detector.update(
                            result,
                            self.player.echo_envelope,
                            playback_elapsed_ms=self.player.elapsed_ms,
                        )
                        if event == "duck":
                            self.player.duck(0.22)
                        elif event == "restore":
                            self.player.restore()
                        elif event == "interrupt":
                            self.chat_logger.log_terminal_event("barge_in", self.barge_detector.last_debug)
                            self.interrupt(seed_frames=captured, notice="已为你打断，请继续说。")
                        continue

                    if result.clip is not None:
                        captured_at = time.time() + self.offset - len(result.clip) / SAMPLE_RATE
                        try:
                            self.clips.put_nowait((result.clip, captured_at, self.generation, result.denoised_by_neural))
                        except queue.Full:
                            pass
        except Exception as error:
            log.warning("Microphone capture failed (%s)", type(error).__name__)
            self.state.emit("error")
            self.problem.emit("麦克风不可用：" + str(error))
            self.stop_event.set()

    def _apply_local_control(self, local_action: str):
        if local_action == "volume_up":
            self.player.adjust_volume(0.25)
        elif local_action == "volume_down":
            self.player.adjust_volume(-0.25)
        elif local_action == "speed_slower":
            self.tts_speed = max(0.76, round(self.tts_speed - 0.12, 2))
        elif local_action == "speed_normal":
            self.tts_speed = 0.94

    def process_clips(self):
        while not self.stop_event.is_set():
            if self.paused.is_set():
                self.stop_event.wait(0.15)
                continue
            try:
                if not self.session_id:
                    self.state.emit("connecting")
                    session = self.api.call("POST", "/v1/sessions", {})
                    if session["device_id"] != self.config["device_id"] or session["protocol"] != 1:
                        raise RuntimeError("设备身份或协议不匹配")
                    self.offset = session["server_time"] - time.time()
                    self.session_id = session["session_id"]
                    if self.paused.is_set() or self.stop_event.is_set():
                        self._close(self.session_id)
                        self.session_id = None
                        continue
                    self.state.emit("listening")
                    self.last_ping = time.monotonic()
                if time.monotonic() - self.last_ping > 5:
                    self.api.call("POST", "/v1/ping", {"session_id": self.session_id}, timeout=3)
                    self.last_ping = time.monotonic()
                if time.monotonic() - self.last_care_poll >= 1.0:
                    self.poll_care(self.session_id, self.generation)
                if time.monotonic() - self.last_reminder_poll >= 15.0:
                    self.poll_reminders(self.session_id, self.generation)
                try:
                    samples, captured, generation, denoised = self.clips.get(timeout=0.15)
                except queue.Empty:
                    continue
                if generation != self.generation or time.time() + self.offset - captured > 20:
                    continue
                session = self.session_id
                self.state.emit("thinking")
                direct_to_care = self.reply_to_care.is_set()
                result = self.api.call("POST", "/v1/turn", {
                    "session_id": session,
                    "event_id": uid(),
                    "captured_at": captured,
                    "audio_b64": base64.b64encode(wav_bytes(samples)).decode(),
                    "conversation": True,
                    "daily_chat": True,
                    "care_message": direct_to_care,
                    "inline_audio": True,
                    "denoised": denoised,
                    "tts_speed": self.tts_speed,
                }, timeout=60)
                if self.paused.is_set() or self.stop_event.is_set() or generation != self.generation:
                    continue

                if result.get("speaker"):
                    self.speaker_changed.emit(result["speaker"])
                if result.get("timings"):
                    self.latency_reported.emit(result["timings"])
                if result.get("action"):
                    action = result["action"]
                    if action.get("kind") == "local_control":
                        self._apply_local_control(action.get("local_action", ""))
                    self.action_triggered.emit(action)
                    if action.get("kind") in ("care_urgent", "care_call", "care_cancel", "care_message"):
                        self.last_care_poll = 0.0  # Trigger immediate care status sync.

                feedback = ""
                if result.get("status") in ("ready", "listening"):
                    transcript, answer = result.get("transcript", ""), result.get("reply", "")
                    if direct_to_care and transcript:
                        self.reply_to_care.clear()
                    self.captions.emit(transcript, answer)
                    if answer:
                        self._last_reply_text = answer
                    if result.get("audio_unavailable"):
                        feedback = "这次无法播报，回复已显示在字幕上。"
                    elif not transcript:
                        feedback = "刚才没听清，可以慢一点再说一遍。"

                inline_audio = result.get("audio_b64")
                if inline_audio:
                    self._last_audio_b64 = inline_audio
                    self.play_audio(inline_audio, generation)
                elif result.get("response_id"):
                    try:
                        reply = self.api.call("POST", "/v1/playback", {
                            "session_id": session, "response_id": result["response_id"],
                        })
                        if reply["device_id"] != self.config["device_id"] or reply["session_id"] != session:
                            raise RuntimeError("播报归属不匹配")
                        self._last_audio_b64 = reply["audio_b64"]
                        self.play_audio(reply["audio_b64"], generation)
                    except Exception as error:
                        log.warning("Family reply playback failed (%s)", type(error).__name__)
                        feedback = "这次无法播报，回复已显示在字幕上。"

                if generation == self.generation and not self.paused.is_set() and not self.stop_event.is_set():
                    self.state.emit("listening")
                    if feedback:
                        self.feedback.emit(feedback)
            except Exception as error:
                log.warning("Family voice request failed (%s)", type(error).__name__)
                self.state.emit("error")
                detail = str(error)
                self.problem.emit(detail if detail.startswith(("401", "409", "422", "429", "503"))
                                  else "与后端的连接中断，正在自动重连。")
                if self.session_id:
                    self._close(self.session_id)
                self.session_id = None
                self.generation += 1
                cue = Path(__file__).parent / "assets" / "offline.wav"
                if cue.exists() and time.monotonic() - self.last_error_cue > 60 and not self.stop_event.is_set() and not self.paused.is_set():
                    self.last_error_cue = time.monotonic()
                    try:
                        with wave.open(str(cue)) as source:
                            audio = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2").astype(np.float32) / 32768
                            self.player.play_pcm(audio, source.getframerate(), lambda: self.stop_event.is_set() or self.paused.is_set())
                    except Exception:
                        pass
                self.stop_event.wait(3)
            finally:
                self.muted.clear()

    def poll_care(self, session, generation):
        result = self.api.call("GET", f"/v1/care?session_id={session}&since={self.care_cursor}", timeout=4)
        self.last_care_poll = time.monotonic()
        if generation != self.generation or self.stop_event.is_set() or self.paused.is_set():
            return
        self.care_status.emit(result["active"])
        self.care_state_changed.emit(result)
        for message in result["messages"]:
            if generation != self.generation or self.stop_event.is_set() or self.paused.is_set():
                break
            self.care_cursor = message["id"]
            self.captions.emit("", f"{message['name']}：{message['text']}")
            try:
                response = self.api.call("POST", "/v1/care/playback", {
                    "session_id": session, "message_id": message["id"],
                }, timeout=12)
                self._last_audio_b64 = response["audio_b64"]
                self.play_audio(response["audio_b64"], generation)
            except Exception:
                log.warning("Care message could not be spoken", exc_info=True)
        if result["messages"] and generation == self.generation and not self.paused.is_set():
            self.state.emit("listening")

    def poll_reminders(self, session, generation):
        self.last_reminder_poll = time.monotonic()
        try:
            sched = self.api.call("GET", "/v1/schedules/today", timeout=4)
            self.today_schedules.emit(sched.get("items", []))
            due = self.api.call("GET", f"/v1/reminders/due?session_id={session}", timeout=12)
        except Exception:
            return
        if generation != self.generation or self.stop_event.is_set() or self.paused.is_set():
            return
        for rem in due.get("reminders", []):
            if generation != self.generation or self.stop_event.is_set() or self.paused.is_set():
                break
            self.reminder_due.emit(rem)
            self.captions.emit("", rem.get("spoken_text", rem.get("title", "")))
            if rem.get("audio_b64"):
                self._last_audio_b64 = rem["audio_b64"]
                self.play_audio(rem["audio_b64"], generation)
        if due.get("reminders") and generation == self.generation and not self.paused.is_set():
            self.state.emit("listening")

    def respond_reminder(self, log_id: str, action: str):
        def _send():
            try:
                self.api.call("POST", f"/v1/reminders/{log_id}/respond", {"action": action}, timeout=5)
                self.last_reminder_poll = 0.0
            except Exception:
                pass
        threading.Thread(target=_send, daemon=True, name="reminder-ack").start()

    def play_audio(self, encoded, generation):
        if self.paused.is_set() or self.stop_event.is_set() or generation != self.generation:
            return
        with wave.open(io.BytesIO(base64.b64decode(encoded, validate=True))) as source:
            rate = source.getframerate()
            audio = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2").astype(np.float32) / 32768
        self.barge_detector.reset()
        self.state.emit("speaking")
        self.muted.set()
        try:
            finished = self.player.play_pcm(
                audio, rate,
                lambda: self.paused.is_set() or self.stop_event.is_set() or generation != self.generation,
            )
            if finished:
                # Short 120 ms acoustic tail settle instead of old 400 ms stall.
                self.stop_event.wait(0.12)
        finally:
            self.muted.clear()
            self.barge_detector.reset()


class OrbWindow(QWidget):
    """Elderly-friendly household voice companion with live speaker badge, large captions,
    interruptible organic orb, care call progress banner, and high-contrast safety dock."""

    STATES = {
        "listening": ("#c9f0e2", "#167a5f", "#0c4b3c", "正在聆听 · 直接和我说话"),
        "paused": ("#e1e8ee", "#5a6c7e", "#314152", "已暂停 · 点击球体恢复"),
        "speaking": ("#d2e8ff", "#2165b5", "#14427d", "正在播报 · 随时开口可打断"),
        "thinking": ("#e9e2ff", "#654bb2", "#432f7d", "正在为您思考…"),
        "connecting": ("#dbe9f8", "#3f6a96", "#28496c", "正在连接社区后台…"),
        "error": ("#fde6cd", "#a65c1b", "#723d0e", "连接暂不可用"),
    }

    WEEKDAYS = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")

    def __init__(self, config=None, preview=False):
        super().__init__()
        self.setWindowTitle("社区管家 · 家庭端")
        self.setMinimumSize(460, 470)
        self.resize(920, 760)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)

        self.phase = 0.0
        self.energy = 0.0
        self.ripples: deque[float] = deque(maxlen=4)
        self.mode = "connecting"
        self.last_error = ""
        self.dark_mode = False
        self.minimal_mode = False
        self.large_captions = True
        self.care_active_state: dict = {}
        self.active_reminder: dict = {}
        self.speaker_state: dict = {"status": "unknown", "name": "", "confidence": 0.0}
        self.recent_turns: deque[tuple[str, str]] = deque(maxlen=3)
        self.worker = None
        self.device_config = config if not preview else None
        self.contact = None
        self.contact_dialogs = {}

        # --- Top Bar: Live Clock + Speaker Voiceprint Pill + Noise/Settings ---
        self.top_bar = QWidget(self)
        self.top_bar.setObjectName("topBar")
        top_row = QHBoxLayout(self.top_bar)
        top_row.setContentsMargins(20, 12, 16, 4)
        top_row.setSpacing(12)

        clock_box = QVBoxLayout()
        clock_box.setSpacing(0)
        self.clock_label = QLabel()
        self.clock_label.setTextFormat(Qt.TextFormat.PlainText)
        self.date_label = QLabel()
        self.date_label.setTextFormat(Qt.TextFormat.PlainText)
        clock_box.addWidget(self.clock_label)
        clock_box.addWidget(self.date_label)
        top_row.addLayout(clock_box)
        top_row.addStretch()

        self.speaker_badge = QLabel("🎤 准备就绪")
        self.speaker_badge.setTextFormat(Qt.TextFormat.PlainText)
        self.speaker_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.speaker_badge.setAccessibleName("当前识别到的说话人")
        top_row.addWidget(self.speaker_badge)

        self.noise_badge = QLabel("抗噪已开启")
        self.noise_badge.setTextFormat(Qt.TextFormat.PlainText)
        self.noise_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top_row.addWidget(self.noise_badge)

        self.schedule_pill = QPushButton("📅 今日日程")
        self.schedule_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.schedule_pill.clicked.connect(self.open_today_schedule)
        top_row.addWidget(self.schedule_pill)
        top_row.addStretch()

        self.menu_button = QToolButton(self)
        self.menu_button.setText("设置")
        self.menu_button.setAccessibleName("家庭端设置")
        self.menu_button.setFixedSize(88, 46)
        self.menu_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)

        # --- Center Interactive Orb Button ---
        self.control = QPushButton(self)
        self.control.setCursor(Qt.CursorShape.PointingHandCursor)
        self.control.setStyleSheet("QPushButton { background: transparent; border: 0; padding: 0; }")
        self.control.clicked.connect(self.toggle)
        self.control.pressed.connect(self.update)
        self.control.released.connect(self.update)
        self.control.setFocus()

        # --- Dynamic Care Call Progress Banner ---
        self.care_banner = QFrame(self)
        self.care_banner.setObjectName("careBanner")
        banner_row = QHBoxLayout(self.care_banner)
        banner_row.setContentsMargins(18, 10, 14, 10)
        banner_row.setSpacing(10)
        self.care_banner_text = QLabel("")
        self.care_banner_text.setTextFormat(Qt.TextFormat.PlainText)
        self.care_banner_text.setWordWrap(True)
        banner_row.addWidget(self.care_banner_text, 1)
        self.care_banner_voice = QPushButton("语音留言")
        self.care_banner_voice.setCursor(Qt.CursorShape.PointingHandCursor)
        self.care_banner_voice.clicked.connect(self.arm_care_reply)
        banner_row.addWidget(self.care_banner_voice)
        self.care_banner_cancel = QPushButton("取消呼叫")
        self.care_banner_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.care_banner_cancel.clicked.connect(self.cancel_care_call)
        banner_row.addWidget(self.care_banner_cancel)
        self.care_banner.hide()

        # --- Proactive Reminder Card (Warm Amber · No Delete Button for Elder Safety) ---
        self.reminder_banner = QFrame(self)
        self.reminder_banner.setObjectName("reminderBanner")
        rem_row = QHBoxLayout(self.reminder_banner)
        rem_row.setContentsMargins(18, 10, 14, 10)
        rem_row.setSpacing(10)
        self.reminder_text = QLabel("")
        self.reminder_text.setTextFormat(Qt.TextFormat.PlainText)
        self.reminder_text.setWordWrap(True)
        rem_row.addWidget(self.reminder_text, 1)
        self.reminder_ack_btn = QPushButton("已完成")
        self.reminder_ack_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reminder_ack_btn.clicked.connect(lambda: self.respond_active_reminder("ack"))
        rem_row.addWidget(self.reminder_ack_btn)
        self.reminder_snooze_btn = QPushButton("10分钟后再提醒")
        self.reminder_snooze_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reminder_snooze_btn.clicked.connect(lambda: self.respond_active_reminder("snooze"))
        rem_row.addWidget(self.reminder_snooze_btn)
        self.reminder_banner.hide()

        # --- Mirror Large Captions Card ---
        self.captions_panel = QWidget(self)
        self.captions_panel.setObjectName("captions")
        self.captions_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        caption_layout = QVBoxLayout(self.captions_panel)
        caption_layout.setContentsMargins(24, 14, 24, 14)
        caption_layout.setSpacing(6)
        self.resident_caption = self.caption_label(22, "#46605a")
        self.assistant_caption = self.caption_label(32, "#122b27")
        caption_layout.addWidget(self.resident_caption)
        caption_layout.addWidget(self.assistant_caption)
        self.resident_caption.hide()
        self.assistant_caption.setText("小刘在这里。直接和我说话，或说“帮我叫护工”。")
        self.status_caption = self.caption_label(16, "#4d6760")
        caption_layout.addWidget(self.status_caption)
        self.care_reply = QPushButton("用语音回复社区")
        self.care_reply.setCursor(Qt.CursorShape.PointingHandCursor)
        self.care_reply.clicked.connect(self.arm_care_reply)
        self.care_reply.hide()
        caption_layout.addWidget(self.care_reply, alignment=Qt.AlignmentFlag.AlignHCenter)

        # --- Elderly-Friendly High-Contrast Safety Action Dock ---
        self.dock = QWidget(self)
        self.dock.setObjectName("safetyDock")
        dock_row = QHBoxLayout(self.dock)
        dock_row.setContentsMargins(0, 0, 0, 0)
        dock_row.setSpacing(12)

        self.call_button = QPushButton("呼叫护工")
        self.call_button.setAccessibleName("呼叫社区护工")
        self.call_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.call_button.setMinimumHeight(60)
        self.call_button.clicked.connect(lambda: self.trigger_care_call("normal"))

        self.urgent_button = QPushButton("紧急求助")
        self.urgent_button.setAccessibleName("紧急求助呼叫护工")
        self.urgent_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.urgent_button.setMinimumHeight(60)
        self.urgent_button.clicked.connect(lambda: self.trigger_care_call("urgent"))

        self.chat_button = QPushButton("联系记录")
        self.chat_button.setAccessibleName("打开与护工的聊天窗口")
        self.chat_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chat_button.setMinimumHeight(60)
        self.chat_button.clicked.connect(lambda: self.open_contact(history=False))

        self.replay_button = QPushButton("重播")
        self.replay_button.setAccessibleName("再听一遍小刘刚说的话")
        self.replay_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.replay_button.setMinimumHeight(60)
        self.replay_button.clicked.connect(self.replay_last)

        self.pause_button = QPushButton("暂停")
        self.pause_button.setAccessibleName("暂停或继续聆听")
        self.pause_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pause_button.setMinimumHeight(60)
        self.pause_button.clicked.connect(self.toggle)

        for btn, stretch in ((self.call_button, 2), (self.urgent_button, 2),
                             (self.chat_button, 1), (self.replay_button, 1), (self.pause_button, 1)):
            dock_row.addWidget(btn, stretch)

        # --- Menu Setup ---
        menu = QMenu(self.menu_button)
        if self.device_config:
            menu.addAction("账户信息…", self.show_account)
            menu.addAction("📅 今日日程与提醒…", self.open_today_schedule)
            menu.addAction("🎙 挑选声音 / 家属音色克隆…", self.open_voice_picker)
            menu.addAction("🔒 家属健康管理（需口令）…", self.open_guardian_health)
            menu.addSeparator()
            menu.addAction("直接呼叫护工", lambda: self.trigger_care_call("normal"))
            menu.addAction("紧急呼叫护工", lambda: self.trigger_care_call("urgent"))
            menu.addAction("打开护工聊天…", lambda: self.open_contact(history=False))
            menu.addAction("查看联系记录…", lambda: self.open_contact(history=True))
            menu.addSeparator()
        self.caption_toggle = menu.addAction("超大字幕")
        self.caption_toggle.setCheckable(True)
        self.caption_toggle.setChecked(True)
        self.caption_toggle.toggled.connect(self.set_caption_size)

        self.night_toggle = menu.addAction("夜间高对比护眼模式")
        self.night_toggle.setCheckable(True)
        self.night_toggle.toggled.connect(self.set_dark_mode)

        self.minimal_toggle = menu.addAction("极简纯球体模式")
        self.minimal_toggle.setCheckable(True)
        self.minimal_toggle.toggled.connect(self.set_minimal_mode)

        self.slow_toggle = menu.addAction("慢速清晰播报（0.82x）")
        self.slow_toggle.setCheckable(True)
        self.slow_toggle.toggled.connect(self.set_slow_speech)

        self.barge_toggle = menu.addAction("播报时允许语音打断")
        self.barge_toggle.setCheckable(True)
        self.barge_toggle.setChecked(bool((config or {}).get("barge_in", True)))
        self.barge_toggle.toggled.connect(self.set_barge_in)

        menu.addAction("打开本地对话记录…", self.open_chat_logs)
        menu.addAction("清除显示内容", lambda: self.show_captions("", ""))
        menu.addAction("全屏 / 退出全屏", self.fullscreen)
        menu.addSeparator()
        menu.addAction("打开社区端登记与录入声纹", self.open_staff)
        menu.addAction("隐藏设置按钮（F10 恢复）", self.menu_button.hide)
        self.menu_button.setMenu(menu)

        QShortcut(QKeySequence("F10"), self, activated=self.toggle_menu)
        QShortcut(QKeySequence("Ctrl+Shift+S"), self, activated=self.toggle_menu)
        QShortcut(QKeySequence("Escape"), self, activated=self.close)
        QShortcut(QKeySequence("F11"), self, activated=self.fullscreen)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(lambda point: menu.popup(self.mapToGlobal(point)))

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.animate)

        self.clock_timer = QTimer(self)
        self.clock_timer.timeout.connect(self.refresh_clock)
        self.clock_timer.start(1000)
        self.refresh_clock()

        self.apply_theme()
        self.set_state("listening" if preview else "connecting")

        if config and not preview:
            self.worker = VoiceWorker(config)
            self.contact = FamilyContact(self.worker.api, config["device_id"], self)
            self.contact.finished.connect(self.contact_finished)
            self.worker.state.connect(self.set_state)
            self.worker.level.connect(self.set_level)
            self.worker.problem.connect(self.set_error)
            self.worker.captions.connect(self.show_captions)
            self.worker.feedback.connect(self.show_feedback)
            self.worker.care_status.connect(self.show_care_status)
            self.worker.care_state_changed.connect(self.update_care_banner)
            self.worker.speaker_changed.connect(self.update_speaker_badge)
            self.worker.action_triggered.connect(self.handle_voice_action)
            self.worker.noise_telemetry.connect(self.update_noise_badge)
            self.worker.reminder_due.connect(self.show_proactive_reminder)
            self.worker.today_schedules.connect(self.update_next_schedule_pill)
            self.worker.start()

    def apply_theme(self):
        dark = self.dark_mode
        ink = "#f2f8f5" if dark else "#122b27"
        sub = "#a9c5be" if dark else "#49635d"
        card_bg = "#172a27" if dark else "#ffffff"
        card_bd = "#2a4742" if dark else "#d2e2dc"
        btn_bg = "#1d3531" if dark else "#ffffff"
        btn_bd = "#335750" if dark else "#c4d9d1"
        btn_hover = "#264640" if dark else "#ebf5f1"

        self.clock_label.setStyleSheet(f"font-size:28px;font-weight:700;color:{ink};")
        self.date_label.setStyleSheet(f"font-size:13px;font-weight:600;color:{sub};")
        self.captions_panel.setStyleSheet(
            f"QWidget#captions {{ background:{card_bg}; border:1.5px solid {card_bd}; border-radius:24px; }}"
        )
        self.resident_caption.setStyleSheet(f"font-size:21px;color:{sub};font-weight:600;")
        self.assistant_caption.setStyleSheet(
            f"font-size:{32 if self.large_captions else 24}px;color:{ink};font-weight:700;"
        )
        self.status_caption.setStyleSheet(f"font-size:15px;color:{sub};font-weight:600;")
        self.menu_button.setStyleSheet(
            f"QToolButton {{ background:{btn_bg}; color:{ink}; border:1.5px solid {btn_bd};"
            f" border-radius:14px; font-size:15px; font-weight:700; }}"
            f"QToolButton:hover {{ background:{btn_hover}; border-color:#1a7a62; }}"
        )
        base_btn = (
            f"QPushButton {{ background:{btn_bg}; color:{ink}; border:1.5px solid {btn_bd};"
            f" border-radius:16px; font-size:18px; font-weight:700; padding:6px 14px; }}"
            f"QPushButton:hover {{ background:{btn_hover}; border-color:#1c8469; }}"
            f"QPushButton:pressed {{ background:#1a685b; color:#ffffff; }}"
        )
        self.chat_button.setStyleSheet(base_btn)
        self.replay_button.setStyleSheet(base_btn)
        self.pause_button.setStyleSheet(base_btn)
        self.call_button.setStyleSheet(
            "QPushButton { background:#186c5c; color:#ffffff; border:0; border-radius:16px;"
            " font-size:19px; font-weight:700; padding:6px 18px; }"
            "QPushButton:hover { background:#13574a; }"
            "QPushButton:pressed { background:#0e4339; }"
        )
        self.urgent_button.setStyleSheet(
            "QPushButton { background:#c53439; color:#ffffff; border:0; border-radius:16px;"
            " font-size:19px; font-weight:700; padding:6px 18px; }"
            "QPushButton:hover { background:#a7282d; }"
            "QPushButton:pressed { background:#8a1f23; }"
        )
        self.care_reply.setStyleSheet(
            "QPushButton { background:#186c5c; color:#ffffff; border:0; border-radius:12px;"
            " font-size:16px; font-weight:700; padding:8px 20px; }"
            "QPushButton:hover { background:#13574a; }"
        )
        self.noise_badge.setStyleSheet(
            f"background:{'#1c3531' if dark else '#e9f4ef'}; color:{sub};"
            f" border:1px solid {card_bd}; border-radius:13px; padding:5px 12px; font-size:13px; font-weight:600;"
        )
        self.schedule_pill.setStyleSheet(
            f"QPushButton {{ background:{'#1c3531' if dark else '#fff7ea'}; color:{'#ffd89b' if dark else '#8c4e12'};"
            f" border:1.5px solid {'#426458' if dark else '#ead1a8'}; border-radius:14px;"
            " padding:5px 13px; font-size:13px; font-weight:700; min-height:28px; }"
            "QPushButton:hover { border-color:#c2691b; }"
        )
        self.reminder_banner.setStyleSheet(
            "QFrame#reminderBanner { background:#fff6e6; border:2px solid #e6b974; border-radius:18px; }"
        )
        self.reminder_text.setStyleSheet("color:#7d420c; font-size:18px; font-weight:700;")
        self.reminder_ack_btn.setStyleSheet(
            "QPushButton { background:#186c5c; color:#ffffff; border:0; border-radius:12px;"
            " padding:8px 16px; font-size:16px; font-weight:700; min-height:42px; }"
            "QPushButton:hover { background:#135447; }"
        )
        self.reminder_snooze_btn.setStyleSheet(
            "QPushButton { background:#ffffff; color:#7d420c; border:1.5px solid #ddb373;"
            " border-radius:12px; padding:8px 14px; font-size:15px; font-weight:700; min-height:42px; }"
            "QPushButton:hover { background:#ffefd4; }"
        )
        self._style_speaker_badge()
        self._style_care_banner()
        self.update()

    def _style_speaker_badge(self):
        dark = self.dark_mode
        status = self.speaker_state.get("status", "unknown")
        name = self.speaker_state.get("name", "")
        if status in ("matched", "sticky") and name:
            bg = "#14493c" if dark else "#dff4ec"
            fg = "#8cf0cf" if dark else "#115845"
            bd = "#247d67" if dark else "#a7dcc9"
            suffix = "声纹已识别" if status == "matched" else "持续对话中"
            self.speaker_badge.setText(f"● {name} · {suffix}")
        elif status == "guest" and name:
            guest_id = str(self.speaker_state.get("guest_id") or "")
            idx = int(guest_id.split("-")[-1]) if guest_id.startswith("guest-") and guest_id.split("-")[-1].isdigit() else 1
            palettes_light = (
                ("#e8f0fe", "#1d4f91", "#b5cef5"),
                ("#f3e8fd", "#633594", "#d6baf5"),
                ("#fef1e2", "#964d14", "#ecc89d"),
                ("#e4f4f8", "#186275", "#afdbe6"),
            )
            palettes_dark = (
                ("#1a3252", "#9cc6ff", "#355d94"),
                ("#34214a", "#dcbaff", "#5f3c87"),
                ("#452b14", "#ffd29d", "#7c4e24"),
                ("#153a44", "#92e4f5", "#29697a"),
            )
            bg, fg, bd = (palettes_dark if dark else palettes_light)[(idx - 1) % 4]
            self.speaker_badge.setText(f"● {name} · 自动声纹区分")
        elif status == "multiple":
            bg = "#3e2f16" if dark else "#fff4e2"
            fg = "#ffd08a" if dark else "#8c4e12"
            bd = "#785722" if dark else "#e8cca0"
            self.speaker_badge.setText("多人环境 · 隐私档案已保护")
        else:
            bg = "#1d3130" if dark else "#eef4f2"
            fg = "#b0ccc6" if dark else "#49635d"
            bd = "#2e4b48" if dark else "#d2e0db"
            self.speaker_badge.setText("声纹待识别 · 公共对话")
        self.speaker_badge.setStyleSheet(
            f"background:{bg}; color:{fg}; border:1.5px solid {bd};"
            " border-radius:15px; padding:6px 14px; font-size:14px; font-weight:700;"
        )

    def _style_care_banner(self):
        urgent = self.care_active_state.get("priority") == "urgent"
        claimed = self.care_active_state.get("state") == "claimed"
        if urgent and not claimed:
            bg, bd, fg = "#fff0ef", "#e59894", "#9c1e24"
        elif claimed:
            bg, bd, fg = "#e6f6ef", "#9bd6c0", "#115342"
        else:
            bg, bd, fg = "#fff6e8", "#e8c897", "#874a11"
        self.care_banner.setStyleSheet(
            f"QFrame#careBanner {{ background:{bg}; border:1.5px solid {bd}; border-radius:16px; }}"
        )
        self.care_banner_text.setStyleSheet(f"color:{fg}; font-size:17px; font-weight:700;")
        btn_css = (
            "QPushButton { background:#ffffff; color:#183a34; border:1px solid #bfd4cc;"
            " border-radius:10px; padding:6px 12px; font-size:14px; font-weight:700; min-height:34px; }"
            "QPushButton:hover { background:#edf6f2; }"
        )
        self.care_banner_voice.setStyleSheet(btn_css)
        self.care_banner_cancel.setStyleSheet(btn_css)

    def refresh_clock(self):
        now = datetime.now()
        self.clock_label.setText(now.strftime("%H:%M"))
        self.date_label.setText(f"{now.month}月{now.day}日 {self.WEEKDAYS[now.weekday()]}")
        if self.care_active_state.get("active"):
            self._update_care_banner_text()

    def set_dark_mode(self, enabled: bool):
        self.dark_mode = bool(enabled)
        self.apply_theme()

    def set_minimal_mode(self, enabled: bool):
        self.minimal_mode = bool(enabled)
        self.place_content()

    def set_slow_speech(self, slow: bool):
        if self.worker:
            self.worker.tts_speed = 0.82 if slow else 0.94
        self.show_feedback("已切换为慢速清晰播报。" if slow else "已恢复标准播报语速。")

    def set_barge_in(self, enabled: bool):
        if self.worker:
            self.worker.barge_in_enabled = bool(enabled)
            self.worker.barge_detector.reset()
        self.show_feedback("已开启播报语音打断。" if enabled else "已关闭播报语音打断（仍可点击球体打断）。")

    def open_chat_logs(self):
        folder = ConversationLogger().directory
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            self.show_feedback(f"对话记录位于：{folder}")

    def update_speaker_badge(self, info: dict):
        self.speaker_state = dict(info)
        self._style_speaker_badge()
        self.place_content()

    def update_noise_badge(self, snr_db: float, using_neural: bool):
        tag = "GTCRN 降噪" if using_neural else "自适应抗噪"
        quality = "安静" if snr_db < 6 else "清晰" if snr_db > 10 else "抗噪中"
        self.noise_badge.setText(f"{tag} · {quality}")

    def handle_voice_action(self, action: dict):
        kind = action.get("kind")
        if kind == "local_control":
            act = action.get("local_action")
            if act == "captions_large":
                self.caption_toggle.setChecked(True)
            elif act == "captions_normal":
                self.caption_toggle.setChecked(False)
            elif act == "speed_slower":
                self.slow_toggle.blockSignals(True)
                self.slow_toggle.setChecked(True)
                self.slow_toggle.blockSignals(False)
            elif act == "speed_normal":
                self.slow_toggle.blockSignals(True)
                self.slow_toggle.setChecked(False)
                self.slow_toggle.blockSignals(False)
        elif kind in ("care_urgent", "care_call"):
            self.update_care_banner({
                "active": True,
                "state": "waiting",
                "priority": action.get("priority", "normal"),
                "assignee_name": None,
                "created": time.time(),
            })
        elif kind == "care_cancel" and action.get("outcome") == "closed":
            self.update_care_banner({"active": False})
        elif kind in ("schedule_ack", "schedule_snooze"):
            self.active_reminder = {}
            self.reminder_banner.hide()
            self.place_content()

    def show_proactive_reminder(self, reminder: dict):
        self.active_reminder = dict(reminder)
        k_name = SCHEDULE_KINDS.get(reminder.get("kind", ""), ("提醒", "", ""))[0]
        note = f" · {reminder['dosage_note']}" if reminder.get("dosage_note") else ""
        self.reminder_text.setText(f"⏰ {reminder.get('time_of_day', '')} 【{k_name}】{reminder.get('title', '')}{note}")
        self.reminder_banner.setVisible(not self.minimal_mode)
        self.place_content()

    def respond_active_reminder(self, action: str):
        log_id = self.active_reminder.get("log_id")
        if self.worker and log_id:
            self.worker.respond_reminder(log_id, action)
        self.active_reminder = {}
        self.reminder_banner.hide()
        self.show_feedback("好的，已为您打卡记录完成。" if action == "ack" else "好的，10 分钟后再提醒您一次。")
        self.place_content()

    def update_next_schedule_pill(self, items: list):
        now_str = datetime.now().strftime("%H:%M")
        pending = [i for i in items if i.get("today_status") in ("pending", "delivered", "snoozed")]
        upcoming = [i for i in pending if i.get("time_of_day", "") >= now_str] or pending
        if upcoming:
            nxt = upcoming[0]
            self.schedule_pill.setText(f"⏰ {nxt['time_of_day']} {nxt['title'][:8]}")
        else:
            self.schedule_pill.setText("📅 今日日程已完成")

    def open_today_schedule(self):
        api = self.worker.api if self.worker else None
        HouseholdScheduleDialog(api, parent=self).exec()

    def open_voice_picker(self):
        api = self.worker.api if self.worker else None
        play_fn = (lambda b64: self.worker.play_audio(b64, self.worker.generation)) if self.worker else None
        VoicePickerDialog(api, play_fn=play_fn, is_household=True, parent=self).exec()

    def open_guardian_health(self):
        if not self.worker:
            return
        pin = prompt_guardian_pin(self)
        if not pin:
            return
        GuardianHealthDialog(self.worker.api, pin, parent=self).exec()
        self.worker.last_reminder_poll = 0.0

    def trigger_care_call(self, priority: str):
        if not self.contact:
            self.show_feedback("预览模式：已模拟发送护工呼叫。")
            self.update_care_banner({
                "active": True, "state": "waiting", "priority": priority,
                "assignee_name": None, "created": time.time(),
            })
            return
        self.contact.request("call", priority)
        self.update_care_banner({
            "active": True, "state": "waiting", "priority": priority,
            "assignee_name": None, "created": time.time(),
        })
        self.show_feedback("已发送紧急求助，护工接单后我会马上通知你。" if priority == "urgent"
                           else "已发送呼叫，社区护工接单后我会告诉你。")

    def cancel_care_call(self):
        if not self.contact:
            self.update_care_banner({"active": False})
            self.show_feedback("已取消本次呼叫。")
            return
        self.contact.request("cancel")
        self.show_feedback("正在取消本次呼叫…")

    def replay_last(self):
        if self.worker and self.worker.replay_last():
            self.show_feedback("正在为你再播报一遍。")
        else:
            self.show_feedback("当前没有可重播的语音。")

    def update_care_banner(self, data: dict):
        self.care_active_state = dict(data)
        active = bool(data.get("active"))
        self.care_banner.setVisible(active and not self.minimal_mode)
        if active:
            self._style_care_banner()
            self._update_care_banner_text()
        self.place_content()

    def _update_care_banner_text(self):
        state = self.care_active_state.get("state")
        priority = self.care_active_state.get("priority", "normal")
        assignee = self.care_active_state.get("assignee_name")
        created = self.care_active_state.get("created") or time.time()
        elapsed = max(0, int(time.time() - created))
        mins, secs = divmod(elapsed, 60)
        timer_text = f"{mins:02d}:{secs:02d}"
        if state == "claimed":
            who = assignee or "社区护工"
            self.care_banner_text.setText(f"护工 {who} 已接单 · 正在为您跟进")
            self.care_banner_cancel.setText("通知暂缓")
        elif priority == "urgent":
            self.care_banner_text.setText(f"紧急求助已发出 · 等待护工接单（已等 {timer_text}）")
            self.care_banner_cancel.setText("取消呼叫")
        else:
            self.care_banner_text.setText(f"已呼叫护工 · 等待接单中（已等 {timer_text}）")
            self.care_banner_cancel.setText("取消呼叫")

    def fullscreen(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    @staticmethod
    def caption_label(size, color):
        widget = QLabel()
        widget.setWordWrap(True)
        widget.setTextFormat(Qt.TextFormat.PlainText)
        widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
        widget.setStyleSheet(f"font-size:{size}px; color:{color}; font-weight:600;")
        return widget

    def show_captions(self, resident, answer):
        speaker_name = self.speaker_state.get("name") if self.speaker_state.get("status") in ("matched", "sticky", "guest") else ""
        if resident:
            display_resident = f"{speaker_name}：{resident}" if speaker_name else resident
            self.resident_caption.setText(display_resident[:84])
        else:
            self.resident_caption.setText("")
        self.resident_caption.setVisible(bool(resident))
        self.assistant_caption.setText(answer[:100])
        self.assistant_caption.setVisible(bool(answer))
        if resident or answer:
            self.recent_turns.append((resident, answer))
        self.place_content()

    def set_caption_size(self, large):
        self.large_captions = bool(large)
        self.apply_theme()
        self.place_content()

    def show_care_status(self, active):
        if self.care_reply.isHidden() == active:
            self.care_reply.setVisible(active and self.minimal_mode)
            self.place_content()

    def arm_care_reply(self):
        if self.worker and not self.worker.paused.is_set():
            if self.mode in ("speaking", "thinking"):
                self.worker.interrupt()
            self.worker.reply_to_care.set()
            self.status_caption.setText("请直接说出要转达给护工的话。")
            self.place_content()

    def toggle_menu(self):
        self.menu_button.setVisible(self.menu_button.isHidden())

    def show_account(self):
        config = self.device_config
        dialog = QMessageBox(self)
        dialog.setWindowTitle("家庭端账户")
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        account = config.get("name", "家庭端")
        location = config.get("location") or "未设置"
        community = config.get("community_name")
        details = [account, f"使用地点  {location}"]
        if community:
            details.append(f"所属社区  {community}")
        if self.worker:
            details.append(f"语音引擎  {self.worker.frontend.mode_summary}")
        dialog.setText("\n".join(details))
        dialog.exec()

    def open_contact(self, *, history):
        if not self.contact:
            self.show_feedback("预览模式暂不支持打开联系记录。")
            return
        dialog = self.contact_dialogs.get(history)
        if dialog is None:
            dialog = FamilyContactDialog(self.contact, history=history, parent=self)
            self.contact_dialogs[history] = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def contact_finished(self, action, data, error):
        if action == "call":
            self.status_caption.setText(error or "已发送呼叫，等待护工接单。")
            self.place_content()
        elif action == "cancel":
            if not error and data and data.get("outcome") == "closed":
                self.update_care_banner({"active": False})
                self.status_caption.setText("已取消本次呼叫。")
            else:
                self.status_caption.setText(error or "已通知护工您目前没事了。")
            self.place_content()

    def open_staff(self):
        if self.worker and not self.worker.paused.is_set():
            self.worker.pause()
        args = ["desktop"] if getattr(sys, "frozen", False) else ["-m", "community_butler", "desktop"]
        QProcess.startDetached(sys.executable, args)

    def resizeEvent(self, event):
        self.place_content()
        super().resizeEvent(event)

    def place_content(self):
        w, h = self.width(), self.height()
        compact = h < 540 or self.minimal_mode
        show_dock = not compact
        show_top = not self.minimal_mode and h >= 510

        self.menu_button.move(w - self.menu_button.width() - 16, 14)
        self.menu_button.raise_()

        self.top_bar.setVisible(show_top)
        top_reserved = 16
        if show_top:
            self.top_bar.setGeometry(0, 0, w - self.menu_button.width() - 24, 64)
            self.noise_badge.setVisible(w >= 780)
            self.schedule_pill.setVisible(w >= 640)
            top_reserved = 68

        bottom_cursor = h - 18
        self.dock.setVisible(show_dock)
        if show_dock:
            dock_w = min(w - 36, 800)
            dock_h = 62
            self.dock.setGeometry((w - dock_w) // 2, bottom_cursor - dock_h, dock_w, dock_h)
            bottom_cursor -= dock_h + 12

        panel_w = min(w - 32, 800)
        self.captions_panel.setFixedWidth(panel_w)
        self.captions_panel.adjustSize()
        cap_h = self.captions_panel.height()
        self.captions_panel.move((w - panel_w) // 2, bottom_cursor - cap_h)
        bottom_cursor -= cap_h + 10

        if not self.care_banner.isHidden():
            self.care_banner.setFixedWidth(panel_w)
            self.care_banner.adjustSize()
            ban_h = self.care_banner.height()
            self.care_banner.move((w - panel_w) // 2, bottom_cursor - ban_h)
            bottom_cursor -= ban_h + 10

        if not self.reminder_banner.isHidden():
            self.reminder_banner.setFixedWidth(panel_w)
            self.reminder_banner.adjustSize()
            rem_h = self.reminder_banner.height()
            self.reminder_banner.move((w - panel_w) // 2, bottom_cursor - rem_h)
            bottom_cursor -= rem_h + 10

        available_h = max(92, bottom_cursor - top_reserved)
        side = min(int(min(w, h) * 0.36), max(82, available_h - 12))
        center_y = top_reserved + available_h / 2
        orb_top = max(top_reserved, int(center_y - side / 2))
        # Guarantee orb never overlaps captions_panel even at minimum window size.
        max_orb_bottom = self.captions_panel.y() - 8
        if orb_top + side > max_orb_bottom:
            side = max(72, max_orb_bottom - orb_top)
        self.control.setGeometry((w - side) // 2, orb_top, side, side)
        self.update()

    def set_state(self, state):
        if self.worker and self.worker.paused.is_set() and state != "paused":
            return
        self.mode = state
        if state == "paused":
            self.control.setAccessibleName("恢复聆听")
            self.pause_button.setText("继续")
        elif state in ("speaking", "thinking"):
            self.control.setAccessibleName("打断并聆听")
            self.pause_button.setText("打断")
        else:
            self.control.setAccessibleName("暂停聆听")
            self.pause_button.setText("暂停")
        self.control.setAccessibleDescription(self.STATES[state][3])
        if not self.worker or not self.worker.reply_to_care.is_set():
            self.status_caption.setText(self.STATES[state][3])
            self.place_content()
        if state in ("paused", "error", "connecting"):
            self.timer.stop()
            self.energy = 0.0
        elif not self.timer.isActive():
            self.timer.start(16)  # Smooth 60 fps organic animation
        self.update()

    def set_level(self, value):
        self.energy = max(self.energy * 0.65, float(value))
        if value > 0.22 and (not self.ripples or self.ripples[-1] > 0.28):
            self.ripples.append(0.0)

    def set_error(self, message):
        self.last_error = message
        self.show_feedback(message)

    def show_feedback(self, message):
        if self.mode != "paused":
            self.status_caption.setText(message[:100])
            self.place_content()

    def toggle(self):
        if self.worker:
            if self.worker.stop_event.is_set():
                return
            if self.mode in ("speaking", "thinking") and not self.worker.paused.is_set():
                self.worker.interrupt(notice="已打断播报，请说。")
                return
            self.worker.pause()
        else:
            self.set_state("listening" if self.mode == "paused" else "paused")

    def animate(self):
        self.phase += 0.022
        self.energy *= 0.90
        if self.ripples:
            self.ripples = deque((r + 0.018 for r in self.ripples if r + 0.018 < 1.0), maxlen=4)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        center = QPointF(w / 2, self.control.y() + self.control.height() / 2)

        background = QRadialGradient(center, max(w, h) * 0.72)
        if self.dark_mode:
            background.setColorAt(0, QColor("#162c28"))
            background.setColorAt(1, QColor("#0c1816"))
        else:
            background.setColorAt(0, QColor("#fdfdf9"))
            background.setColorAt(1, QColor("#e8f2ed"))
        painter.fillRect(self.rect(), background)

        urgent_pulse = self.care_active_state.get("active") and self.care_active_state.get("priority") == "urgent" and self.care_active_state.get("state") == "waiting"
        if urgent_pulse:
            pale, color, dark = "#ffd8d6", "#d13b40", "#8e1c21"
        else:
            pale, color, dark, _ = self.STATES[self.mode]

        movement = self.mode in ("listening", "speaking", "thinking") or urgent_pulse
        pulse = math.sin(self.phase * 1.9) * 0.015 if movement else 0.0
        if self.mode == "speaking":
            pulse += math.sin(self.phase * 7.5) * 0.014
        radius = self.control.width() * (0.39 + pulse + self.energy * 0.032)
        if self.control.isDown():
            radius *= 0.94

        # Soft ambient halo
        halo = QRadialGradient(center, radius * 1.72)
        halo_color = QColor(pale)
        if self.dark_mode:
            halo_color = QColor(color)
            halo_color.setAlpha(70)
        halo.setColorAt(0, halo_color)
        halo.setColorAt(0.58, halo_color)
        halo.setColorAt(1, QColor(0, 0, 0, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(center, radius * 1.72, radius * 1.72)

        # Dynamic acoustic ripples
        for ripple in self.ripples:
            rc = QColor(color)
            rc.setAlpha(int((1.0 - ripple) * 95))
            painter.setPen(QPen(rc, 2.2 * (1.0 - ripple * 0.5)))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            rr = radius * (1.05 + ripple * 0.68)
            painter.drawEllipse(center, rr, rr)

        # Outer focus / thinking arc
        painter.setBrush(Qt.BrushStyle.NoBrush)
        line = QColor(color)
        line.setAlpha(135 if self.control.hasFocus() else 65)
        painter.setPen(QPen(line, 2.2 if self.control.hasFocus() else 1.2))
        painter.drawEllipse(center, radius * 1.22, radius * 1.22)
        if self.mode == "thinking":
            arc_color = QColor(color).lighter(115)
            arc_pen = QPen(arc_color, 4.0)
            arc_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(arc_pen)
            ring_rect = QRectF(center.x() - radius * 1.22, center.y() - radius * 1.22,
                               radius * 2.44, radius * 2.44)
            start_deg = int((-self.phase * 140) % 360) * 16
            painter.drawArc(ring_rect, start_deg, 95 * 16)

        # Organic morphing core sphere
        core = QRadialGradient(QPointF(center.x() - radius * 0.30, center.y() - radius * 0.38), radius * 1.55)
        core.setColorAt(0, QColor(color).lighter(132))
        core.setColorAt(0.55, QColor(color))
        core.setColorAt(1, QColor(dark))
        edge = QPainterPath()
        amp = 0.024 + self.energy * 0.026 if movement else 0.0
        for index in range(145):
            angle = index / 144 * math.tau
            drift = (amp * math.sin(angle * 3 + self.phase * 1.25)
                     + (amp * 0.42) * math.sin(angle * 5 - self.phase * 1.6)) if movement else 0.0
            distance = radius * (1.0 + drift)
            point = QPointF(center.x() + math.cos(angle) * distance, center.y() + math.sin(angle) * distance)
            edge.moveTo(point) if index == 0 else edge.lineTo(point)
        edge.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(core)
        painter.drawPath(edge)

        painter.translate(center)
        icon_scale = radius / 85
        painter.scale(icon_scale, icon_scale)
        self.draw_symbol(painter)

    def draw_symbol(self, painter):
        white = QColor("#ffffff")
        pen = QPen(white, 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self.mode == "listening":
            painter.drawRoundedRect(QRectF(-11, -29, 22, 39), 11, 11)
            painter.drawArc(QRectF(-21, -19, 42, 44), 180 * 16, 180 * 16)
            painter.drawLine(QPointF(0, 25), QPointF(0, 32))
            painter.drawLine(QPointF(-11, 33), QPointF(11, 33))
        elif self.mode == "paused":
            play = QPainterPath(QPointF(-13, -25))
            play.lineTo(QPointF(25, 0))
            play.lineTo(QPointF(-13, 25))
            play.closeSubpath()
            painter.setBrush(white)
            painter.drawPath(play)
        elif self.mode == "speaking":
            for index, base_h in enumerate((16, 36, 56, 36, 16)):
                x = (index - 2) * 12
                wave_h = base_h * (0.78 + 0.28 * math.sin(self.phase * 8.5 + index * 0.9))
                painter.drawLine(QPointF(x, -wave_h / 2), QPointF(x, wave_h / 2))
        elif self.mode == "thinking":
            painter.drawEllipse(QPointF(0, 0), 24, 24)
            painter.drawLine(QPointF(0, -13), QPointF(0, 0))
            painter.drawLine(QPointF(0, 0), QPointF(11, 7))
        elif self.mode == "connecting":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(white)
            for x in (-17, 0, 17):
                painter.drawEllipse(QPointF(x, 0), 4, 4)
        else:
            painter.drawLine(QPointF(0, -20), QPointF(0, 7))
            painter.setBrush(white)
            painter.drawEllipse(QPointF(0, 20), 2.2, 2.2)

    def closeEvent(self, event):
        self.clock_timer.stop()
        if self.worker:
            self.worker.stop()
            self.worker.wait(1500)
        self.timer.stop()
        event.accept()
