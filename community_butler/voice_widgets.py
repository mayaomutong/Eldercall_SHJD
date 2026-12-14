"""Native PySide6 audio & latency visualization widgets (no web/WebView)."""
from __future__ import annotations

from collections import deque

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget


class VoiceLevelMeter(QWidget):
    """Real-time rolling microphone level bars used during voiceprint enrollment."""

    def __init__(self, bars: int = 28):
        super().__init__()
        self.samples: deque[float] = deque([0.0] * bars, maxlen=bars)
        self.setFixedHeight(52)
        self.setAccessibleName("麦克风实时音量波形")

    def push_level(self, rms: float):
        level = max(0.0, min(1.0, float(rms) * 14.0))
        self.samples.append(level)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect()
        painter.setPen(QPen(QColor("#d4e2dc"), 1))
        painter.setBrush(QColor("#f5faf8"))
        painter.drawRoundedRect(QRectF(0.5, 0.5, rect.width() - 1, rect.height() - 1), 10, 10)

        n = len(self.samples)
        if not n:
            return
        pad_x = 12
        usable_w = max(20, rect.width() - pad_x * 2)
        step = usable_w / n
        bar_w = max(3.0, step * 0.58)
        mid_y = rect.height() / 2
        max_h = rect.height() - 16
        painter.setPen(Qt.PenStyle.NoPen)
        for i, val in enumerate(self.samples):
            bh = max(4.0, val * max_h)
            x = pad_x + i * step + (step - bar_w) / 2
            color = "#c53439" if val > 0.85 else "#1a7a62" if val > 0.14 else "#b3cac2"
            painter.setBrush(QColor(color))
            painter.drawRoundedRect(QRectF(x, mid_y - bh / 2, bar_w, bh), bar_w / 2, bar_w / 2)


class LatencyWaterfallChart(QWidget):
    """Stacked stage-latency bar chart for recent household voice turns."""

    def __init__(self):
        super().__init__()
        self.turns: list[dict] = []
        self.setMinimumHeight(104)
        self.setAccessibleName("语音链路各阶段耗时分布")

    def set_turns(self, turns: list[dict]):
        self.turns = list(turns[-6:]) if turns else []
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        if not self.turns:
            painter.setPen(QColor("#5b746d"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                             "家庭端开始对话后，这里将实时显示各阶段处理耗时（ASR/声纹 · 对话 · 语音合成）")
            return
        max_total = max(max(t.get("total_ms", 100), 300) for t in self.turns)
        row_h = min(24, max(18, (h - 6) // len(self.turns)))
        font = painter.font()
        font.setPixelSize(11)
        painter.setFont(font)
        label_w = 88
        tail_w = 64
        bar_max_w = max(40, w - label_w - tail_w - 14)

        for idx, turn in enumerate(reversed(self.turns)):
            y = 3 + idx * row_h
            device = (turn.get("device") or "家庭端")[:8]
            painter.setPen(QColor("#203b34"))
            painter.drawText(QRectF(0, y, label_w - 6, row_h),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, device)

            bar_y = y + (row_h - 10) / 2
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#eaf1ee"))
            painter.drawRoundedRect(QRectF(label_w, bar_y, bar_max_w, 10), 4, 4)

            x = float(label_w)
            for key, color in (("analyze_ms", "#1b7c68"), ("dialogue_ms", "#2d6cb5"), ("tts_ms", "#cf7b31")):
                val = max(0.0, float(turn.get(key, 0.0)))
                if val <= 0:
                    continue
                seg_w = max(2.0, bar_max_w * val / max_total)
                painter.setBrush(QColor(color))
                painter.drawRoundedRect(QRectF(x, bar_y, min(seg_w, label_w + bar_max_w - x), 10), 3, 3)
                x += seg_w

            total_ms = int(round(turn.get("total_ms", 0)))
            painter.setPen(QColor("#2d4a43"))
            painter.drawText(QRectF(w - tail_w, y, tail_w, row_h),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, f"{total_ms} ms")


class VoiceMetricsCard(QFrame):
    """Operations panel card showing live model readiness pills & voice latency waterfall."""

    def __init__(self):
        super().__init__()
        self.setObjectName("card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel("语音链路监控与延迟")
        title.setObjectName("section")
        title.setTextFormat(Qt.TextFormat.PlainText)
        head.addWidget(title)
        head.addStretch()
        self.summary = QLabel("等待连接后台…")
        self.summary.setObjectName("subtle")
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        head.addWidget(self.summary)
        layout.addLayout(head)

        pills_row = QHBoxLayout()
        pills_row.setSpacing(6)
        self.badges: dict[str, QLabel] = {}
        for key, name in (
            ("asr", "语音识别"),
            ("speaker", "声纹模型"),
            ("diarization", "讲话分离"),
            ("tts", "语音合成"),
            ("vad", "Silero VAD"),
            ("denoiser", "GTCRN 降噪"),
        ):
            badge = QLabel(f"{name} · 待检")
            badge.setTextFormat(Qt.TextFormat.PlainText)
            badge.setObjectName("badgePending")
            pills_row.addWidget(badge)
            self.badges[key] = badge
        pills_row.addStretch()
        layout.addLayout(pills_row)

        legend = QHBoxLayout()
        legend.setSpacing(12)
        for text_name, color in (("识别与声纹", "#1b7c68"), ("意图与对话", "#2d6cb5"), ("语音合成", "#cf7b31")):
            dot = QFrame()
            dot.setFixedSize(8, 8)
            dot.setStyleSheet(f"background:{color};border-radius:4px;")
            legend.addWidget(dot)
            lbl = QLabel(text_name)
            lbl.setObjectName("subtle")
            lbl.setTextFormat(Qt.TextFormat.PlainText)
            legend.addWidget(lbl)
        legend.addStretch()
        layout.addLayout(legend)

        self.chart = LatencyWaterfallChart()
        layout.addWidget(self.chart)

    def update_metrics(self, data: dict):
        models = {**data.get("models", {}), **data.get("frontend_models", {})}
        labels = {
            "asr": "语音识别", "speaker": "声纹模型", "diarization": "讲话分离",
            "tts": "语音合成", "vad": "Silero VAD", "denoiser": "GTCRN 降噪",
        }
        for key, badge in self.badges.items():
            ready = bool(models.get(key))
            if key in ("vad", "denoiser") and not ready:
                badge.setText(f"{labels[key]} · 自适应兜底")
                badge.setObjectName("badgePending")
            elif ready:
                badge.setText(f"{labels[key]} · 就绪")
                badge.setObjectName("badgeReady")
            else:
                badge.setText(f"{labels[key]} · 缺失")
                badge.setObjectName("badgePending")
            badge.style().unpolish(badge)
            badge.style().polish(badge)
        turns = data.get("turns", [])
        self.chart.set_turns(turns)
        if turns:
            avg_ms = round(sum(t.get("total_ms", 0) for t in turns) / len(turns))
            self.summary.setText(f"近 {len(turns)} 轮平均响应 {avg_ms} ms")
        else:
            self.summary.setText("后台已连接 · 暂无近期语音轮次")

    def reset(self):
        self.summary.setText("等待连接后台…")
        self.chart.set_turns([])
