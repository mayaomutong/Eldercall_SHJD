"""Native PySide6 calendar, schedule visualization, and Guardian-PIN health management UIs."""
from __future__ import annotations

import calendar as _cal
from datetime import date, datetime

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QScrollArea, QSplitter, QTabWidget, QTextEdit, QVBoxLayout, QWidget,
)

SCHEDULE_KINDS: dict[str, tuple[str, str, str]] = {
    "medication": ("用药提醒", "#c0353a", "#fff1f0"),
    "health": ("健康作息", "#177b61", "#e6f7f1"),
    "activity": ("社区活动", "#2460a8", "#eef5ff"),
    "safety": ("安全宣教", "#c2691b", "#fff5e8"),
}

TAG_GROUPS: dict[str, tuple[str, str, str]] = {
    "allergy": ("过敏禁忌", "#b82d33", "#ffefef"),
    "condition": ("慢病状况", "#b5611a", "#fff5e8"),
    "mobility": ("行动能力", "#245ea6", "#edf4ff"),
    "medication": ("常规用药", "#6c459e", "#f4effd"),
    "habit": ("照护偏好", "#157359", "#e6f6f0"),
}

STATUS_BADGES: dict[str, tuple[str, str, str]] = {
    "acknowledged": ("已打卡", "#146c53", "#e5f6ef"),
    "delivered": ("已播报·待回应", "#2460a8", "#edf4ff"),
    "snoozed": ("已延后", "#9c5618", "#fff5e8"),
    "missed": ("超时未应答", "#b82d33", "#ffefef"),
    "pending": ("待触发", "#546b65", "#eef3f1"),
}


class MonthCalendarGrid(QWidget):
    """Custom QPainter month grid with color-coded daily schedule dots."""

    date_selected = Signal(str)
    month_changed = Signal(str)

    def __init__(self):
        super().__init__()
        today = date.today()
        self.year = today.year
        self.month = today.month
        self.selected = today.isoformat()
        self.month_dots: dict[str, list[str]] = {}
        self._cell_rects: list[tuple[QRectF, str]] = []
        self.setMinimumSize(290, 270)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("日程月历")

    def set_month_dots(self, dots: dict[str, list[str]]):
        self.month_dots = dict(dots or {})
        self.update()

    def shift_month(self, delta: int):
        m = self.month + delta
        y = self.year
        if m < 1:
            m, y = 12, y - 1
        elif m > 12:
            m, y = 1, y + 1
        self.year, self.month = y, m
        self.month_changed.emit(f"{self.year:04d}-{self.month:02d}")
        self.update()

    def jump_today(self):
        today = date.today()
        changed = (today.year, today.month) != (self.year, self.month)
        self.year, self.month = today.year, today.month
        self.selected = today.isoformat()
        if changed:
            self.month_changed.emit(f"{self.year:04d}-{self.month:02d}")
        self.date_selected.emit(self.selected)
        self.update()

    def mousePressEvent(self, event):
        pos = event.position()
        for rect, ds in self._cell_rects:
            if rect.contains(pos):
                self.selected = ds
                self.date_selected.emit(ds)
                self.update()
                return
        super().mousePressEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        painter.fillRect(self.rect(), QColor("#ffffff"))

        headers = ("一", "二", "三", "四", "五", "六", "日")
        col_w = w / 7.0
        header_h = 26.0
        font = painter.font()
        font.setPixelSize(12)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#5b746d"))
        for idx, wd in enumerate(headers):
            painter.drawText(QRectF(idx * col_w, 0, col_w, header_h), Qt.AlignmentFlag.AlignCenter, wd)

        weeks = _cal.monthcalendar(self.year, self.month)
        rows = max(5, len(weeks))
        row_h = (h - header_h - 4) / rows
        today_str = date.today().isoformat()
        self._cell_rects = []

        day_font = QFont(font)
        day_font.setPixelSize(13)
        for r, week in enumerate(weeks):
            for c, day_num in enumerate(week):
                if day_num == 0:
                    continue
                ds = f"{self.year:04d}-{self.month:02d}-{day_num:02d}"
                rect = QRectF(c * col_w + 3, header_h + r * row_h + 2, col_w - 6, row_h - 4)
                self._cell_rects.append((rect, ds))
                is_sel = ds == self.selected
                is_today = ds == today_str

                if is_sel:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor("#1a685b"))
                    painter.drawRoundedRect(rect, 9, 9)
                elif is_today:
                    painter.setPen(QPen(QColor("#1a685b"), 1.6))
                    painter.setBrush(QColor("#e8f5f0"))
                    painter.drawRoundedRect(rect, 9, 9)

                day_font.setBold(is_sel or is_today)
                painter.setFont(day_font)
                painter.setPen(QColor("#ffffff" if is_sel else "#16332e"))
                painter.drawText(QRectF(rect.x(), rect.y() + 3, rect.width(), rect.height() - 14),
                                 Qt.AlignmentFlag.AlignCenter, str(day_num))

                kinds = self.month_dots.get(ds, ())
                if kinds:
                    dot_y = rect.bottom() - 7
                    spacing = 7.0
                    start_x = rect.center().x() - (len(kinds) - 1) * spacing / 2
                    painter.setPen(Qt.PenStyle.NoPen)
                    for i, k in enumerate(kinds[:4]):
                        color = "#ffffff" if is_sel else SCHEDULE_KINDS.get(k, ("", "#1a685b", ""))[1]
                        painter.setBrush(QColor(color))
                        painter.drawEllipse(QPointF(start_x + i * spacing, dot_y), 2.5, 2.5)


class ScheduleBoard(QWidget):
    """Unified Calendar & Schedule Dashboard for Community and Care workbenches."""

    def __init__(self, workbench, role: str):
        super().__init__()
        self.host = workbench
        self.role = role
        self.selected_date = date.today().isoformat()
        self.current_month = date.today().strftime("%Y-%m")
        self.filter_kind = "all"
        self.day_items: list[dict] = []
        self.missed_items: list[dict] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # Missed-medication alert strip
        self.missed_banner = QFrame()
        self.missed_banner.setObjectName("urgentBanner")
        mb_row = QHBoxLayout(self.missed_banner)
        mb_row.setContentsMargins(14, 9, 14, 9)
        self.missed_label = QLabel("")
        self.missed_label.setObjectName("urgentBannerText")
        self.missed_label.setWordWrap(True)
        mb_row.addWidget(self.missed_label, 1)
        self.missed_banner.hide()
        root.addWidget(self.missed_banner)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(12)

        # Left: Month calendar + legend
        left_card = QFrame()
        left_card.setObjectName("workspacePanel")
        left = QVBoxLayout(left_card)
        left.setContentsMargins(16, 14, 16, 14)
        left.setSpacing(10)

        nav = QHBoxLayout()
        prev_btn = QPushButton("◀")
        prev_btn.setFixedWidth(36)
        next_btn = QPushButton("▶")
        next_btn.setFixedWidth(36)
        today_btn = QPushButton("今天")
        self.month_title = QLabel(date.today().strftime("%Y 年 %m 月"))
        self.month_title.setObjectName("workspaceHeading")
        self.month_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        nav.addWidget(prev_btn)
        nav.addWidget(self.month_title, 1)
        nav.addWidget(next_btn)
        nav.addWidget(today_btn)
        left.addLayout(nav)

        self.calendar = MonthCalendarGrid()
        self.calendar.setMinimumHeight(290)
        self.calendar.setMaximumHeight(340)
        prev_btn.clicked.connect(lambda: self.calendar.shift_month(-1))
        next_btn.clicked.connect(lambda: self.calendar.shift_month(1))
        today_btn.clicked.connect(self.calendar.jump_today)
        self.calendar.date_selected.connect(self._on_date_selected)
        self.calendar.month_changed.connect(self._on_month_changed)
        left.addWidget(self.calendar)

        legend = QHBoxLayout()
        legend.setSpacing(10)
        for key, (name, color, _bg) in SCHEDULE_KINDS.items():
            dot = QFrame()
            dot.setFixedSize(8, 8)
            dot.setStyleSheet(f"background:{color};border-radius:4px;")
            lbl = QLabel(name)
            lbl.setObjectName("subtle")
            lbl.setStyleSheet("font-size:12px;")
            legend.addWidget(dot)
            legend.addWidget(lbl)
        legend.addStretch()
        left.addLayout(legend)

        self.stats_label = QLabel("加载中…")
        self.stats_label.setObjectName("subtle")
        self.stats_label.setWordWrap(True)
        left.addWidget(self.stats_label)
        left.addStretch()
        split.addWidget(left_card)

        # Right: Daily timeline + filter pills + actions
        right_card = QFrame()
        right_card.setObjectName("workspacePanel")
        right = QVBoxLayout(right_card)
        right.setContentsMargins(16, 14, 16, 14)
        right.setSpacing(10)

        head = QHBoxLayout()
        self.day_heading = QLabel(f"{self.selected_date} 日程安排")
        self.day_heading.setObjectName("workspaceHeading")
        head.addWidget(self.day_heading)
        head.addStretch()
        refresh_btn = QPushButton("刷新")
        refresh_btn.clicked.connect(self.refresh)
        add_btn = QPushButton("+ 新增日程 / 用药计划")
        add_btn.setObjectName("primary")
        add_btn.clicked.connect(self.add_schedule_dialog)
        head.addWidget(refresh_btn)
        head.addWidget(add_btn)
        right.addLayout(head)

        filters = QHBoxLayout()
        filters.setSpacing(6)
        self.filter_group = QButtonGroup(self)
        for key, text in (("all", "全部"), ("medication", "用药提醒"), ("health", "健康作息"),
                          ("activity", "社区活动"), ("safety", "安全宣教")):
            pill = QPushButton(text)
            pill.setObjectName("filterPill")
            pill.setCheckable(True)
            pill.setChecked(key == "all")
            pill.setCursor(Qt.CursorShape.PointingHandCursor)
            pill.clicked.connect(lambda checked=False, k=key: self._set_filter(k))
            self.filter_group.addButton(pill)
            filters.addWidget(pill)
        filters.addStretch()
        right.addLayout(filters)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: 0; }")
        self.timeline_host = QWidget()
        self.timeline_host.setObjectName("timelineHost")
        self.timeline_host.setStyleSheet("QWidget#timelineHost { background: transparent; }")
        self.timeline_layout = QVBoxLayout(self.timeline_host)
        self.timeline_layout.setContentsMargins(0, 2, 4, 4)
        self.timeline_layout.setSpacing(8)
        scroll.setWidget(self.timeline_host)
        right.addWidget(scroll, 1)

        split.addWidget(right_card)
        split.setSizes([340, 620])
        split.setStretchFactor(1, 1)
        root.addWidget(split, 1)

    def _on_date_selected(self, ds: str):
        self.selected_date = ds
        self.day_heading.setText(f"{ds} 日程安排")
        self.refresh()

    def _on_month_changed(self, ym: str):
        self.current_month = ym
        y, m = ym.split("-")
        self.month_title.setText(f"{y} 年 {m} 月")
        self.refresh()

    def _set_filter(self, kind: str):
        self.filter_kind = kind
        self._render_timeline()

    def refresh(self):
        api = getattr(self.host, "api", None)
        if not api:
            return
        path = f"/coordination/schedules?date={self.selected_date}&month={self.current_month}"
        self.host.run_job(lambda: api.call("GET", path, timeout=5), self.load_data, label="", on_error=lambda _: None)

    def load_data(self, data: dict):
        self.day_items = data.get("items", [])
        self.missed_items = data.get("missed", [])
        self.calendar.set_month_dots(data.get("month_dots", {}))
        acked = sum(1 for i in self.day_items if i.get("today_status") == "acknowledged")
        missed = len(self.missed_items)
        self.stats_label.setText(
            f"当日共 {len(self.day_items)} 项计划 · 已打卡 {acked} 项 · 超时未应答 {missed} 项"
        )
        if self.missed_items:
            names = "、".join(f"{m.get('member_name') or m.get('device_name') or '居民'}（{m['title']}）" for m in self.missed_items[:3])
            self.missed_label.setText(f"⚠ 用药/健康提醒超时未应答：{names}，建议护理人员联系确认。")
            self.missed_banner.show()
        else:
            self.missed_banner.hide()
        self._render_timeline()

    def _render_timeline(self):
        while self.timeline_layout.count():
            child = self.timeline_layout.takeAt(0).widget()
            if child:
                child.hide()
                child.deleteLater()

        items = [i for i in self.day_items if self.filter_kind == "all" or i["kind"] == self.filter_kind]
        if not items:
            empty = QLabel("该日暂无匹配的日程安排。点击右上角“+ 新增日程 / 用药计划”添加。")
            empty.setObjectName("subtle")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setMinimumHeight(120)
            self.timeline_layout.addWidget(empty)
            self.timeline_layout.addStretch()
            return

        for item in items:
            card = self._build_card(item)
            self.timeline_layout.addWidget(card)
        self.timeline_layout.addStretch()

    def _build_card(self, item: dict) -> QFrame:
        kind_name, fg, bg = SCHEDULE_KINDS.get(item["kind"], ("日程", "#1a685b", "#eef6f3"))
        st_name, st_fg, st_bg = STATUS_BADGES.get(item.get("today_status", "pending"), STATUS_BADGES["pending"])

        card = QFrame()
        card.setStyleSheet(
            f"QFrame {{ background:#ffffff; border:1px solid #d7e4de; border-left:4px solid {fg}; border-radius:10px; }}"
        )
        row = QHBoxLayout(card)
        row.setContentsMargins(14, 10, 12, 10)
        row.setSpacing(12)

        time_lbl = QLabel(item["time_of_day"])
        time_lbl.setStyleSheet(f"font-size:20px;font-weight:700;color:{fg};border:0;min-width:58px;")
        row.addWidget(time_lbl)

        body = QVBoxLayout()
        body.setSpacing(3)
        top_line = QHBoxLayout()
        top_line.setSpacing(6)
        badge = QLabel(kind_name)
        badge.setStyleSheet(f"background:{bg};color:{fg};border:0;border-radius:6px;padding:2px 7px;font-size:11px;font-weight:700;")
        title = QLabel(item["title"])
        title.setStyleSheet("font-size:15px;font-weight:700;color:#142e2a;border:0;")
        top_line.addWidget(badge)
        top_line.addWidget(title)
        if item.get("locked"):
            lock_tag = QLabel("🔒 语音防删")
            lock_tag.setStyleSheet("background:#f3f5f8;color:#4a5d73;border:0;border-radius:6px;padding:2px 6px;font-size:11px;font-weight:600;")
            top_line.addWidget(lock_tag)
        top_line.addStretch()
        body.addLayout(top_line)

        who = item.get("member_name") or item.get("device_name") or ("全社区广播" if item["scope"] == "community" else "本户")
        meta_parts = [who, f"规则：{item['date_rule']}"]
        if item.get("voice_name"):
            meta_parts.append(f"音色：{item['voice_name']}")
        if item.get("dosage_note"):
            meta_parts.append(item["dosage_note"])
        meta = QLabel(" · ".join(meta_parts))
        meta.setWordWrap(True)
        meta.setStyleSheet("font-size:12px;color:#516b64;border:0;")
        body.addWidget(meta)
        row.addLayout(body, 1)

        st_lbl = QLabel(st_name)
        st_lbl.setStyleSheet(f"background:{st_bg};color:{st_fg};border:0;border-radius:8px;padding:4px 9px;font-size:12px;font-weight:700;")
        row.addWidget(st_lbl)

        log_row = item.get("log")
        if log_row and item.get("today_status") in ("delivered", "missed", "snoozed"):
            ack_btn = QPushButton("核实完成")
            ack_btn.setFixedHeight(32)
            ack_btn.clicked.connect(lambda checked=False, lid=log_row["id"]: self._ack_reminder(lid))
            row.addWidget(ack_btn)

        del_btn = QPushButton("删除")
        del_btn.setFixedHeight(32)
        del_btn.clicked.connect(lambda checked=False, sid=item["id"], t=item["title"]: self._delete_schedule(sid, t))
        row.addWidget(del_btn)
        return card

    def _ack_reminder(self, log_id: str):
        self.host.request("POST", f"/coordination/reminders/{log_id}/ack", {}, then=lambda _: self.refresh())

    def _delete_schedule(self, schedule_id: str, title: str):
        if QMessageBox.question(self, "删除日程", f"确认删除“{title}”？") != QMessageBox.StandardButton.Yes:
            return
        self.host.request("DELETE", f"/coordination/schedules/{schedule_id}", then=lambda _: self.refresh())

    def add_schedule_dialog(self):
        if not getattr(self.host, "api", None):
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("新增日程 / 用药提醒")
        dialog.resize(520, 420)
        form = QFormLayout(dialog)

        kind_box = QComboBox()
        for k, (name, _, _) in SCHEDULE_KINDS.items():
            kind_box.addItem(name, k)
        scope_box = QComboBox()
        scope_box.addItem("指定居民（个人用药/健康）", "member")
        scope_box.addItem("全社区广播（活动/安全宣教）", "community")
        member_box = QComboBox()
        member_box.addItem("不指定居民", None)
        for m in getattr(self.host, "member_rows", ()):
            member_box.addItem(m["name"], m["id"])

        title_edit = QLineEdit()
        title_edit.setPlaceholderText("例如：早间降压药提醒 / 周三社区义诊")
        time_edit = QLineEdit(datetime.now().strftime("%H:%M"))
        time_edit.setPlaceholderText("HH:MM，如 08:30")
        rule_box = QComboBox()
        rule_box.setEditable(True)
        for label_text, val in (
            ("每天 (daily)", "daily"),
            (f"仅选中日期 ({self.selected_date})", self.selected_date),
            ("每周一三五 (mon,wed,fri)", "mon,wed,fri"),
            ("每周三 (wed)", "wed"),
            ("每周一、四 (mon,thu)", "mon,thu"),
        ):
            rule_box.addItem(label_text, val)
        dosage_edit = QLineEdit()
        dosage_edit.setPlaceholderText("剂量、地点或注意事项（经家属/医护确认）")
        spoken_edit = QTextEdit()
        spoken_edit.setMaximumHeight(76)
        spoken_edit.setPlaceholderText("到点主动播报的温和语音内容（留空则自动生成）")
        locked_cb = QCheckBox("开启老年人语音防删保护（强烈建议对用药/健康提醒开启）")
        locked_cb.setChecked(True)

        form.addRow("类型", kind_box)
        form.addRow("作用范围", scope_box)
        form.addRow("对应居民", member_box)
        form.addRow("标题", title_edit)
        form.addRow("提醒时间", time_edit)
        form.addRow("重复规则", rule_box)
        form.addRow("说明/剂量", dosage_edit)
        form.addRow("播报内容", spoken_edit)
        form.addRow(locked_cb)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.button(QDialogButtonBox.StandardButton.Ok).setText("保存并启用")
        btns.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        btns.accepted.connect(dialog.accept)
        btns.rejected.connect(dialog.reject)
        form.addRow(btns)

        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        title = title_edit.text().strip()
        time_val = time_edit.text().strip()
        if not title or len(time_val) != 5 or ":" not in time_val:
            self.host.error("请填写标题，并按 HH:MM 格式填写提醒时间（例如 08:30）。")
            return
        rule_val = rule_box.currentData() or rule_box.currentText().strip() or "daily"
        payload = {
            "scope": scope_box.currentData(),
            "member_id": member_box.currentData() if scope_box.currentData() == "member" else None,
            "kind": kind_box.currentData(),
            "title": title,
            "time_of_day": time_val,
            "date_rule": rule_val,
            "dosage_note": dosage_edit.text().strip(),
            "spoken_text": spoken_edit.toPlainText().strip(),
            "locked": locked_cb.isChecked(),
        }
        self.host.request("POST", "/coordination/schedules", payload, then=lambda _: self.refresh())


class HouseholdScheduleDialog(QDialog):
    """Senior-friendly large-font read-only Today Timeline for the Household Terminal."""

    def __init__(self, api, parent=None):
        super().__init__(parent)
        self.api = api
        self.setWindowTitle("今日日程与贴心提醒")
        self.resize(620, 520)
        self.setStyleSheet("""
            QDialog { background:#f8faf7; font-family:'Microsoft YaHei UI','Segoe UI'; }
            QLabel#title { font-size:24px; font-weight:700; color:#132e29; }
            QLabel#sub { font-size:15px; color:#4f6861; }
            QPushButton { background:#ffffff; border:1.5px solid #c2d7cf; border-radius:12px;
                          padding:8px 18px; min-height:46px; font-size:16px; font-weight:700; color:#153630; }
            QPushButton:hover { background:#e8f4ef; border-color:#1a685b; }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)

        head = QHBoxLayout()
        t = QLabel(f"📅 今日日程 · {date.today().strftime('%m月%d日')}")
        t.setObjectName("title")
        head.addWidget(t)
        head.addStretch()
        refresh_btn = QPushButton("刷新")
        refresh_btn.clicked.connect(self.refresh)
        head.addWidget(refresh_btn)
        layout.addLayout(head)

        note = QLabel("温馨提示：用药与健康提醒受保护，如需修改请联系家属或社区护工。")
        note.setObjectName("sub")
        note.setWordWrap(True)
        layout.addWidget(note)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.host = QWidget()
        self.list_layout = QVBoxLayout(self.host)
        self.list_layout.setSpacing(10)
        scroll.setWidget(self.host)
        layout.addWidget(scroll, 1)

        close_btn = QPushButton("我知道了")
        close_btn.clicked.connect(self.accept)
        layout.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignRight)
        self.refresh()

    def refresh(self):
        if not self.api:
            return
        try:
            data = self.api.call("GET", "/v1/schedules/today", timeout=4)
            items = data.get("items", [])
        except Exception:
            items = []
        while self.list_layout.count():
            w = self.list_layout.takeAt(0).widget()
            if w:
                w.deleteLater()
        if not items:
            lbl = QLabel("今天暂时没有安排日程，好好休息哦。")
            lbl.setStyleSheet("font-size:19px;color:#526d66;padding:30px;")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.list_layout.addWidget(lbl)
            return
        for item in items:
            k_name, fg, bg = SCHEDULE_KINDS.get(item["kind"], ("提醒", "#1a685b", "#e8f5f0"))
            st_name, st_fg, st_bg = STATUS_BADGES.get(item.get("today_status", "pending"), STATUS_BADGES["pending"])
            card = QFrame()
            card.setStyleSheet(
                f"QFrame {{ background:#ffffff; border:1.5px solid #d2e2dc; border-left:6px solid {fg}; border-radius:16px; }}"
            )
            row = QHBoxLayout(card)
            row.setContentsMargins(16, 14, 16, 14)
            row.setSpacing(14)
            tm = QLabel(item["time_of_day"])
            tm.setStyleSheet(f"font-size:26px;font-weight:700;color:{fg};border:0;min-width:74px;")
            row.addWidget(tm)
            box = QVBoxLayout()
            title = QLabel(f"【{k_name}】{item['title']}")
            title.setWordWrap(True)
            title.setStyleSheet("font-size:19px;font-weight:700;color:#132e29;border:0;")
            box.addWidget(title)
            if item.get("dosage_note"):
                sub = QLabel(item["dosage_note"])
                sub.setWordWrap(True)
                sub.setStyleSheet("font-size:15px;color:#4f6861;border:0;")
                box.addWidget(sub)
            row.addLayout(box, 1)
            st = QLabel(st_name)
            st.setStyleSheet(f"background:{st_bg};color:{st_fg};border:0;border-radius:10px;padding:6px 12px;font-size:14px;font-weight:700;")
            row.addWidget(st)
            self.list_layout.addWidget(card)
        self.list_layout.addStretch()


class GuardianHealthDialog(QDialog):
    """PIN-protected family/guardian health tags & medication schedule editor on Household Terminal."""

    def __init__(self, api, guardian_pin: str, parent=None):
        super().__init__(parent)
        self.api = api
        self.pin = guardian_pin
        self.residents: list[dict] = []
        self.setWindowTitle("家属健康管理与用药日程（受保护模式）")
        self.resize(650, 520)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        tabs = QTabWidget()
        # Tab 1: Health Tags
        tag_tab = QWidget()
        tl = QVBoxLayout(tag_tab)
        res_row = QHBoxLayout()
        res_row.addWidget(QLabel("选择本户老人："))
        self.resident_box = QComboBox()
        self.resident_box.currentIndexChanged.connect(self._render_tags)
        res_row.addWidget(self.resident_box, 1)
        tl.addLayout(res_row)

        self.tag_list = QListWidget()
        tl.addWidget(self.tag_list, 1)

        add_tag_row = QHBoxLayout()
        self.tag_group_box = QComboBox()
        for k, (name, _, _) in TAG_GROUPS.items():
            self.tag_group_box.addItem(name, k)
        self.tag_input = QLineEdit()
        self.tag_input.setPlaceholderText("输入健康标签，如：高血压 / 青霉素过敏 / 需助行器")
        add_tag_btn = QPushButton("添加标签")
        add_tag_btn.setObjectName("primary")
        add_tag_btn.clicked.connect(self._add_tag)
        del_tag_btn = QPushButton("删除选中")
        del_tag_btn.clicked.connect(self._delete_tag)
        add_tag_row.addWidget(self.tag_group_box)
        add_tag_row.addWidget(self.tag_input, 1)
        add_tag_row.addWidget(add_tag_btn)
        add_tag_row.addWidget(del_tag_btn)
        tl.addLayout(add_tag_row)
        tabs.addTab(tag_tab, "健康标签管理")

        # Tab 2: Medication & Health Schedules
        sch_tab = QWidget()
        sl = QVBoxLayout(sch_tab)
        self.sched_list = QListWidget()
        sl.addWidget(self.sched_list, 1)
        form = QFormLayout()
        self.sch_kind = QComboBox()
        self.sch_kind.addItem("用药提醒（语音防删）", "medication")
        self.sch_kind.addItem("饮水/运动/作息提醒", "health")
        self.sch_title = QLineEdit()
        self.sch_title.setPlaceholderText("例如：晚饭后降糖药")
        self.sch_time = QLineEdit("08:30")
        self.sch_note = QLineEdit()
        self.sch_note.setPlaceholderText("例如：二甲双胍 1 片，温水送服")
        form.addRow("提醒类型", self.sch_kind)
        form.addRow("提醒标题", self.sch_title)
        form.addRow("每天时间", self.sch_time)
        form.addRow("剂量/嘱托", self.sch_note)
        sl.addLayout(form)
        sch_btns = QHBoxLayout()
        add_sch = QPushButton("添加提醒计划")
        add_sch.setObjectName("primary")
        add_sch.clicked.connect(self._add_schedule)
        del_sch = QPushButton("删除选中计划")
        del_sch.clicked.connect(self._delete_schedule)
        sch_btns.addStretch()
        sch_btns.addWidget(del_sch)
        sch_btns.addWidget(add_sch)
        sl.addLayout(sch_btns)
        tabs.addTab(sch_tab, "用药与作息计划")

        layout.addWidget(tabs, 1)
        self._load_all()

    def _load_all(self):
        try:
            self.residents = self.api.call("GET", "/v1/household/residents", timeout=4)
            self.resident_box.clear()
            for r in self.residents:
                self.resident_box.addItem(r["name"], r["id"])
            self._render_tags()
            data = self.api.call("GET", "/v1/schedules/today", timeout=4)
            self.sched_items = data.get("items", [])
            self.sched_list.clear()
            for item in self.sched_items:
                k_name = SCHEDULE_KINDS.get(item["kind"], ("提醒", "", ""))[0]
                it = QListWidgetItem(f"{item['time_of_day']} · 【{k_name}】{item['title']}  {item.get('dosage_note', '')}")
                it.setData(Qt.ItemDataRole.UserRole, item["id"])
                self.sched_list.addItem(it)
        except Exception as err:
            QMessageBox.warning(self, "加载失败", str(err))

    def _render_tags(self):
        self.tag_list.clear()
        idx = self.resident_box.currentIndex()
        if not (0 <= idx < len(self.residents)):
            return
        for tag in self.residents[idx].get("tags", ()):
            gname = TAG_GROUPS.get(tag["tag_group"], ("标签", "", ""))[0]
            it = QListWidgetItem(f"【{gname}】{tag['label']}（{tag.get('added_by', '')}）")
            it.setData(Qt.ItemDataRole.UserRole, tag["id"])
            self.tag_list.addItem(it)

    def _add_tag(self):
        member_id = self.resident_box.currentData()
        label = self.tag_input.text().strip()
        if not member_id or not label:
            return
        try:
            self.api.call("POST", "/v1/household/tags", {
                "member_id": member_id, "tag_group": self.tag_group_box.currentData(),
                "label": label, "guardian_pin": self.pin,
            }, timeout=5)
            self.tag_input.clear()
            self._load_all()
        except Exception as err:
            QMessageBox.warning(self, "添加失败", str(err))

    def _delete_tag(self):
        it = self.tag_list.currentItem()
        if not it:
            return
        tag_id = it.data(Qt.ItemDataRole.UserRole)
        try:
            self.api.call("DELETE", f"/v1/household/tags/{tag_id}?guardian_pin={self.pin}", timeout=5)
            self._load_all()
        except Exception as err:
            QMessageBox.warning(self, "删除失败", str(err))

    def _add_schedule(self):
        title = self.sch_title.text().strip()
        tm = self.sch_time.text().strip()
        if not title or len(tm) != 5 or ":" not in tm:
            QMessageBox.warning(self, "格式提示", "请填写标题并按 HH:MM 格式填写时间（如 08:30）。")
            return
        try:
            self.api.call("POST", "/v1/household/schedules", {
                "member_id": self.resident_box.currentData(),
                "kind": self.sch_kind.currentData(),
                "title": title, "time_of_day": tm, "date_rule": "daily",
                "dosage_note": self.sch_note.text().strip(),
                "guardian_pin": self.pin,
            }, timeout=5)
            self.sch_title.clear()
            self.sch_note.clear()
            self._load_all()
        except Exception as err:
            QMessageBox.warning(self, "添加失败", str(err))

    def _delete_schedule(self):
        it = self.sched_list.currentItem()
        if not it:
            return
        sid = it.data(Qt.ItemDataRole.UserRole)
        try:
            self.api.call("DELETE", f"/v1/household/schedules/{sid}?guardian_pin={self.pin}", timeout=5)
            self._load_all()
        except Exception as err:
            QMessageBox.warning(self, "删除失败", str(err))


def prompt_guardian_pin(parent=None) -> str | None:
    pin, ok = QInputDialog.getText(
        parent,
        "家属 / 监护人验证",
        "为防止老人误删用药计划，请输入监护人口令（默认 1234）：",
        QLineEdit.EchoMode.Password,
    )
    return pin.strip() if ok and pin.strip() else None
