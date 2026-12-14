from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from .charts import AvailabilityDial, CommunityTree, NetworkMap, Node
from .coordination import ONLINE_SECONDS


STYLE = """
QFrame#mapShell, QFrame#inspector {
    background: #ffffff; border: 1px solid #d6e2de; border-radius: 15px;
}
QFrame#mapHeading { background: #18383c; border-top-left-radius: 14px; border-top-right-radius: 14px; }
QFrame#mapFooter { background: #102b30; border-bottom-left-radius: 14px; border-bottom-right-radius: 14px; }
QLabel#mapTitle { color: #f0faf6; font-weight: 700; font-size: 20px; }
QLabel#mapMeta { color: #b3cec8; font-size: 12px; }
QLabel#overviewTitle { color: #19373a; font-weight: 700; font-size: 20px; }
QLabel#overviewSub { color: #526b6e; font-size: 12px; }
QLabel#nodeTitle { color: #162f32; font-weight: 700; font-size: 18px; }
QLabel#mapHint { color: #526b6e; font-size: 13px; }
QPushButton#mapPage { background: #214348; border: 1px solid #42676a; color: #eef8f4;
    min-height: 27px; padding: 0 8px; border-radius: 6px; font-size: 12px; }
QPushButton#mapPage:hover, QPushButton#mapPage:focus { background: #315b5e; border-color: #a1d7c6; }
QPushButton#mapPage:disabled { background: #19353b; color: #aac1c1; border-color: #365359; }
QPushButton#caseLink { background: #fcf7ee; border: 1px solid #e7d6bd; color: #553a26;
    text-align: left; padding: 4px 10px; min-height: 35px; border-radius: 8px; font-size: 12px; }
QPushButton#caseLink:hover, QPushButton#caseLink:focus { border-color: #ab682f; background: #fbf0dd; }
QPushButton#caseLink[following="true"] { background: #f1f3fb; border-color: #d9e0f4; color: #374b82; }
QPushButton#caseLink[following="true"]:hover, QPushButton#caseLink[following="true"]:focus { border-color: #6679b1; }
QPushButton#railAction { min-height: 34px; }
QWidget#overviewRail { background: #ffffff; }
QScrollArea QScrollBar:vertical { background: #edf4f0; width: 9px; margin: 2px; border-radius: 3px; }
QScrollArea QScrollBar::handle:vertical { background: #abc3ba; min-height: 27px; border-radius: 3px; }
QScrollArea QScrollBar::handle:vertical:hover { background: #779a8e; }
QScrollArea QScrollBar::add-line:vertical, QScrollArea QScrollBar::sub-line:vertical { height: 0; }
QScrollArea QScrollBar::add-page:vertical, QScrollArea QScrollBar::sub-page:vertical { background: none; }
QLineEdit#nodeSearch { background: #f4f8f5; border-color: #d6e6df; padding: 6px 9px; font-size: 13px; }
QLineEdit#nodeSearch:focus { border-color: #458f7d; }
QFrame#caseWaiting, QFrame#caseActive { background: #f4f7f6; border: 1px solid #e1eae6; border-radius: 10px; }
QFrame#caseWaiting[hasCalls="true"] { background: #fff4e4; border-color: #ead5b9; }
QFrame#caseActive[hasCalls="true"] { background: #eef1fb; border-color: #d9e0f4; }
QLabel#waitingCount { color: #88481d; font-size: 23px; font-weight: 700; }
QLabel#activeCount { color: #3e5191; font-size: 23px; font-weight: 700; }
QLabel#caseCaption { color: #435963; font-size: 12px; }
"""


def text(value, style="", *, wrap=False):
    label = QLabel(value)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setObjectName(style)
    label.setWordWrap(wrap)
    if wrap:
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return label


def frame(name, vertical=True, margins=(0, 0, 0, 0), spacing=8):
    panel = QFrame()
    panel.setObjectName(name)
    layout = QVBoxLayout(panel) if vertical else QHBoxLayout(panel)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return panel, layout


def button(title, action, style=""):
    control = QPushButton(title)
    control.setObjectName(style)
    control.clicked.connect(action)
    return control


def scroll_area(content):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(content)
    return area


class CallCounts(QWidget):
    def __init__(self):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.counts = []
        for title, tone in (("待接单", "waiting"), ("跟进中", "active")):
            box, layout = frame("case" + tone.capitalize(), margins=(11, 5, 9, 7), spacing=0)
            value = text("—", tone + "Count")
            layout.addWidget(value)
            layout.addWidget(text(title, "caseCaption"))
            row.addWidget(box, 1)
            self.counts.append(value)

    def set_counts(self, snapshot):
        for label, key in zip(self.counts, ("waiting", "active")):
            count = snapshot[key] if snapshot is not None else None
            label.setText(str(count) if count is not None else "—")
            panel = label.parentWidget()
            if panel.property("hasCalls") != bool(count):
                panel.setProperty("hasCalls", bool(count))
                panel.style().unpolish(panel)
                panel.style().polish(panel)


class OperationsOverview(QWidget):
    community_selected = Signal(str)
    PER_PAGE = 6

    def __init__(self):
        super().__init__()
        self.setStyleSheet(STYLE)
        self.setAccessibleName("社区运营总览")
        self.rows = None
        self.selected = ""
        self.page_number = 0
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        canvas, canvas_layout = frame("mapShell", margins=(1, 1, 1, 1), spacing=0)
        head, header_layout = frame("mapHeading", False, (17, 12, 15, 9))
        header_layout.addWidget(text("社区连接图", "mapTitle"))
        header_layout.addStretch()
        self.freshness = text("等待数据", "mapMeta")
        header_layout.addWidget(self.freshness)
        canvas_layout.addWidget(head)
        self.network = NetworkMap()
        self.network.activated.connect(self.network_activated)
        canvas_layout.addWidget(self.network, 1)
        foot, footer = frame("mapFooter", False, (17, 9, 12, 9))
        for name, color in (("有在线终端", "#8bdfc5"), ("暂无在线", "#beced4"),
                            ("待接单", "#ffb970"), ("跟进中", "#c6cefb")):
            legend = text("● " + name)
            legend.setStyleSheet(f"color: {color}; font-size: 11px;")
            footer.addWidget(legend)
        footer.addStretch()
        self.page_group = QWidget()
        pages = QHBoxLayout(self.page_group)
        pages.setContentsMargins(0, 0, 0, 0)
        pages.setSpacing(4)
        self.previous = button("上一组", lambda: self.change_page(-1), "mapPage")
        self.next = button("下一组", lambda: self.change_page(1), "mapPage")
        self.page_status = text("", "mapMeta")
        for control in (self.previous, self.page_status, self.next):
            pages.addWidget(control)
        footer.addWidget(self.page_group)
        self.page_group.hide()
        canvas_layout.addWidget(foot)
        layout.addWidget(canvas, 1)

        detail, pane = frame("inspector", margins=(17, 16, 17, 14))
        detail.setFixedWidth(253)
        pane.addWidget(text("运行概况", "overviewSub"))
        self.focus_title = text("全部社区", "overviewTitle", wrap=True)
        pane.addWidget(self.focus_title)
        self.scope = text("", "overviewSub", wrap=True)
        pane.addWidget(self.scope)
        circles = QHBoxLayout()
        self.family = AvailabilityDial("家庭端在线")
        self.care = AvailabilityDial("护理人员在线")
        circles.addWidget(self.family, 1)
        circles.addWidget(self.care, 1)
        pane.addLayout(circles)
        self.calls = CallCounts()
        pane.addWidget(self.calls)
        pane.addStretch()
        self.focus_help = text("点选社区节点查看详情。", "mapHint", wrap=True)
        pane.addWidget(self.focus_help)
        layout.addWidget(detail)

    def set_rows(self, rows, selected):
        self.rows = rows
        self.freshness.setText("更新于 " + datetime.now().strftime("%H:%M:%S"))
        self.select(selected)

    def set_stale(self):
        self.freshness.setText("更新中断 · 上次数据" if self.rows is not None else "暂无法获取数据")

    def reset(self):
        self.rows = None
        self.selected = ""
        self.page_number = 0
        self.freshness.setText("等待数据")
        self.network.set_nodes(())
        self.page_group.hide()
        self.show_details()

    def select(self, key):
        self.selected = key
        if key:
            index = next((i for i, row in enumerate(self.rows or ()) if row["id"] == key), None)
            if index is not None:
                self.page_number = index // self.PER_PAGE
        self.render_network()
        self.show_details()

    def network_activated(self, key):
        self.community_selected.emit("" if key == "server" else key)

    def change_page(self, step):
        index = (self.page_number + step) * self.PER_PAGE
        if self.rows is not None and 0 <= index < len(self.rows):
            self.community_selected.emit(self.rows[index]["id"])

    def render_network(self):
        if self.rows is None:
            return
        page_count = max(1, (len(self.rows) + self.PER_PAGE - 1) // self.PER_PAGE)
        self.page_number = min(self.page_number, page_count - 1)
        start = self.page_number * self.PER_PAGE
        self.page_group.setVisible(page_count > 1)
        self.previous.setEnabled(self.page_number > 0)
        self.next.setEnabled(self.page_number + 1 < page_count)
        self.page_status.setText(f"{self.page_number + 1}/{page_count}")
        nodes = [Node("server", "共享后端", f"{len(self.rows)} 个社区", icon="server", kind="hub")]
        for row in self.rows[start:start + self.PER_PAGE]:
            if row["waiting"]:
                state, status = "waiting", f"{row['waiting']} 个待接单"
            elif row["active"]:
                state, status = "active", f"{row['active']} 个跟进中"
            else:
                count = row["families_online"] + row["carers_online"]
                state, status = ("online", f"{count} 个在线") if count else ("offline", "暂无终端在线")
            nodes.append(Node(row["id"], row["name"], status, state, status, kind="orb"))
        self.network.set_nodes(nodes, self.selected or "server")

    def show_details(self):
        selected = next((row for row in self.rows or () if row["id"] == self.selected), None)
        rows = [selected] if selected else self.rows or []
        keys = ("families", "families_online", "carers", "carers_online", "waiting", "active")
        totals = {key: sum(row[key] for row in rows) for key in keys}
        self.focus_title.setText(selected["name"] if selected else "全部社区")
        self.scope.setText("已选社区" if selected else f"{len(rows)} 个社区" if self.rows is not None else "等待数据")
        self.family.set_count(totals["families_online"], totals["families"])
        self.care.set_count(totals["carers_online"], totals["carers"])
        self.calls.set_counts(totals if self.rows is not None else None)
        self.focus_help.setText("点共享后端返回全局概况。" if selected else "点选社区节点查看详情。")


def family_online(row, observed_at):
    last_seen = row.get("last_seen")
    return not row["revoked"] and last_seen is not None and last_seen > observed_at - ONLINE_SECONDS


class CommunityOverview(QWidget):
    open_case = Signal(str)

    def __init__(self):
        super().__init__()
        self.setStyleSheet(STYLE)
        self.setAccessibleName("社区概况")
        self.snapshot = None
        self.selection = None
        self.collapsed = set()
        self.case_rows = None
        self.highlighted_case = ""
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        map_panel, map_layout = frame("mapShell", margins=(1, 1, 1, 1), spacing=0)
        tools, tools_layout = frame("", False, (15, 10, 13, 10))
        tools_layout.addWidget(text("终端与护理", "overviewTitle"))
        tools_layout.addStretch()
        self.search = QLineEdit()
        self.search.setObjectName("nodeSearch")
        self.search.setAccessibleName("查找家庭或护理人员")
        self.search.setPlaceholderText("查找家庭或护理人员")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(218)
        self.search.textChanged.connect(self.render)
        tools_layout.addWidget(self.search)
        map_layout.addWidget(tools)
        self.tree = CommunityTree()
        self.tree.activated.connect(self.select_node)
        self.tree_scroll = scroll_area(self.tree)
        map_layout.addWidget(self.tree_scroll, 1)
        self.freshness = text("等待社区数据", "overviewSub")
        self.freshness.setContentsMargins(15, 7, 12, 8)
        map_layout.addWidget(self.freshness)
        layout.addWidget(map_panel, 1)

        side, side_layout = frame("inspector", margins=(1, 1, 1, 1), spacing=0)
        side.setFixedWidth(253)
        content = QWidget()
        content.setObjectName("overviewRail")
        rail = QVBoxLayout(content)
        rail.setContentsMargins(14, 13, 14, 9)
        rail.setSpacing(8)
        rail.addWidget(text("护理呼叫", "overviewTitle"))
        self.calls = CallCounts()
        rail.addWidget(self.calls)
        self.case_list = QVBoxLayout()
        self.case_list.setSpacing(6)
        rail.addLayout(self.case_list)
        self.all_cases = button("打开呼叫工作台", lambda: self.open_case.emit(""), "railAction")
        rail.addWidget(self.all_cases)

        separator = QFrame()
        separator.setFrameShape(QFrame.Shape.HLine)
        separator.setStyleSheet("color: #d6e4dd;")
        rail.addWidget(separator)
        self.node_title = text("节点详情", "nodeTitle", wrap=True)
        self.node_details = text("点选家庭或护理人员。", "mapHint", wrap=True)
        rail.addWidget(self.node_title)
        rail.addWidget(self.node_details)
        self.node_case = button("查看该户呼叫", lambda: self.open_case.emit(self.highlighted_case), "railAction")
        self.node_case.hide()
        rail.addWidget(self.node_case)
        rail.addStretch()
        side_layout.addWidget(scroll_area(content), 1)
        layout.addWidget(side)
        self.update_call_links(())

    def reset(self):
        self.snapshot = None
        self.selection = None
        self.collapsed.clear()
        self.search.clear()
        self.tree_scroll.verticalScrollBar().setValue(0)
        self.render()

    def set_snapshot(self, snapshot):
        self.snapshot = snapshot
        self.freshness.setText("更新于 " + datetime.now().strftime("%H:%M:%S"))
        self.render()

    def set_stale(self):
        self.freshness.setText("更新中断 · 上次数据" if self.snapshot else "暂无法获取社区数据")

    def select_node(self, key):
        if key in ("family", "care"):
            if key in self.collapsed:
                self.collapsed.remove(key)
            else:
                self.collapsed.add(key)
            if self.selection and self.selection.startswith(key + ":"):
                self.selection = None
        else:
            self.selection = None if key == "community" or self.selection == key else key
        self.render()

    def render(self, _query=""):
        if not self.snapshot:
            self.tree.set_tree(None, (), None, "")
            self.freshness.setText("等待社区数据")
            self.calls.set_counts(None)
            self.update_call_links(())
            self.show_node()
            return

        snapshot = self.snapshot
        summary = snapshot["summary"]
        observed_at = snapshot.get("observed_at", datetime.now().timestamp())
        active = [case for case in snapshot["cases"] if case["state"] in ("waiting", "claimed")]
        family_cases = {case["device_id"]: case for case in active}
        care_cases = {}
        for case in active:
            if case["state"] == "claimed":
                care_cases[case["assignee"]] = care_cases.get(case["assignee"], 0) + 1

        self.calls.set_counts(summary)
        self.update_call_links(active)
        root = Node("community", snapshot["community_name"], "社区服务", kind="root")
        query = self.search.text().strip().casefold()
        groups, selected_row = [], None
        for kind, caption, rows in (("family", "家庭终端", snapshot["families"]), ("care", "护理人员", snapshot["carers"])):
            matching = []
            for row in rows:
                key = f"{kind}:{row['id']}"
                detail = row["location"] if kind == "family" else f"{care_cases.get(row['id'], 0)} 个跟进呼叫"
                case = family_cases.get(row["id"]) if kind == "family" else None
                state, status = self.node_status(row, kind, observed_at, case)
                if key == self.selection:
                    selected_row = row, kind, status, case, detail, observed_at
                if query and query not in f"{row['name']} {row.get('location', '')} {status}".casefold():
                    continue
                annotation = f"{detail} · 互动 {row.get('interactions', 0)} 次" if kind == "family" else detail
                matching.append(Node(key, row["name"], annotation, state, status, kind))
            expanded = kind not in self.collapsed or bool(query)
            count = (f"{len(matching)} 个匹配" if query else
                     f"{summary['families_online']}/{summary['families']} 在线" if kind == "family" else
                     f"{summary['carers_online']}/{summary['carers']} 在线")
            branch = Node(kind, caption, count, "online" if expanded else "offline", icon=kind, kind="branch")
            groups.append((branch, matching if expanded else ()))
        self.tree.set_tree(root, groups, self.selection, "没有匹配项" if query else "尚未登记")
        self.show_node(*(selected_row or ()))

    @staticmethod
    def node_status(row, kind, observed_at, case):
        if row["revoked"]:
            return "retired", "已撤销"
        if kind == "family":
            if case:
                return ("waiting", "待接单") if case["state"] == "waiting" else ("active", "跟进中")
            connected = family_online(row, observed_at)
            if not connected and row.get("last_seen") is None:
                return "offline", "未连接"
        else:
            if not row.get("device"):
                return "offline", "待登记"
            connected = row["online"]
        return ("online", "在线") if connected else ("offline", "离线")

    def show_node(self, row=None, kind="", status="", case=None, detail="", observed_at=0):
        if row is None:
            self.node_title.setText("节点详情")
            self.node_details.setText("点选家庭或护理人员。")
        else:
            last_seen = row.get("last_seen")
            when = datetime.fromtimestamp(last_seen).strftime("%m-%d %H:%M") if last_seen is not None else "尚未连接"
            self.node_title.setText(row["name"])
            summary = [f"{status} · {detail}", "最近连接 " + when]
            if kind == "family":
                summary.insert(1, f"累计语音互动 {row.get('interactions', 0)} 次")
                if case:
                    summary.append("家庭端" + ("在线" if family_online(row, observed_at) else "离线"))
                    if case.get("assignee_name"):
                        summary.append("护理人员 " + case["assignee_name"])
            else:
                summary.extend(row[key] for key in ("shift", "service_focus") if row.get(key))
            self.node_details.setText("\n".join(summary))
        self.highlighted_case = case["id"] if case else ""
        self.node_case.setVisible(bool(case))

    def update_call_links(self, active):
        first = active[:2]
        rows = tuple((case["id"], case["name"], case["location"], case["state"]) for case in first)
        state = (rows, self.snapshot is not None)
        if state == self.case_rows:
            return
        self.case_rows = state
        while self.case_list.count():
            widget = self.case_list.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        if not rows:
            self.case_list.addWidget(text("当前没有进行中的呼叫。" if self.snapshot else "等待呼叫数据", "mapHint", wrap=True))
        for key, name, location, state in rows:
            status = "待接单" if state == "waiting" else "跟进中"
            display = name if len(name) <= 11 else name[:10] + "…"
            control = button(f"{display}  /  {status}", lambda checked=False, case=key: self.open_case.emit(case), "caseLink")
            control.setProperty("following", state == "claimed")
            control.setToolTip(f"{name} · {location} · {status}")
            self.case_list.addWidget(control)
