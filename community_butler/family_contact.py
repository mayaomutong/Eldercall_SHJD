from __future__ import annotations

import threading
from datetime import datetime
from html import escape
from uuid import uuid4

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTextBrowser, QVBoxLayout,
)


class FamilyContact(QObject):
    finished = Signal(str, object, str)

    def __init__(self, api, device_id, parent):
        super().__init__(parent)
        self.api = api
        self.device_id = device_id
        self.pending = set()
        self.finished.connect(self.release)

    def release(self, action, _data, _error):
        self.pending.discard(action)

    def request(self, action, value=None):
        if action in self.pending:
            return False
        self.pending.add(action)
        event_id = str(uuid4())

        def task():
            data, error = None, ""
            try:
                data = self.send(action, value, event_id)
            except (OSError, ValueError, RuntimeError) as failure:
                error = str(failure)
            except Exception:
                error = "联系后台失败，请稍后重试。"
            try:
                self.finished.emit(action, data, error)
            except RuntimeError:
                pass  # The terminal was closed while the request was in flight.

        threading.Thread(target=task, daemon=True, name="family-contact").start()
        return True

    def send(self, action, value, event_id):
        for attempt in range(2):
            current = self.api.call("POST", "/v1/care/session", timeout=4)
            if current["device_id"] != self.device_id:
                raise RuntimeError("家庭端身份不匹配")
            session = current["session_id"]
            payload = {"session_id": session, "event_id": event_id}
            try:
                if action == "call":
                    return self.api.call("POST", "/v1/care/request", {**payload, "priority": value}, timeout=4)
                if action == "cancel":
                    return self.api.call("POST", "/v1/care/cancel", payload, timeout=4)
                if action == "send":
                    return self.api.call("POST", "/v1/care/message", {**payload, "text": value}, timeout=4)
                path = f"/v1/care/history?session_id={session}&active_only={'true' if action == 'chat' else 'false'}"
                return self.api.call("GET", path, timeout=4)
            except RuntimeError as failure:
                if attempt or not str(failure).startswith("409"):
                    raise


class FamilyContactDialog(QDialog):
    """High-contrast, large-font household care conversation dialog."""

    def __init__(self, contact, *, history, parent):
        super().__init__(parent)
        self.contact = contact
        self.mode = "history" if history else "chat"
        self.setWindowTitle("联系记录" if history else "联系社区护工")
        self.resize(640, 520)
        self.setStyleSheet("""
            QDialog { background: #f6f8f5; font-family: 'Microsoft YaHei UI', 'Segoe UI'; }
            QLabel#careStatus { font-size: 18px; font-weight: 700; color: #163731; padding: 6px 2px; }
            QTextBrowser {
                background: #ffffff; border: 1px solid #d4e2dc; border-radius: 14px;
                padding: 12px; font-size: 17px;
            }
            QLineEdit {
                background: #ffffff; border: 1.5px solid #bdd2c9; border-radius: 12px;
                padding: 10px 14px; font-size: 17px; min-height: 28px;
            }
            QLineEdit:focus { border-color: #1a685b; }
            QPushButton {
                background: #ffffff; border: 1.5px solid #bdd2c9; border-radius: 12px;
                padding: 8px 18px; min-height: 48px; font-size: 16px; font-weight: 700; color: #163731;
            }
            QPushButton:hover { background: #ebf5f1; border-color: #1a685b; }
            QPushButton#primary { background: #1a685b; border-color: #1a685b; color: #ffffff; }
            QPushButton#primary:hover { background: #135046; }
            QPushButton#urgent { background: #c0353a; border-color: #c0353a; color: #ffffff; }
            QPushButton#urgent:hover { background: #a0282d; }
            QPushButton:disabled { background: #e8eeec; color: #7a8e88; border-color: #d7e2de; }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        self.status = QLabel("正在连接社区…")
        self.status.setObjectName("careStatus")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)

        self.transcript = QTextBrowser()
        self.transcript.setOpenLinks(False)
        self.transcript.setAccessibleName("联系记录")
        layout.addWidget(self.transcript, 1)

        self.active = False
        self._last_html = ""
        if not history:
            form = QHBoxLayout()
            form.setSpacing(10)
            self.input = QLineEdit()
            self.input.setMaxLength(160)
            self.input.setPlaceholderText("输入要发给护工的话，或直接开口说“告诉护工……”")
            self.input.setAccessibleName("发给社区的消息")
            self.input.returnPressed.connect(self.send)
            self.submit = QPushButton("发送")
            self.submit.setObjectName("primary")
            self.submit.clicked.connect(self.send)
            self.call = QPushButton("呼叫护工")
            self.call.setObjectName("primary")
            self.call.clicked.connect(lambda: self.contact.request("call", "normal"))
            self.urgent_call = QPushButton("紧急求助")
            self.urgent_call.setObjectName("urgent")
            self.urgent_call.clicked.connect(lambda: self.contact.request("call", "urgent"))
            form.addWidget(self.input, 1)
            form.addWidget(self.submit)
            form.addWidget(self.call)
            form.addWidget(self.urgent_call)
            layout.addLayout(form)
            self.set_controls()
        self.timer = QTimer(self, interval=2000)
        self.timer.timeout.connect(self.refresh)
        self.contact.finished.connect(self.receive)

    def set_controls(self):
        busy = "send" in self.contact.pending
        self.input.setEnabled(self.active and not busy)
        self.submit.setEnabled(self.active and not busy)
        self.call.setVisible(not self.active)
        self.urgent_call.setVisible(not self.active)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        if self.mode == "chat":
            self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def refresh(self):
        self.contact.request(self.mode)

    def send(self):
        value = self.input.text().strip()
        if self.active and value and self.contact.request("send", value):
            self.set_controls()

    def receive(self, action, data, error):
        if not self.isVisible():
            return
        if self.mode == "chat" and action in ("send", "call", "cancel"):
            if action == "send" and not error:
                self.input.clear()
            if error:
                self.status.setText(error)
            else:
                self.refresh()
            self.set_controls()
        if action != self.mode:
            return
        if error:
            self.status.setText(error)
            if self.mode == "chat":
                self.active = False
                self.set_controls()
            return
        self.active = data["active"]
        if self.mode == "history":
            self.status.setText("最近的护工联系记录" if data["messages"] else "暂无联系记录。")
        else:
            self.status.setText({
                "waiting": "已呼叫社区，正在等待护工接单…",
                "claimed": "护工已接单，正在为您跟进",
            }.get(data["state"], "当前没有进行中的呼叫，可随时点击下方按钮呼叫护工。"))
            self.set_controls()
        html = self._format_bubbles(data["messages"])
        if html != self._last_html:
            self._last_html = html
            scroll = self.transcript.verticalScrollBar()
            position = scroll.value()
            at_end = position >= scroll.maximum() - 4
            self.transcript.setHtml(html)
            scroll.setValue(scroll.maximum() if at_end else position)

    @staticmethod
    def _format_bubbles(messages):
        if not messages:
            return '<p style="color:#5a7069;font-size:16px;text-align:center;margin-top:40px;">暂无消息记录</p>'
        blocks = []
        for row in messages:
            stamp = datetime.fromtimestamp(row["created"]).strftime("%m-%d %H:%M")
            name = escape(row["name"])
            body = escape(row["text"]).replace("\n", "<br>")
            is_family = row.get("role") == "family"
            align = "right" if is_family else "left"
            bg = "#e2f2ec" if is_family else "#f4f6f8"
            border = "#b7dfd0" if is_family else "#dce4ea"
            blocks.append(
                f'<div align="{align}" style="margin:8px 0;">'
                f'<p style="margin:2px 4px;color:#556f68;font-size:13px;">{name} · {stamp}</p>'
                f'<table cellspacing="0" cellpadding="10" style="background:{bg};border:1px solid {border};border-radius:10px;">'
                f'<tr><td style="color:#132b27;font-size:17px;">{body}</td></tr></table>'
                f'</div>'
            )
        return "".join(blocks)
