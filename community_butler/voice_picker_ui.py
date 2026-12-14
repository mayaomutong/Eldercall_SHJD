"""Personalized Voice Preset Selector & Authorized Family Voice Cloning Studio (Native PySide6)."""
from __future__ import annotations

import base64
import io
import threading
import time
import wave

import numpy as np
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton, QScrollArea,
    QVBoxLayout, QWidget,
)

from .calendar_ui import prompt_guardian_pin
from .speech import wav_bytes
from .voice_cloning import VOICE_PRESETS
from .voice_widgets import VoiceLevelMeter


class VoicePickerDialog(QDialog):
    """Lets seniors pick free Chinese preset voices or record consented family voice clones."""

    def __init__(self, api, play_fn=None, *, is_household: bool = True, parent=None):
        super().__init__(parent)
        self.api = api
        self.play_fn = play_fn
        self.is_household = is_household
        self.active_ref = "preset:xiaoliu_warm"
        self.active_id = None
        self.family_profiles: list[dict] = []
        self.clone_configured = False

        self.setWindowTitle("个性化音色选择与家属声音克隆")
        self.resize(660, 580)
        self.setStyleSheet("""
            QDialog { background:#f6f9f7; font-family:'Microsoft YaHei UI','Segoe UI'; }
            QLabel#h1 { font-size:21px; font-weight:700; color:#132f2a; }
            QLabel#h2 { font-size:15px; font-weight:700; color:#1c473e; }
            QLabel#sub { font-size:13px; color:#526b64; }
            QFrame#voiceCard { background:#ffffff; border:1.5px solid #d4e3dd; border-radius:14px; }
            QFrame#voiceCardActive { background:#e8f6f0; border:2px solid #1a685b; border-radius:14px; }
            QPushButton { background:#ffffff; border:1px solid #c2d7cf; border-radius:10px;
                          padding:6px 14px; min-height:36px; font-size:14px; font-weight:600; color:#173832; }
            QPushButton:hover { background:#ebf5f1; border-color:#1a685b; }
            QPushButton#primary { background:#1a685b; border-color:#1a685b; color:#ffffff; }
            QPushButton#primary:hover { background:#145247; }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        head = QHBoxLayout()
        title = QLabel("🎙 选择小刘的声音")
        title.setObjectName("h1")
        head.addWidget(title)
        head.addStretch()
        self.clone_status = QLabel("免费本地预设人声已就绪")
        self.clone_status.setObjectName("sub")
        head.addWidget(self.clone_status)
        layout.addLayout(head)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: 0; }")
        self.body = QWidget()
        self.body.setObjectName("voiceBody")
        self.body.setStyleSheet("QWidget#voiceBody { background: transparent; }")
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setSpacing(10)
        scroll.setWidget(self.body)
        layout.addWidget(scroll, 1)

        footer = QHBoxLayout()
        enroll_btn = QPushButton("+ 录制家属授权音色（用于声音克隆）")
        enroll_btn.setObjectName("primary")
        enroll_btn.clicked.connect(self.open_enroll_wizard)
        close_btn = QPushButton("完成")
        close_btn.clicked.connect(self.accept)
        footer.addWidget(enroll_btn)
        footer.addStretch()
        footer.addWidget(close_btn)
        layout.addLayout(footer)
        self.refresh()

    def refresh(self):
        if self.api:
            try:
                path = "/v1/voices" if self.is_household else "/coordination/voices"
                data = self.api.call("GET", path, timeout=5)
                active = data.get("active") or {}
                self.active_ref = active.get("speaker_ref") or "preset:xiaoliu_warm"
                self.active_id = active.get("id")
                self.family_profiles = [p for p in data.get("profiles", []) if p.get("provider") != "preset"]
                self.clone_configured = bool(data.get("clone_configured"))
            except Exception:
                pass
        self.clone_status.setText(
            "克隆引擎已连接 · 支持定制音色" if self.clone_configured else "当前为免费离线多预设模式（未接克隆服务时自动兜底）"
        )
        self._render()

    def _render(self):
        while self.body_layout.count():
            w = self.body_layout.takeAt(0).widget()
            if w:
                w.deleteLater()

        sec1 = QLabel("免费中文人声预设（本地离线即用，可随时切换）")
        sec1.setObjectName("h2")
        self.body_layout.addWidget(sec1)
        for preset in VOICE_PRESETS:
            is_active = self.active_ref == preset.ref
            card = QFrame()
            card.setObjectName("voiceCardActive" if is_active else "voiceCard")
            row = QHBoxLayout(card)
            row.setContentsMargins(14, 10, 14, 10)
            info = QVBoxLayout()
            info.setSpacing(2)
            top = QHBoxLayout()
            nm = QLabel(preset.name)
            nm.setStyleSheet("font-size:16px;font-weight:700;color:#122e29;border:0;")
            tag = QLabel(preset.tag)
            tag.setStyleSheet("background:#e3f3ec;color:#146850;border:0;border-radius:6px;padding:2px 7px;font-size:11px;font-weight:700;")
            top.addWidget(nm)
            top.addWidget(tag)
            top.addStretch()
            info.addLayout(top)
            desc = QLabel(preset.description)
            desc.setObjectName("sub")
            desc.setStyleSheet("border:0;")
            info.addWidget(desc)
            row.addLayout(info, 1)

            prev_btn = QPushButton("🔊 试听")
            prev_btn.clicked.connect(lambda checked=False, ref=preset.ref: self.preview_voice(preset_ref=ref))
            row.addWidget(prev_btn)
            if self.is_household:
                use_btn = QPushButton("当前使用中" if is_active else "选用此音色")
                use_btn.setEnabled(not is_active)
                if not is_active:
                    use_btn.setObjectName("primary")
                use_btn.clicked.connect(lambda checked=False, ref=preset.ref: self.select_voice(preset_ref=ref))
                row.addWidget(use_btn)
            self.body_layout.addWidget(card)

        sec2 = QLabel("已授权的家属定制音色")
        sec2.setObjectName("h2")
        self.body_layout.addWidget(sec2)
        if not self.family_profiles:
            tip = QLabel("暂未录制家属授权声音。点击下方“+ 录制家属授权音色”，取得本人同意后录 10 秒即可建立专属音色（未接云端/GPU克隆服务时会自动采用温暖预设兜底）。")
            tip.setObjectName("sub")
            tip.setWordWrap(True)
            self.body_layout.addWidget(tip)
        for prof in self.family_profiles:
            is_active = self.active_id == prof["id"]
            card = QFrame()
            card.setObjectName("voiceCardActive" if is_active else "voiceCard")
            row = QHBoxLayout(card)
            row.setContentsMargins(14, 10, 14, 10)
            info = QVBoxLayout()
            nm = QLabel(f"{prof['name']}（{prof.get('relation', '家属')}）")
            nm.setStyleSheet("font-size:16px;font-weight:700;color:#122e29;border:0;")
            sub = QLabel("已取得本人授权 · " + ("克隆服务就绪" if self.clone_configured else "已存授权样本，当前以柔和预设兜底"))
            sub.setObjectName("sub")
            sub.setStyleSheet("border:0;")
            info.addWidget(nm)
            info.addWidget(sub)
            row.addLayout(info, 1)
            prev_btn = QPushButton("🔊 试听")
            prev_btn.clicked.connect(lambda checked=False, pid=prof["id"]: self.preview_voice(profile_id=pid))
            row.addWidget(prev_btn)
            if self.is_household:
                use_btn = QPushButton("当前使用中" if is_active else "选用")
                use_btn.setEnabled(not is_active)
                if not is_active:
                    use_btn.setObjectName("primary")
                use_btn.clicked.connect(lambda checked=False, pid=prof["id"]: self.select_voice(profile_id=pid))
                row.addWidget(use_btn)
            self.body_layout.addWidget(card)
        self.body_layout.addStretch()

    def preview_voice(self, *, preset_ref=None, profile_id=None):
        if not self.api:
            return
        try:
            res = self.api.call("POST", "/v1/voices/preview", {
                "preset_ref": preset_ref, "profile_id": profile_id,
                "text": "你好，我是你的社区陪伴助手，很高兴陪你聊天。",
            }, timeout=15)
            audio_b64 = res.get("audio_b64", "")
            if audio_b64:
                if self.play_fn:
                    self.play_fn(audio_b64)
                else:
                    self._play_local(audio_b64)
        except Exception as err:
            QMessageBox.warning(self, "试听失败", str(err))

    @staticmethod
    def _play_local(audio_b64: str):
        try:
            import sounddevice as sd
            with wave.open(io.BytesIO(base64.b64decode(audio_b64))) as src:
                rate = src.getframerate()
                audio = np.frombuffer(src.readframes(src.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
            sd.play(audio, rate)
        except Exception:
            pass

    def select_voice(self, *, preset_ref=None, profile_id=None):
        if not self.api:
            return
        try:
            self.api.call("POST", "/v1/voices/select", {"preset_ref": preset_ref, "profile_id": profile_id}, timeout=5)
            self.refresh()
        except Exception as err:
            QMessageBox.warning(self, "切换失败", str(err))

    def open_enroll_wizard(self):
        if not self.api:
            return
        pin = prompt_guardian_pin(self) if self.is_household else None
        if self.is_household and not pin:
            return
        try:
            import sounddevice as sd
        except (ImportError, OSError):
            QMessageBox.warning(self, "麦克风不可用", "当前环境无法访问麦克风。")
            return

        dlg = QDialog(self)
        dlg.setWindowTitle("录制家属授权声音样本（10 秒）")
        dlg.resize(520, 340)
        form = QFormLayout(dlg)
        name_edit = QLineEdit()
        name_edit.setPlaceholderText("例如：女儿小敏 / 孙子小宇")
        rel_box = QComboBox()
        rel_box.addItems(["女儿", "儿子", "孙女", "孙子", "老伴", "社区护理"])
        consent_cb = QCheckBox("我已明确知情并本人授权录制此声音用于家中老人语音陪伴与提醒")
        prompt_lbl = QLabel("请自然朗读：“妈，记得按时吃药，多喝温水，天气凉了出门多加件衣服，有事随时叫小刘联系护工。”")
        prompt_lbl.setWordWrap(True)
        prompt_lbl.setStyleSheet("font-size:15px;font-weight:700;color:#143831;padding:6px;background:#eef6f3;border-radius:8px;")
        meter = VoiceLevelMeter()
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setTextVisible(False)
        bar.setFixedHeight(8)
        form.addRow("音色名称", name_edit)
        form.addRow("亲属关系", rel_box)
        form.addRow(consent_cb)
        form.addRow(prompt_lbl)
        form.addRow(meter)
        form.addRow(bar)

        btns = QHBoxLayout()
        rec_btn = QPushButton("开始录制 10 秒")
        rec_btn.setObjectName("primary")
        cancel_btn = QPushButton("关闭")
        cancel_btn.clicked.connect(dlg.reject)
        btns.addStretch()
        btns.addWidget(cancel_btn)
        btns.addWidget(rec_btn)
        form.addRow(btns)

        def start_rec():
            if not name_edit.text().strip():
                QMessageBox.warning(dlg, "提示", "请填写音色名称。")
                return
            if not consent_cb.isChecked():
                QMessageBox.warning(dlg, "授权要求", "必须先勾选声音本人的明确授权确认。")
                return
            rec_btn.setEnabled(False)
            chunks = []
            rms_holder = [0.0]
            start_ts = time.monotonic()

            def _cb(indata, frames, _t, _s):
                mono = indata[:, 0].copy()
                rms_holder[0] = float(np.sqrt(np.mean(mono * mono))) if len(mono) else 0.0
                chunks.append(mono)

            stream = sd.InputStream(samplerate=16000, channels=1, dtype="float32", blocksize=1600, callback=_cb)
            stream.start()
            timer = QTimer(dlg)

            def tick():
                elapsed = time.monotonic() - start_ts
                meter.push_level(rms_holder[0])
                bar.setValue(min(100, int(elapsed * 10)))
                if elapsed >= 10.0:
                    timer.stop()
                    stream.stop()
                    stream.close()
                    audio = np.concatenate(chunks)[:10 * 16000] if chunks else np.zeros(16000 * 3, dtype=np.float32)
                    payload = {
                        "name": name_edit.text().strip(),
                        "relation": rel_box.currentText(),
                        "audio_b64": base64.b64encode(wav_bytes(audio)).decode("ascii"),
                        "consent_confirmed": True,
                        "provider": "cosyvoice_local",
                        "guardian_pin": pin,
                    }
                    try:
                        ep = "/v1/voices/enroll-family" if self.is_household else "/coordination/voices/enroll-family"
                        self.api.call("POST", ep, payload, timeout=15)
                        dlg.accept()
                        self.refresh()
                    except Exception as err:
                        QMessageBox.warning(dlg, "保存失败", str(err))
                        rec_btn.setEnabled(True)

            timer.timeout.connect(tick)
            timer.start(80)

        rec_btn.clicked.connect(start_rec)
        dlg.exec()
