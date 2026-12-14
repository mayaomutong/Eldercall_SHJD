from __future__ import annotations

from datetime import datetime
from html import escape

from PySide6.QtCore import QSize, Qt, QSignalBlocker, QTimer
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QPushButton, QSplitter, QStyledItemDelegate,
    QStyle, QTextBrowser, QVBoxLayout, QWidget,
)

from .call_priority import PRIORITY_LABELS, STATE_LABELS, rank_calls
from .workbench_views import panel, text_label

QUICK_REPLIES = (
    ("马上过去", "收到，我马上过去看您。"),
    ("请坐好别动", "请先坐好别动，五分钟内上门。"),
    ("询问不适", "请问哪里不舒服？我马上联系您。"),
    ("已安排好", "已为您安排好，请放心。"),
)


class CallStripe(QStyledItemDelegate):
    def paint(self, painter, option, index):
        payload = index.data(Qt.ItemDataRole.UserRole)
        if payload is None:
            return super().paint(painter, option, index)
        title, status, color, attention = payload
        rect = option.rect.adjusted(2, 2, -2, -2)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        background = "#dff1ea" if selected else "#eff7f3" if hovered else "#fff4f2" if attention else "#ffffff"
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor("#a8d6c5") if selected else QColor("#f2cdc9") if attention else Qt.PenStyle.NoPen)
        painter.setBrush(QColor(background))
        painter.drawRoundedRect(rect, 8, 8)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawRoundedRect(rect.left() + 8, rect.top() + 10, 4, rect.height() - 20, 2, 2)
        font = QFont(option.font)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor("#163731"))
        title_box = rect.adjusted(20, 6, -9, -(rect.height() // 2))
        self.draw_line(painter, title_box, title)
        painter.setFont(option.font)
        painter.setPen(QColor(color if attention else "#4e6861"))
        self.draw_line(painter, rect.adjusted(20, rect.height() // 2, -9, -6), status)
        painter.restore()

    @staticmethod
    def draw_line(painter, rect, value):
        text = painter.fontMetrics().elidedText(value, Qt.TextElideMode.ElideRight, rect.width())
        painter.drawText(rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)


class CarePanel(QWidget):
    def __init__(self, workbench, role):
        super().__init__()
        self.host = workbench
        self.role = role
        self.cases = []
        self.all_ranked = []
        self.carers = []
        self.unseen = set()
        self.busy = False
        self.acting = False
        self.running_api = None
        self.selected = None
        self.filter_state = "all"
        self.displayed_messages = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(12)

        # Left column: queue filters, search, and call list
        queue_panel, queue_body = panel()
        queue_heading = QHBoxLayout()
        queue_heading.addWidget(text_label("呼叫队列", "workspaceHeading"))
        queue_heading.addStretch()
        queue_body.addLayout(queue_heading)
        self.metrics = text_label("", "subtle")
        self.metrics.setWordWrap(True)
        queue_body.addWidget(self.metrics)

        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("搜索户名或地址")
        self.search_box.setAccessibleName("搜索呼叫队列")
        self.search_box.setClearButtonEnabled(True)
        self.search_box.textChanged.connect(self._render_queue)
        queue_body.addWidget(self.search_box)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(5)
        self.filter_group = QButtonGroup(self)
        for key, label_text in (("all", "全部"), ("waiting", "待接单"), ("claimed", "跟进中"), ("closed", "已结束")):
            pill = QPushButton(label_text)
            pill.setObjectName("filterPill")
            pill.setCheckable(True)
            pill.setChecked(key == "all")
            pill.setCursor(Qt.CursorShape.PointingHandCursor)
            pill.clicked.connect(lambda checked=False, state=key: self.set_filter(state))
            self.filter_group.addButton(pill)
            filter_row.addWidget(pill)
        filter_row.addStretch()
        queue_body.addLayout(filter_row)

        self.queue = QListWidget()
        self.queue.setObjectName("careQueue")
        self.queue.setSpacing(3)
        self.queue.setMouseTracking(True)
        self.queue.setItemDelegate(CallStripe(self.queue))
        self.queue.setAccessibleName("家庭呼叫列表")
        self.queue.currentRowChanged.connect(self.select)
        queue_body.addWidget(self.queue, 1)
        split.addWidget(queue_panel)

        # Right column: detail header, inline resident context card, bubbles, quick replies, composer
        right, detail = panel()
        title_row = QHBoxLayout()
        self.title = QLabel("请选择一个家庭呼叫")
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setObjectName("workspaceHeading")
        self.title.setWordWrap(True)
        title_row.addWidget(self.title, 1)
        title_row.addWidget(text_label("优先级", "subtle"))
        self.priority = QComboBox()
        self.priority.setAccessibleName("呼叫优先级")
        for key, name in PRIORITY_LABELS.items():
            self.priority.addItem(name, key)
        self.priority.activated.connect(lambda _: self.act("priority"))
        title_row.addWidget(self.priority)
        detail.addLayout(title_row)

        self.case_meta = text_label("", "subtle")
        self.case_meta.setWordWrap(True)
        detail.addWidget(self.case_meta)

        # Inline elderly resident profile card (saves care staff from switching tabs during emergencies)
        self.resident_card = QFrame()
        self.resident_card.setObjectName("residentCard")
        res_layout = QVBoxLayout(self.resident_card)
        res_layout.setContentsMargins(12, 8, 12, 8)
        res_layout.setSpacing(3)
        self.resident_title = text_label("本户老人档案", "subtle")
        self.resident_title.setStyleSheet("font-size:12px;font-weight:700;color:#1a5a4e;")
        self.resident_summary = QLabel("")
        self.resident_summary.setTextFormat(Qt.TextFormat.PlainText)
        self.resident_summary.setWordWrap(True)
        self.resident_summary.setStyleSheet("font-size:13px;color:#27443d;")
        res_layout.addWidget(self.resident_title)
        res_layout.addWidget(self.resident_summary)
        self.resident_card.hide()
        detail.addWidget(self.resident_card)

        self.history = QTextBrowser()
        self.history.setObjectName("careConversation")
        self.history.setOpenLinks(False)
        self.history.setAccessibleName("消息记录")
        detail.addWidget(self.history, 1)

        # Quick caregiver reply chips
        self.quick_row = QWidget()
        quick_layout = QHBoxLayout(self.quick_row)
        quick_layout.setContentsMargins(0, 2, 0, 2)
        quick_layout.setSpacing(6)
        self.quick_buttons = []
        for label_text, full_phrase in QUICK_REPLIES:
            chip = QPushButton(label_text)
            chip.setObjectName("quickChip")
            chip.setToolTip("点击立即发送：" + full_phrase)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda checked=False, text=full_phrase: self.send_quick(text))
            quick_layout.addWidget(chip)
            self.quick_buttons.append(chip)
        quick_layout.addStretch()
        detail.addWidget(self.quick_row)

        self.message = QLineEdit()
        self.message.setMaxLength(70)
        self.message.setPlaceholderText("回复家庭端，小刘会立刻大声朗读这条消息")
        self.message.returnPressed.connect(lambda: self.act("message"))
        buttons = QHBoxLayout()
        buttons.addWidget(self.message, 1)
        self.claim = QPushButton("接单")
        self.claim.setObjectName("primary")
        self.claim.setCursor(Qt.CursorShape.PointingHandCursor)
        self.claim.clicked.connect(lambda: self.act("claim"))
        if role == "care":
            buttons.addWidget(self.claim)
        self.send = QPushButton("发送")
        self.send.setObjectName("primary")
        self.send.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send.clicked.connect(lambda: self.act("message"))
        buttons.addWidget(self.send)
        self.finish = QPushButton("结束联系")
        self.finish.setCursor(Qt.CursorShape.PointingHandCursor)
        self.finish.clicked.connect(lambda: self.act("close"))
        buttons.addWidget(self.finish)
        detail.addLayout(buttons)

        split.addWidget(right)
        split.setSizes([305, 580])
        split.setStretchFactor(1, 1)
        layout.addWidget(split, 1)

        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.refresh)
        self.select(-1)

    def set_filter(self, state: str):
        self.filter_state = state
        self._render_queue()

    def send_quick(self, text: str):
        if self.message.isEnabled() and not self.acting:
            self.message.setText(text)
            self.act("message")

    def start(self):
        self.running_api = self.host.api
        self.timer.start()
        self.refresh()

    def stop(self):
        self.timer.stop()
        self.running_api = None
        self.busy = False
        self.acting = False
        self.cases.clear()
        self.all_ranked.clear()
        self.carers.clear()
        self.unseen.clear()
        self.queue.clear()
        self.search_box.clear()
        self.select(-1)
        self.message.clear()

    def refresh(self):
        api = self.running_api
        if not api or self.busy:
            return
        self.busy = True

        def failed(error):
            if self.running_api is not api:
                return
            self.busy = False
            self.metrics.setText("连接中断，正在重试")
            self.host.desk_overview.set_stale()
            if self.role == "community":
                self.host.community_overview.set_stale()
            if self.role == "community" and self.host.tabs.currentWidget() is not self:
                self.host.status.setText("连接中断，正在重试。图表为上次收到的数据。")
            if error.startswith(("401", "403")):
                self.host.logout()
                self.host.connection_status.setText("设备授权无效或已撤销，请导入新的设备登记。")

        def success(snapshot):
            if self.running_api is not api:
                return
            self.busy = False
            self.show_snapshot(snapshot)
            if self.host.status.text().startswith("连接中断，正在重试。"):
                self.host.status.setText("已恢复连接。")

        self.host.run_job(lambda: api.call("GET", "/coordination/overview", timeout=4), success,
                          label="", on_error=failed)

    def show_snapshot(self, snapshot):
        counts = snapshot["summary"]
        ranked = rank_calls(snapshot["cases"], snapshot["observed_at"])
        self.all_ranked = ranked
        all_cases = [item.case for item in ranked]
        following = counts["active"] if self.role == "community" else sum(case["state"] == "claimed" for case in all_cases)
        self.metrics.setText(f"待接单 {counts['waiting']}   ·   跟进中 {following}")
        self.host.desk_overview.set_snapshot(snapshot, ranked)
        urgent = {item.case["id"] for item in ranked if item.pinned}
        if urgent - self.unseen:
            QApplication.beep()
        self.unseen = urgent
        if self.role == "community":
            self.carers = snapshot["carers"]
            self.host.show_carers(self.carers)
            self.host.show_families(snapshot["families"], snapshot.get("observed_at"))
            self.host.community_overview.set_snapshot(snapshot)
        self._render_queue()

    def _render_queue(self, _text=""):
        query = self.search_box.text().strip().casefold()
        filtered = [
            item for item in self.all_ranked
            if (self.filter_state == "all" or item.case["state"] == self.filter_state)
            and (not query or query in f"{item.case['name']} {item.case.get('location', '')}".casefold())
        ]
        cases = [item.case for item in filtered]
        selected = self.selected
        ids_changed = [case["id"] for case in cases] != [case["id"] for case in self.cases]
        self.cases = cases
        with QSignalBlocker(self.queue):
            if ids_changed:
                self.queue.clear()
            for position, item_state in enumerate(filtered):
                case = item_state.case
                item = self.queue.item(position)
                if item is None:
                    item = QListWidgetItem()
                    self.queue.addItem(item)
                details = f"{case['name']} · {case['location']}\n{item_state.subtitle}"
                if item.text() != details:
                    item.setText(details)
                item.setData(Qt.ItemDataRole.UserRole,
                             (case["name"], item_state.subtitle, item_state.accent, item_state.pinned))
                item.setSizeHint(QSize(0, 58))
            index = next((i for i, case in enumerate(cases) if case["id"] == selected), 0 if cases else -1)
            self.queue.setCurrentRow(index)
        self.select(index)

    def focus_case(self, key):
        self.host.tabs.setCurrentWidget(self)
        if key and not any(case["id"] == key for case in self.cases):
            # Clear filters if target case is hidden by current filter pill.
            self.filter_state = "all"
            self.search_box.clear()
            for btn in self.filter_group.buttons():
                btn.setChecked(btn.text() == "全部")
            self._render_queue()
        for index, case in enumerate(self.cases):
            if case["id"] == key:
                self.queue.setCurrentRow(index)
                break

    def select(self, index):
        case = self.cases[index] if 0 <= index < len(self.cases) else None
        key = case and case["id"]
        if key != self.selected:
            self.selected = key
            self.message.clear()
        active = bool(case and case["state"] != "closed")
        writable = active and (self.role == "community" or case["state"] == "claimed")
        self.claim.setEnabled(active and case["state"] == "waiting" and not self.acting)
        self.priority.setEnabled(writable and not self.acting)
        with QSignalBlocker(self.priority):
            self.priority.setCurrentIndex(self.priority.findData(case.get("priority", "normal")) if case else -1)
        for widget in (self.message, self.send, self.finish, *self.quick_buttons):
            widget.setEnabled(writable and not self.acting)
        self.quick_row.setVisible(writable)
        if not case:
            self.title.setText("暂无家庭呼叫")
            self.case_meta.clear()
            self.resident_card.hide()
            self.history.clear()
            self.displayed_messages = None
            return
        self.title.setText(case["name"])
        self.case_meta.setText("  ·  ".join(filter(None, (case["location"], STATE_LABELS[case["state"]], case["assignee_name"]))))

        residents = case.get("residents") or []
        if residents:
            from .calendar_ui import TAG_GROUPS
            lines = []
            for res in residents[:3]:
                voice_tag = f"声纹{res['voice_count']}段" if res.get("voice_count") else "未录声纹"
                prof = (res.get("profile") or "").replace("\n", " ").strip()[:55]
                tags = res.get("tags") or []
                tag_str = " ".join(f"[{TAG_GROUPS.get(t['tag_group'], ('标签', '', ''))[0]}:{t['label']}]" for t in tags[:4])
                line = f"{res['name']}（{voice_tag}）"
                if tag_str:
                    line += f"  {tag_str}"
                if prof:
                    line += f" · {prof}"
                lines.append(line)
            self.resident_summary.setText("\n".join(lines))
            self.resident_card.show()
        else:
            self.resident_card.hide()

        current = (key, case["messages"])
        if current != self.displayed_messages:
            scroll = self.history.verticalScrollBar()
            pinned = not self.displayed_messages or self.displayed_messages[0] != key or scroll.value() == scroll.maximum()
            position = scroll.value()
            self.history.setHtml(self.message_blocks(case["messages"]))
            self.displayed_messages = current
            scroll.setValue(scroll.maximum() if pinned else position)

    @staticmethod
    def message_blocks(messages):
        if not messages:
            return '<p style="color:#596f66;text-align:center;margin-top:28px;">暂无消息</p>'
        blocks = []
        for message in messages:
            stamp = datetime.fromtimestamp(message["created"]).strftime("%m-%d %H:%M")
            name = escape(message["name"])
            body = escape(message["text"]).replace("\n", "<br>")
            role = message.get("role")
            is_system = (role != "family" and (body.endswith("已接单。") or body == "这次社区联系已结束。"))
            if is_system:
                blocks.append(
                    f'<div align="center" style="margin:10px 0;">'
                    f'<span style="background:#e2ece8;color:#3d5b54;font-size:12px;padding:3px 10px;">'
                    f'{body} · {stamp}</span></div>'
                )
                continue
            staff = role != "family"
            align = "right" if staff else "left"
            fill = "#dff1ea" if staff else "#ffffff"
            border = "#b8ddd0" if staff else "#dce6e2"
            blocks.append(
                f'<div align="{align}" style="margin:7px 2px;">'
                f'<p style="margin:2px 4px;color:#516c64;font-size:12px;">{name} &nbsp; {stamp}</p>'
                f'<table cellspacing="0" cellpadding="9" style="background:{fill};border:1px solid {border};border-radius:8px;">'
                f'<tr><td style="color:#18332d;font-size:14px;">{body}</td></tr></table>'
                f'</div>'
            )
        return "".join(blocks)

    def act(self, action):
        api, case = self.running_api, self.selected
        if not api or not case or self.acting:
            return
        text = self.message.text().strip() if action == "message" else ""
        if action == "message" and not text:
            return

        payload = {"action": action, "text": text}
        if action == "priority":
            payload["priority"] = self.priority.currentData()
        self.acting = True
        self.select(self.queue.currentRow())

        def done(_):
            self.acting = False
            if action == "message" and self.selected == case and self.message.text().strip() == text:
                self.message.clear()
            self.host.status.setText("已更新呼叫。")
            self.select(self.queue.currentRow())
            self.refresh()

        def failed(error):
            self.acting = False
            self.select(self.queue.currentRow())
            self.host.error(error)
            self.refresh()

        self.host.run_job(lambda: api.call("POST", f"/coordination/cases/{case}/action",
                                           payload), done, on_error=failed)
