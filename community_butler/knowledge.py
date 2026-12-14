from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from .charts import MapCanvas, Node, stroke
from .memory import family_name_statement
from .overview import STYLE, button, frame, scroll_area, text


PAGE_SIZE = 8
KIND = {"fact": "档案", "self_report": "自述", "plan": "计划", "reported": "转述", "overlap": "多人语音"}
SOURCE = {"admin": "人工录入", "voice": "语音记录"}


class MemoryCanvas(MapCanvas):
    """Clickable household, resident and evidence nodes on three stable columns."""

    def __init__(self):
        super().__init__()
        self.setAccessibleName("家庭、居民与记忆关系")
        self.setMinimumWidth(440)
        self.columns = ((), (), ())
        self.links = ()

    def populate(self, columns, links, selected):
        columns = tuple(tuple(column) for column in columns)
        if columns == self.columns and links == self.links and selected == self.selection:
            return
        self.columns, self.links = columns, links
        rows = max((len(column) for column in columns), default=0)
        self.setMinimumHeight(max(260, 58 + rows * 57))
        self.set_nodes((node for column in columns for node in column), selected)
        self.position_nodes()
        self.update()

    def position_nodes(self):
        available = self.width() - 28
        first = int(available * .25)
        second = int(available * .29)
        widths = (first - 8, second - 8, available - first - second - 28)
        starts = (10, 10 + first + 10, 10 + first + second + 22)
        for col, (start, width, column) in enumerate(zip(starts, widths, self.columns)):
            for row, node in enumerate(column):
                self.nodes[node.key].setGeometry(start, 5 + row * 57 + (0 if col == 2 else 33), width, 49)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#eff6f3"))
        focus = {self.selection}
        for origin, target in reversed(self.links):
            if target in focus:
                focus.add(origin)
        for origin, target in self.links:
            left, right = self.nodes[origin].geometry(), self.nodes[target].geometry()
            x1, y1 = float(left.right()), float(left.center().y())
            x2, y2 = float(right.left()), float(right.center().y())
            dx = (x2 - x1) * 0.52
            curve = QPainterPath(QPointF(x1, y1))
            curve.cubicTo(x1 + dx, y1, x2 - dx, y2, x2, y2)
            selected = target in focus
            pen = QPen(QColor("#1c7565" if selected else "#a8c6ba"), 2.2 if selected else 1.2)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(curve)


class KnowledgeGraph(QWidget):
    requested = Signal(object, int)
    open_record = Signal(str)
    UNGROUPED = "ungrouped"
    UNASSIGNED = "unassigned"

    def __init__(self):
        super().__init__()
        self.setStyleSheet(STYLE + """
QListWidget#householdIndex { background: white; border: 0; padding: 2px; }
QListWidget#householdIndex::item { padding: 6px 4px 6px 5px; border-radius: 6px; font-size: 12px; }
QListWidget#householdIndex::item:selected { background: #dceee6; color: #17483e; }
QListWidget#householdIndex QScrollBar:vertical { background: #edf4f0; width: 7px; }
QListWidget#householdIndex QScrollBar::handle:vertical { background: #abc3ba; min-height: 24px; border-radius: 3px; }
QListWidget#householdIndex QScrollBar::sub-line:vertical, QListWidget#householdIndex QScrollBar::add-line:vertical { height: 0; }
QLabel#graphColumn { color: #456861; font-weight: 700; font-size: 12px; }
""")
        self.households = []
        self.members = []
        self.member = None
        self.household = None
        self.records = {}
        self.selected_record = None
        self.show_household = False
        self.offset, self.total = 0, 0
        self.loading = False
        self.loaded = False
        self.error_message = ""
        self.index_state = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(11)
        navigator, menu = frame("inspector", margins=(9, 10, 9, 8))
        navigator.setFixedWidth(167)
        self.search = QLineEdit()
        self.search.setObjectName("nodeSearch")
        self.search.setPlaceholderText("搜家庭或居民")
        self.search.setAccessibleName("搜家庭或居民")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.update_index)
        menu.addWidget(self.search)
        self.index = QListWidget()
        self.index.setObjectName("householdIndex")
        self.index.setAccessibleName("家庭索引")
        self.index.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.index.currentItemChanged.connect(self.choose_household)
        menu.addWidget(self.index, 1)
        layout.addWidget(navigator)

        body, main = frame("mapShell", margins=(1, 1, 1, 1), spacing=0)
        header, header_row = frame("mapHeading", False, (12, 8, 10, 8))
        header_row.addWidget(text("家庭记忆图谱", "mapTitle"))
        header_row.addStretch()
        self.resident_picker = QComboBox()
        self.resident_picker.setAccessibleName("当前居民")
        self.resident_picker.setMaximumWidth(146)
        self.resident_picker.currentIndexChanged.connect(self.pick_member)
        header_row.addWidget(self.resident_picker)
        main.addWidget(header)
        headings, columns = frame("", False, (13, 7, 10, 7))
        for title, width in (("家庭", 25), ("居民", 29), ("记忆与关系", 46)):
            columns.addWidget(text(title, "graphColumn"), width)
        main.addWidget(headings)
        self.canvas = MemoryCanvas()
        self.canvas.activated.connect(self.node_clicked)
        main.addWidget(scroll_area(self.canvas), 1)
        footer, row = frame("", False, (11, 4, 9, 6))
        self.page_status = text("请选择家庭", "overviewSub")
        self.page_status.setMinimumWidth(130)
        row.addWidget(self.page_status, 1)
        self.previous = button("上一页", lambda: self.navigate(-PAGE_SIZE), "railAction")
        self.next = button("下一页", lambda: self.navigate(PAGE_SIZE), "railAction")
        row.addWidget(self.previous)
        row.addWidget(self.next)
        main.addWidget(footer)
        layout.addWidget(body, 1)

        detail, pane = frame("inspector", margins=(12, 11, 12, 9), spacing=7)
        detail.setFixedWidth(218)
        pane.addWidget(text("证据与档案", "overviewTitle"))
        detail_body = QWidget()
        detail_body.setObjectName("overviewRail")
        info = QVBoxLayout(detail_body)
        info.setContentsMargins(0, 0, 0, 0)
        self.detail_title = text("家庭或居民", "nodeTitle", wrap=True)
        self.detail_text = text("点选节点查看档案或证据。", "mapHint", wrap=True)
        info.addWidget(self.detail_title)
        info.addWidget(self.detail_text)
        self.detail_metadata = text("", "overviewSub", wrap=True)
        info.addWidget(self.detail_metadata)
        self.edit_record = button("查看或修订…", self.edit_selected, "railAction")
        self.edit_record.hide()
        info.addWidget(self.edit_record)
        info.addStretch()
        pane.addWidget(scroll_area(detail_body), 1)
        layout.addWidget(detail)
        self.render()

    def set_directory(self, households, members):
        self.households, self.members = households, members
        self.update_index()

    def clear(self):
        self.household = self.member = None
        self.records.clear()
        self.households, self.members = [], []
        self.offset = self.total = 0
        self.loading = self.loaded = False
        self.error_message = ""
        self.selected_record = None
        self.show_household = False
        self.index_state = None
        for control in (self.search, self.index, self.resident_picker):
            control.blockSignals(True)
            control.clear()
            control.blockSignals(False)
        self.render()

    def update_index(self, _query=""):
        query = self.search.text().strip().casefold()
        located = {}
        for member in self.members:
            located.setdefault(member.get("household_id") or self.UNGROUPED, []).append(member)
        rows = []
        for device in self.households:
            key = device["id"]
            matching = " ".join([device["name"], device["location"], *(m["name"] for m in located.get(key, ()))])
            if query in matching.casefold():
                rows.append((key, device["name"], device["location"], len(located.get(key, ()))))
        if located.get(self.UNGROUPED) and (not query or query in "未绑定家庭" or any(
                query in member["name"].casefold() for member in located[self.UNGROUPED])):
            rows.append((self.UNGROUPED, "未绑定家庭", "", len(located[self.UNGROUPED])))
        if not query or query in "待归属记忆":
            rows.append((self.UNASSIGNED, "待归属记忆", "", 0))
        state = tuple(rows)
        if state != self.index_state:
            self.index_state = state
            self.index.blockSignals(True)
            self.index.clear()
            chosen = 0 if rows else -1
            for index, (key, name, location, count) in enumerate(rows):
                item = QListWidgetItem(f"{name}  ·  {count}人" if key != self.UNASSIGNED else name)
                item.setToolTip(location or name)
                item.setData(Qt.ItemDataRole.UserRole, key)
                self.index.addItem(item)
                if key == self.household:
                    chosen = index
            self.index.setCurrentRow(chosen)
            self.index.blockSignals(False)
        if self.index.currentItem() is not None:
            self.choose_household(self.index.currentItem())
        elif self.household is not None:
            self.choose_household(None)

    def choose_household(self, item, _previous=None):
        key = item.data(Qt.ItemDataRole.UserRole) if item else None
        changed = key != self.household
        self.household = key
        occupants = [member for member in self.members if key not in (None, self.UNASSIGNED)
                     and (member.get("household_id") or self.UNGROUPED) == key]
        options = [(member["name"], member["id"]) for member in occupants]
        picker = self.resident_picker
        if options != [(picker.itemText(i), picker.itemData(i)) for i in range(picker.count())]:
            picker.blockSignals(True)
            picker.clear()
            for name, member_id in options:
                picker.addItem(name, member_id)
            picker.setCurrentIndex(max(0, picker.findData(self.member)))
            picker.blockSignals(False)
        selected = picker.currentData()
        picker.setVisible(bool(options))
        if changed or selected != self.member:
            self.member = selected
            self.show_household = False
            self.navigate(0, reset=True)
        else:
            self.render()

    def pick_member(self, _index):
        self.member = self.resident_picker.currentData()
        self.show_household = False
        self.navigate(0, reset=True)

    def focus_member(self, member):
        self.search.clear()
        household = member.get("household_id") or self.UNGROUPED
        for index in range(self.index.count()):
            if self.index.item(index).data(Qt.ItemDataRole.UserRole) == household:
                self.index.setCurrentRow(index)
                break
        index = self.resident_picker.findData(member["id"])
        if index >= 0:
            self.resident_picker.blockSignals(True)
            self.resident_picker.setCurrentIndex(index)
            self.resident_picker.blockSignals(False)
            self.pick_member(index)

    def navigate(self, delta, *, reset=False):
        self.offset = 0 if reset else self.offset + delta
        self.records.clear()
        self.selected_record = None
        self.loading = self.member is not None or self.household == self.UNASSIGNED
        self.loaded = False
        self.error_message = ""
        self.render()
        if self.loading:
            self.requested.emit(self.member, self.offset)

    def refresh(self):
        if self.member is not None or self.household == self.UNASSIGNED:
            self.navigate(0)

    def show_page(self, result):
        self.total = result["total"]
        if self.offset and self.offset >= self.total:
            self.offset = PAGE_SIZE * max(0, (self.total - 1) // PAGE_SIZE)
            self.refresh()
            return
        self.loading = False
        self.loaded = True
        self.records = {record["id"]: record for record in result["records"]}
        self.render()

    def show_error(self):
        self.loading = False
        self.error_message = "暂时无法载入记忆。"
        self.render()

    def node_clicked(self, key):
        if key.startswith("record:"):
            self.show_household = False
            self.selected_record = key[7:]
            self.render()
        elif key.startswith("member:"):
            self.show_household = False
            self.resident_picker.setCurrentIndex(self.resident_picker.findData(key[7:]))
            self.selected_record = None
            self.render()
        else:
            self.show_household = key == "root"
            self.selected_record = None
            self.render()

    def edit_selected(self):
        if self.selected_record:
            self.open_record.emit(self.selected_record)

    def render(self):
        root = next((row for row in self.households if row["id"] == self.household), None)
        root_name = root["name"] if root else "待归属" if self.household == self.UNASSIGNED else "未绑定家庭"
        first = [Node("root", root_name, root["location"] if root else "", icon="family", kind="root")] if self.household else []
        residents = [Node(f"member:{self.resident_picker.itemData(index)}", self.resident_picker.itemText(index),
                          "当前居民" if index == self.resident_picker.currentIndex() else "同户居民", icon="care")
                     for index in range(self.resident_picker.count())]
        if self.household == self.UNASSIGNED:
            residents = [Node("unknown", "身份待定", "未绑定居民", icon="care")]
        current = f"member:{self.member}" if self.member else "unknown"
        evidence = []
        for key, record in self.records.items():
            fact = family_name_statement(record["text"])
            title = f"{fact.relation} · {fact.name}" if fact else KIND.get(record["kind"], "记忆") + " · " + record["text"]
            state = "online" if record["confirmed"] else "waiting"
            evidence.append(Node(f"record:{key}", title, SOURCE.get(record["source"], record["source"]),
                                 state, "已核实" if record["confirmed"] else "待核实"))
        links = tuple([("root", node.key) for node in residents] + [(current, node.key) for node in evidence])
        selected = f"record:{self.selected_record}" if self.selected_record else "root" if self.show_household else current
        self.canvas.populate((first, residents, evidence), links, selected)
        self.previous.setEnabled(self.loaded and self.offset > 0)
        self.next.setEnabled(self.loaded and self.offset + PAGE_SIZE < self.total)
        self.page_status.setText(
            self.error_message or ("正在载入…" if self.loading else
                                   f"{self.offset + 1}–{self.offset + len(self.records)} / {self.total} 条"
                                   if self.loaded and self.records else
                                   "暂无记录" if self.loaded else "请选择家庭及居民"))
        self.show_details(root)

    def show_details(self, root):
        record = self.records.get(self.selected_record)
        member = next((row for row in self.members if row["id"] == self.member), None)
        if record:
            fact = family_name_statement(record["text"])
            title = f"{fact.relation} · {fact.name}" if fact else KIND.get(record["kind"], "记忆")
            captured = datetime.fromtimestamp(record["captured"]).strftime("%Y-%m-%d %H:%M")
            status = "已核实" if record["confirmed"] else "待核实"
            meta = [status, SOURCE.get(record["source"], record["source"]), captured]
            if record["location"]:
                meta.append(record["location"])
            details = record["text"]
        elif member and not self.show_household:
            title, details, meta = member["name"], member["profile"] or "还未填写居民档案。", ["居民档案"]
        elif root:
            title, details, meta = root["name"], root["location"], ["家庭端"]
        else:
            title, details, meta = "待归属记忆", "点选记录查看原文和来源。", []
        self.detail_title.setText(title)
        self.detail_text.setText(details)
        self.detail_metadata.setText("\n".join(meta))
        self.edit_record.setVisible(record is not None)
