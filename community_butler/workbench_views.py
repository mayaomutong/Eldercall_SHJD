from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (
    QBoxLayout, QComboBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QMenu, QProgressBar,
    QPushButton, QScrollArea, QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

from .call_priority import STATE_LABELS


class CareLoginPicker(QWidget):
    def __init__(self, accounts):
        super().__init__()
        self.accounts = {}
        for title, credential in accounts:
            community, _, person = title.partition(" · ")
            self.accounts.setdefault(community, []).append((person or title, credential))
        self.community = QComboBox()
        self.person = QComboBox()
        self.community.setAccessibleName("选择社区")
        self.person.setAccessibleName("选择护理人员")
        self.community.setPlaceholderText("请选择社区")
        self.person.setPlaceholderText("请先选择社区")
        self.person.setEnabled(False)
        self.community.addItems(list(self.accounts))
        self.community.setCurrentIndex(-1)
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.addRow("所在社区", self.community)
        form.addRow("护理人员", self.person)
        self.community.currentIndexChanged.connect(self.select_community)

    def select_community(self, index):
        community = self.community.itemText(index)
        self.person.clear()
        self.person.setEnabled(bool(community))
        self.person.setPlaceholderText("请选择护理人员" if community else "请先选择社区")
        for name, credential in self.accounts.get(community, ()):
            self.person.addItem(name, credential)
        self.person.setCurrentIndex(-1)

    def currentData(self):
        return self.person.currentData()


def text_label(value, object_name=""):
    label = QLabel(value)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setObjectName(object_name)
    return label


def panel():
    frame = QFrame()
    frame.setObjectName("workspacePanel")
    body = QVBoxLayout(frame)
    body.setContentsMargins(16, 13, 16, 13)
    body.setSpacing(8)
    return frame, body


class WorkloadRing(QWidget):
    def __init__(self):
        super().__init__()
        self.waiting = self.active = 0
        self.setFixedSize(134, 134)

    def set_counts(self, waiting, active):
        if (waiting, active) != (self.waiting, self.active):
            self.waiting, self.active = waiting, active
            self.setAccessibleName(f"{waiting} 户待接单，{active} 户跟进中")
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(14, 14, self.width() - 28, self.height() - 28)
        total = self.waiting + self.active
        painter.setPen(QPen(QColor("#e3ece8"), 11))
        painter.drawEllipse(rect)
        if total:
            waiting = round(self.waiting / total * 360 * 16)
            for color, start, length in (("#c77832", 90 * 16, waiting),
                                         ("#1b7c68", 90 * 16 - waiting, 360 * 16 - waiting)):
                if length:
                    pen = QPen(QColor(color), 11)
                    pen.setCapStyle(Qt.PenCapStyle.FlatCap)
                    painter.setPen(pen)
                    painter.drawArc(rect, start, -length)
        painter.setPen(QColor("#163831"))
        font = painter.font()
        font.setPointSize(24)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(rect.adjusted(0, -6, 0, -6), Qt.AlignmentFlag.AlignCenter, str(total))
        sub_font = painter.font()
        sub_font.setPointSize(9)
        sub_font.setBold(False)
        painter.setFont(sub_font)
        painter.setPen(QColor("#59736c"))
        painter.drawText(rect.adjusted(0, 26, 0, 20), Qt.AlignmentFlag.AlignCenter, "进行中")


class ActivityBarChart(QWidget):
    """Native QPainter 12-hour voice interaction & caregiver call trend bar chart."""

    def __init__(self):
        super().__init__()
        self.buckets: list[dict] = []
        self.setMinimumHeight(148)
        self.setAccessibleName("近 12 小时语音互动与呼叫趋势")

    def set_buckets(self, buckets: list[dict]):
        self.buckets = list(buckets or ())
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        left, right, top, bottom = 32, 10, 14, 24
        plot_w = max(40, w - left - right)
        plot_h = max(40, h - top - bottom)

        # Horizontal dashed guides
        painter.setPen(QPen(QColor("#e5eeea"), 1, Qt.PenStyle.DashLine))
        for step in range(4):
            y = top + plot_h * step / 3
            painter.drawLine(QPointF(left, y), QPointF(w - right, y))

        if not self.buckets:
            painter.setPen(QColor("#627b75"))
            painter.drawText(QRectF(left, top, plot_w, plot_h), Qt.AlignmentFlag.AlignCenter, "暂无近期活动数据")
            return

        max_val = max((max(b.get("turns", 0), b.get("calls", 0)) for b in self.buckets), default=0)
        ceiling = max(4, max_val)

        # Y-axis labels
        font = painter.font()
        font.setPixelSize(11)
        painter.setFont(font)
        painter.setPen(QColor("#6c847d"))
        for idx, value in ((0, ceiling), (1, ceiling // 2), (2, 0)):
            y = top + plot_h * idx / 2
            painter.drawText(QRectF(0, y - 8, left - 6, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, str(value))

        n = len(self.buckets)
        slot = plot_w / max(1, n)
        bar_w = max(4.0, min(14.0, slot * 0.34))
        for i, bucket in enumerate(self.buckets):
            cx = left + (i + 0.5) * slot
            turns = bucket.get("turns", 0)
            calls = bucket.get("calls", 0)
            if turns > 0:
                th = max(4.0, plot_h * turns / ceiling)
                grad = QLinearGradient(cx - bar_w, top + plot_h - th, cx - bar_w, top + plot_h)
                grad.setColorAt(0, QColor("#2a937d"))
                grad.setColorAt(1, QColor("#186a5b"))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(grad)
                painter.drawRoundedRect(QRectF(cx - bar_w - 1, top + plot_h - th, bar_w, th), 3, 3)
            if calls > 0:
                ch = max(4.0, plot_h * calls / ceiling)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor("#d47b34"))
                painter.drawRoundedRect(QRectF(cx + 1, top + plot_h - ch, bar_w, ch), 3, 3)
            if i % 2 == 0 or n <= 6:
                stamp = datetime.fromtimestamp(bucket["hour"]).strftime("%H时")
                painter.setPen(QColor("#5b756e"))
                painter.drawText(QRectF(cx - slot, h - bottom + 3, slot * 2, 18), Qt.AlignmentFlag.AlignCenter, stamp)


class CarerLoadChart(QWidget):
    """Native QPainter horizontal bar visualization of caregiver active caseload."""

    def __init__(self):
        super().__init__()
        self.rows: list[tuple[str, int, bool]] = []
        self.setMinimumHeight(148)
        self.setAccessibleName("护理人员当前跟进负载")

    def set_loads(self, carers: list[dict], cases: list[dict]):
        counts: dict[str, int] = {}
        for case in cases:
            if case["state"] == "claimed" and case.get("assignee"):
                counts[case["assignee"]] = counts.get(case["assignee"], 0) + 1
        active = [c for c in carers if not c.get("revoked")]
        active.sort(key=lambda c: (not c.get("online"), -counts.get(c["id"], 0), c["name"]))
        self.rows = [(c["name"], counts.get(c["id"], 0), bool(c.get("online"))) for c in active[:5]]
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        if not self.rows:
            painter.setPen(QColor("#627b75"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "暂无在岗护理人员")
            return
        max_load = max((count for _, count, _ in self.rows), default=1)
        max_load = max(3, max_load)
        row_h = min(28, max(22, (h - 8) // len(self.rows)))
        font = painter.font()
        font.setPixelSize(12)
        painter.setFont(font)
        fm = QFontMetrics(font)
        for idx, (name, count, online) in enumerate(self.rows):
            y = 4 + idx * row_h
            dot_color = "#1b8a6b" if online else "#9db0aa"
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(dot_color))
            painter.drawEllipse(QPointF(7, y + row_h / 2), 4, 4)

            painter.setPen(QColor("#1c3832"))
            elided = fm.elidedText(name, Qt.TextElideMode.ElideRight, 64)
            painter.drawText(QRectF(17, y, 66, row_h), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)

            bar_x = 86
            bar_max_w = max(30, w - bar_x - 36)
            bar_y = y + (row_h - 10) / 2
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#e8f0ec"))
            painter.drawRoundedRect(QRectF(bar_x, bar_y, bar_max_w, 10), 5, 5)
            if count > 0:
                fill_w = max(10.0, bar_max_w * count / max_load)
                painter.setBrush(QColor("#c77832" if count >= 3 else "#1d7a66"))
                painter.drawRoundedRect(QRectF(bar_x, bar_y, fill_w, 10), 5, 5)
            painter.setPen(QColor("#3d5952"))
            painter.drawText(QRectF(w - 32, y, 30, row_h), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, f"{count}单")


class CallRow(QPushButton):
    def __init__(self, ranked):
        super().__init__()
        self.setMinimumHeight(58)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.accent = None
        self.pinned = None
        layout = QHBoxLayout(self)
        layout.setContentsMargins(13, 5, 13, 5)
        layout.setSpacing(12)
        identity = QVBoxLayout()
        identity.setSpacing(2)
        self.household = text_label("")
        self.household.setStyleSheet("font-weight:700;color:#183731;font-size:14px;")
        self.location = text_label("", "subtle")
        for field in (self.household, self.location):
            field.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            identity.addWidget(field)
        layout.addLayout(identity, 1)
        self.wait = text_label("", "subtle")
        self.state = text_label("")
        self.state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.state.setMinimumWidth(68)
        layout.addWidget(self.wait)
        layout.addWidget(self.state)
        for field in (self.household, self.location, self.wait, self.state):
            field.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.update_case(ranked)

    def update_case(self, ranked):
        title = ranked.case["name"]
        details = " · ".join(filter(None, (ranked.subtitle, ranked.case.get("location"))))
        self.household.setText(title)
        self.location.setText(ranked.case.get("location", ""))
        self.wait.setText(ranked.wait_text)
        self.state.setText(ranked.label or STATE_LABELS[ranked.case["state"]])
        self.setAccessibleName(f"{title}，{details}")
        if self.accent != ranked.accent:
            self.accent = ranked.accent
            self.state.setStyleSheet(
                f"color:{self.accent};background:#f1f5f3;border-radius:6px;"
                "font-weight:700;padding:4px 8px;font-size:12px;"
            )
        if self.pinned != ranked.pinned:
            self.pinned = ranked.pinned
            background, border, focus, hover = (
                ("#fff3f1", "#ecbeba", "#c0353a", "#ffebe8") if ranked.pinned else
                ("#f8fbf9", "#dfe9e4", "#7db5a5", "#ecf6f2")
            )
            self.setStyleSheet(
                f"QPushButton {{background:{background};border:1px solid {border};border-radius:9px;}}"
                f"QPushButton:hover,QPushButton:focus {{border-color:{focus};background:{hover};}}"
            )


class DeskOverview(QWidget):
    call_opened = Signal(str)
    queue_opened = Signal()

    def __init__(self, role, device_actions=()):
        super().__init__()
        self.role = role
        self.call_rows = {}
        self._urgent_case_id = ""
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setObjectName("deskScroll")
        scroll.viewport().setObjectName("deskViewport")
        scroll.viewport().setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        root.addWidget(scroll)
        content = QWidget()
        content.setObjectName("deskContent")
        content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        scroll.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(2, 2, 7, 8)
        layout.setSpacing(12)

        self.stale = text_label("", "subtle")
        self.stale.hide()
        layout.addWidget(self.stale)

        # Global urgent / overdue alert banner
        self.urgent_banner = QFrame()
        self.urgent_banner.setObjectName("urgentBanner")
        urgent_row = QHBoxLayout(self.urgent_banner)
        urgent_row.setContentsMargins(16, 10, 14, 10)
        urgent_row.setSpacing(12)
        self.urgent_text = text_label("", "urgentBannerText")
        self.urgent_text.setWordWrap(True)
        urgent_row.addWidget(self.urgent_text, 1)
        urgent_go = QPushButton("立即处理")
        urgent_go.setObjectName("danger")
        urgent_go.setCursor(Qt.CursorShape.PointingHandCursor)
        urgent_go.clicked.connect(lambda: self.call_opened.emit(self._urgent_case_id))
        urgent_row.addWidget(urgent_go)
        self.urgent_banner.hide()
        layout.addWidget(self.urgent_banner)

        self.options_button = None
        if device_actions:
            more = QToolButton()
            more.setObjectName("overviewOptions")
            more.setText("···")
            more.setFixedWidth(46)
            more.setAccessibleName("家庭端与社区关系图")
            more.setToolTip("家庭端与社区关系图")
            menu = QMenu(more)
            for name, callback in device_actions:
                menu.addAction(name, callback)
            more.setMenu(menu)
            more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            self.options_button = more

        # Top KPI row
        metrics = QHBoxLayout()
        metrics.setSpacing(12)
        self.metrics = {}
        titles = (
            ("waiting", "待接单", "#b8641e"),
            ("active", "我在跟进" if role == "care" else "跟进中", "#1b6b5c"),
            ("online", "今日已结束" if role == "care" else "家庭端在线", "#2560a3"),
        )
        for key, title, accent in titles:
            tile, body = panel()
            head = QHBoxLayout()
            dot = QFrame()
            dot.setFixedSize(8, 8)
            dot.setStyleSheet(f"background:{accent};border-radius:4px;")
            head.addWidget(dot)
            head.addWidget(text_label(title, "subtle"))
            head.addStretch()
            body.addLayout(head)
            self.metrics[key] = text_label("—")
            self.metrics[key].setStyleSheet(f"font-size:32px;font-weight:700;color:{accent if key == 'waiting' else '#193d35'};")
            body.addWidget(self.metrics[key])
            if key == "online" and role == "community":
                self.online_bar = QProgressBar()
                self.online_bar.setObjectName("overviewOnline")
                self.online_bar.setAccessibleName("家庭端在线比例")
                self.online_bar.setTextVisible(False)
                self.online_bar.setFixedHeight(7)
                body.addWidget(self.online_bar)
            else:
                body.addSpacing(7)
            metrics.addWidget(tile, 1)
        layout.addLayout(metrics)

        # Middle row: Priority Queue + Workload Ring
        self.columns = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.columns.setSpacing(12)
        layout.addLayout(self.columns)
        frame, body = panel()
        head = QHBoxLayout()
        head.addWidget(text_label("优先处理", "workspaceHeading"))
        head.addStretch()
        browse = QPushButton("查看全部")
        browse.setCursor(Qt.CursorShape.PointingHandCursor)
        browse.clicked.connect(self.queue_opened)
        head.addWidget(browse)
        body.addLayout(head)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(7)
        self.empty = text_label("连接后显示呼叫。", "subtle")
        self.rows.addWidget(self.empty)
        body.addLayout(self.rows)
        body.addStretch()
        self.columns.addWidget(frame, 3)

        distribution, chart = panel()
        chart.addWidget(text_label("当前呼叫分布", "workspaceHeading"))
        self.ring = WorkloadRing()
        chart.addWidget(self.ring, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.legend = {}
        for key, title, color in (("waiting", "待接单", "#c77832"), ("active", "跟进中", "#1b7c68")):
            entry = QHBoxLayout()
            mark = QFrame()
            mark.setFixedSize(9, 9)
            mark.setStyleSheet(f"background:{color};border-radius:4px;")
            entry.addWidget(mark)
            entry.addWidget(text_label(title, "subtle"))
            entry.addStretch()
            self.legend[key] = text_label("—")
            self.legend[key].setStyleSheet("font-weight:700;color:#1a3832;")
            entry.addWidget(self.legend[key])
            chart.addLayout(entry)
        chart.addStretch()
        self.columns.addWidget(distribution, 1)

        # Bottom visualization row: 12h Activity Chart + Carer Load Chart
        self.charts_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.charts_row.setSpacing(12)
        layout.addLayout(self.charts_row)

        trend_card, trend_body = panel()
        trend_head = QHBoxLayout()
        trend_head.addWidget(text_label("近 12 小时语音互动与呼叫", "workspaceHeading"))
        trend_head.addStretch()
        for label_text, dot_col in (("语音互动", "#1f8570"), ("护工呼叫", "#d47b34")):
            dot = QFrame()
            dot.setFixedSize(8, 8)
            dot.setStyleSheet(f"background:{dot_col};border-radius:4px;")
            trend_head.addWidget(dot)
            trend_head.addWidget(text_label(label_text, "subtle"))
        trend_body.addLayout(trend_head)
        self.activity_chart = ActivityBarChart()
        trend_body.addWidget(self.activity_chart)
        self.charts_row.addWidget(trend_card, 3)

        if role == "community":
            load_card, load_body = panel()
            load_body.addWidget(text_label("护工在岗与负载", "workspaceHeading"))
            self.carer_chart = CarerLoadChart()
            load_body.addWidget(self.carer_chart)
            self.charts_row.addWidget(load_card, 2)
        else:
            self.carer_chart = None

        layout.addStretch()

    def resizeEvent(self, event):
        narrow = event.size().width() < 680
        direction = QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight
        self.columns.setDirection(direction)
        self.charts_row.setDirection(direction)
        super().resizeEvent(event)

    def set_stale(self):
        self.stale.setText("连接中断 · 显示上次数据")
        self.stale.show()

    def reset(self):
        self.stale.hide()
        self.urgent_banner.hide()
        self._urgent_case_id = ""
        for metric in (*self.metrics.values(), *self.legend.values()):
            metric.setText("—")
        self.ring.set_counts(0, 0)
        self.activity_chart.set_buckets([])
        if self.carer_chart is not None:
            self.carer_chart.set_loads([], [])
        if self.role == "community":
            self.online_bar.setValue(0)
        self.sync_calls([])
        self.empty.setText("连接后显示呼叫。")

    def set_snapshot(self, snapshot, calls):
        self.stale.hide()
        summary, cases = snapshot["summary"], snapshot["cases"]
        self.metrics["waiting"].setText(str(summary["waiting"]))
        active = summary["active"]
        if self.role == "care":
            active = sum(case["state"] == "claimed" for case in cases)
            today = datetime.fromtimestamp(snapshot["observed_at"]).date()
            closed = sum(
                case["state"] == "closed"
                and datetime.fromtimestamp(case.get("updated", case["created"])).date() == today
                for case in cases
            )
            self.metrics["online"].setText(str(closed))
        else:
            online, total = summary["families_online"], summary["families"]
            self.metrics["online"].setText(f"{online} / {total}")
            self.online_bar.setValue(round(100 * online / total) if total else 0)
        self.metrics["active"].setText(str(active))
        self.ring.set_counts(summary["waiting"], active)
        self.legend["waiting"].setText(str(summary["waiting"]))
        self.legend["active"].setText(str(active))
        self.activity_chart.set_buckets(snapshot.get("activity", []))
        if self.carer_chart is not None:
            self.carer_chart.set_loads(snapshot.get("carers", []), cases)

        pinned_waiting = [item for item in calls if item.pinned and item.case["state"] != "closed"]
        missed_rems = snapshot.get("missed_reminders") or []
        if pinned_waiting:
            top = pinned_waiting[0]
            self._urgent_case_id = top.case["id"]
            extra = f"（另有 {len(pinned_waiting) - 1} 户紧急/超时）" if len(pinned_waiting) > 1 else ""
            self.urgent_text.setText(
                f"优先预警：{top.case['name']}（{top.case.get('location', '')}）· {top.subtitle}{extra}"
            )
            self.urgent_banner.show()
        elif missed_rems:
            top_m = missed_rems[0]
            self._urgent_case_id = ""
            who = top_m.get("member_name") or top_m.get("device_name") or "居民"
            self.urgent_text.setText(
                f"用药/健康未打卡预警：{who}「{top_m['title']}」（{top_m['time_of_day']}）超时未应答，共 {len(missed_rems)} 项"
            )
            self.urgent_banner.show()
        else:
            self._urgent_case_id = ""
            self.urgent_banner.hide()

        self.sync_calls([item for item in calls if item.case["state"] != "closed"][:4])

    def sync_calls(self, calls):
        keys = {item.case["id"] for item in calls}
        for removed in self.call_rows.keys() - keys:
            row = self.call_rows.pop(removed)
            self.rows.removeWidget(row)
            row.hide()
            row.deleteLater()
        for position, ranked in enumerate(calls):
            key = ranked.case["id"]
            row = self.call_rows.get(key)
            if row is None:
                row = CallRow(ranked)
                row.clicked.connect(lambda checked=False, case_id=key: self.call_opened.emit(case_id))
                self.call_rows[key] = row
            else:
                row.update_case(ranked)
            if self.rows.indexOf(row) != position:
                self.rows.removeWidget(row)
                self.rows.insertWidget(position, row)
            row.show()
        self.empty.setText("目前没有待跟进的呼叫。")
        self.empty.setVisible(not calls)
