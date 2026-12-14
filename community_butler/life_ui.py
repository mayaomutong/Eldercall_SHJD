"""Native resident history editor and reviewed spreadsheet intake."""
import csv
import io
from html import escape
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QMessageBox,
    QPlainTextEdit, QPushButton, QScrollArea, QTabWidget, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from .charts import Node
from .knowledge import MemoryCanvas
from .life import CATEGORIES, SOURCES, ZONE

ROSTER = {"建档编号": "roster_code", "居民称呼": "resident_name"}
FIELDS = {"居民编号": "member_id", "内容": "text", "发生时间": "happened", "类别": "category",
          "来源": "origin", "相关人物": "person", "地点": "place", "失效日期": "until_date"}


def parse_sheet(raw, member, file=False):
    raw = raw.lstrip("\ufeff")
    first = raw.partition("\n")[0]
    if not file and "\t" not in raw and not first.startswith(("居民编号,", "内容,", "建档编号,")):
        rows = [{"member_id": member, "text": line.strip()} for line in raw.splitlines() if line.strip()]
    else:
        data = csv.reader(io.StringIO(raw), delimiter="\t" if "\t" in first else ",", strict=True)
        header = [s.strip() for s in next(data, [])]
        enroll = set(ROSTER).issubset(header)
        mapping = {**FIELDS, **ROSTER} if enroll else FIELDS
        if ("内容" not in header and not enroll) or len(set(header)) != len(header) or set(header) - mapping.keys():
            raise ValueError("请保留模板表头，至少需要“内容”列")
        if enroll and "居民编号" in header:
            raise ValueError("建档模板不能同时包含居民编号")
        if file and not enroll and "居民编号" not in header:
            raise ValueError("CSV 文件需要居民编号列")
        rows = []
        for n, values in enumerate(data, 2):
            if not any(s.strip() for s in values):
                continue
            if len(values) != len(header):
                raise ValueError(f"第 {n} 行列数不一致")
            row = {mapping[h]: v.strip() for h, v in zip(header, values) if v.strip()}
            if enroll:
                if not row.get("roster_code") or not row.get("resident_name"):
                    raise ValueError(f"第 {n} 行请填写建档编号及称呼")
                rows.append(row)
                continue
            if "text" not in row or ("居民编号" in header and "member_id" not in row):
                raise ValueError(f"第 {n} 行缺少居民编号或内容")
            row.setdefault("member_id", member)
            rows.append(row)
    if any(not r.get("member_id") and not r.get("roster_code") for r in rows):
        raise ValueError("暂无居民，请先用建档模板导入")
    if not 1 <= len(rows) <= 500:
        raise ValueError("每次可导入 1 至 500 条有效记录")
    return rows


def action(title, fn, primary=False):
    b = QPushButton(title)
    b.setAutoDefault(False)
    b.setProperty("accent", primary)
    b.clicked.connect(lambda: fn())
    return b


def line(layout, *items):
    bar = QHBoxLayout()
    for item in items:
        if item is None:
            bar.addStretch()
        else:
            bar.addWidget(item)
    layout.addLayout(bar)


def event_date(row):
    return row["happened"] or datetime.fromtimestamp(row["captured"], ZONE).strftime("%Y-%m-%d 录入")


class LifeDialog(QDialog):
    def __init__(self, owner, member_id, focus=""):
        super().__init__(owner)
        self.owner, self.focus = owner, focus
        self.current = self.pending = None
        self.rows = []
        self.setWindowTitle("个人生活史")
        self.resize(1020, 690)
        self.setStyleSheet("""
            QDialog, QTabWidget::pane {background:#f3f7f6; border:0}
            QLabel,QCheckBox {color:#294943; background:transparent; font-size:14px}
            QLineEdit,QPlainTextEdit,QListWidget,QComboBox,QTableWidget,QComboBox QAbstractItemView {
                color:#153b34; background:white; selection-background-color:#d7eee7;
                selection-color:#105749; border:1px solid #d2e3dc; border-radius:7px; padding:6px; font-size:15px}
            QListWidget::item {padding:9px; border-bottom:1px solid #ecf2ef}
            QListWidget::item:selected {background:#e0f3ed;color:#105749}
            QPushButton,QTabBar::tab {background:white; color:#246454; padding:8px 13px;
                border:1px solid #d2e3dc; border-radius:7px; margin:2px; font-size:14px}
            QPushButton[accent=true],QTabBar::tab:selected {background:#116856;color:white}
            QPushButton:disabled {background:#edf2f1;color:#738d87}
            QHeaderView::section {background:#e4efeb;color:#22453d;padding:6px;border:none}
        """)
        box = QVBoxLayout(self)
        box.setContentsMargins(22, 16, 22, 16)
        title = QLabel("个人生活史")
        title.setStyleSheet("font-size:23px;font-weight:bold")
        self.who = QComboBox()
        for m in owner.member_rows:
            self.who.addItem(f"{m['name']}   ·   {m['id']}", m["id"])
        self.who.setCurrentIndex(self.who.findData(member_id))
        line(box, title, None, self.who, action("关闭", self.close))
        self.tabs = QTabWidget()
        box.addWidget(self.tabs, 1)
        page = QWidget()
        self.tabs.addTab(page, "时间线与核实")
        split = QHBoxLayout(page)
        left = QVBoxLayout()
        split.addLayout(left, 4)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜内容、人物或地点")
        self.search.returnPressed.connect(self.reload)
        self.review = QCheckBox("仅待核实")
        self.review.toggled.connect(self.render)
        line(left, self.search, action("搜索", self.reload), self.review)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left.addWidget(self.list)
        right = QVBoxLayout()
        split.addLayout(right, 5)
        self.state = QLabel()
        line(right, self.state, None, action("＋ 新记录", self.new))
        self.note = QPlainTextEdit()
        self.note.setPlaceholderText("写下一件经历，尽量保留本人的原话")
        right.addWidget(self.note, 1)
        self.category, self.origin = QComboBox(), QComboBox()
        self.category.addItems(["自动", *CATEGORIES])
        self.origin.addItems(SOURCES)
        line(right, self.category, self.origin, action("提取建议", self.suggest))
        form = QFormLayout()
        self.fields = {}
        for label, key in list(FIELDS.items())[2:]:
            if key in ("category", "origin"):
                continue
            edit = self.fields[key] = QLineEdit()
            form.addRow(label, edit)
        self.fields["happened"].setPlaceholderText("例如 1985 年春，或 YYYY-MM-DD")
        self.fields["until_date"].setPlaceholderText("可留空，填写后从该日起停用 YYYY-MM-DD")
        right.addLayout(form)
        self.confirmed = QCheckBox("已核实内容及归属")
        self.share = QCheckBox("本人已同意在独处、声纹通过时语音回忆")
        right.addWidget(self.confirmed)
        right.addWidget(self.share)
        self.index = QCheckBox("已另获授权，允许本机图数据库分析本条记录")
        right.addWidget(self.index)
        self.remove = action("删除", self.delete)
        self.save = action("保存记录", self.submit, True)
        line(right, self.remove, None, self.save)
        graph = QWidget()
        self.tabs.addTab(graph, "人物与地点")
        stack = QVBoxLayout(graph)
        self.info = QLabel()
        self.prev = action("上一组", lambda: self.flip(-1))
        self.next = action("下一组", lambda: self.flip(1))
        line(stack, self.info, None, self.prev, self.next)
        area = QScrollArea()
        area.setWidgetResizable(True)
        self.canvas = MemoryCanvas()
        self.canvas.activated.connect(self.follow)
        area.setWidget(self.canvas)
        stack.addWidget(area)
        bulk = QWidget()
        self.tabs.addTab(bulk, "批量录入")
        panel = QVBoxLayout(bulk)
        line(panel, QLabel("粘贴带表头的表格，或为当前居民每行写一件事。"), None,
             action("新居民模板", lambda: self.template(True)), action("已有居民模板", self.template), action("选择 CSV", self.open_file))
        self.raw = QPlainTextEdit()
        self.raw.setPlaceholderText("表格列名  ·  " + "   ".join(FIELDS))
        self.raw.setMaximumHeight(135)
        self.raw.textChanged.connect(self.invalidate)
        panel.addWidget(self.raw)
        self.commit = action("确认导入", self.apply, True)
        line(panel, QLabel("默认待核实，仅社区可见。每批最多 500 条。"), None,
             action("预览与查重", self.preview), self.commit)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["处理", "居民", "发生时间", "类别", "来源", "内容"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setColumnWidth(1, 185)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        panel.addWidget(self.table)
        self.message = QLabel()
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        box.addWidget(self.message)
        self.list.currentRowChanged.connect(self.select)
        self.who.currentIndexChanged.connect(self.switch)
        self.invalidate()
        self.new()
        if not member_id:
            self.tabs.setCurrentIndex(2)
            self.tabs.setTabEnabled(0, False)
            self.tabs.setTabEnabled(1, False)

    def call(self, method, path, data, done):
        api = self.owner.api
        self.tabs.setEnabled(False)
        self.who.setEnabled(False)
        self.message.setText("正在处理…")

        def finish(callback, result):
            if self.owner.life_dialog is self:
                self.tabs.setEnabled(True)
                self.who.setEnabled(True)
                self.message.clear()
                callback(result)

        self.owner.run_job(lambda: api.call(method, path, data, timeout=30),
                           lambda r: finish(done, r), label="",
                           on_error=lambda e: finish(self.message.setText, str(e)[:220]))

    def switch(self):
        self.search.clear()
        self.raw.clear()
        self.invalidate()
        self.new()
        self.reload()

    def reload(self, notice=""):
        def show(data):
            self.rows = data["rows"]
            if not self.search.text():
                self.rows.sort(key=lambda r: re.sub(r"\D", "", event_date(r))[:8].ljust(8, "0"), reverse=True)
            self.render()
            self.message.setText(notice or f"共 {len(self.rows)} 条记录  ·  未注明发生时间时按录入日期展示")
        self.call("GET", "/admin/life/" + self.who.currentData() + "?" +
                  urlencode({"q": self.search.text()}), None, show)

    def render(self):
        self.visible = [r for r in self.rows if not self.review.isChecked() or not r["confirmed"]]
        self.list.blockSignals(True)
        self.list.clear()
        index = 0
        for i, r in enumerate(self.visible):
            state = "待核实" if not r["confirmed"] else "已核实" if r["active"] else "未生效或过期"
            if r["id"] == self.focus:
                index = i
            brief = " ".join(r["text"].split())
            self.list.addItem(f"{event_date(r)}    ·    {r['category']}    ·    {state}\n{brief[:24]}")
        self.focus = ""
        self.list.blockSignals(False)
        self.graph_page = index // 12
        self.flip(0)
        if self.visible:
            self.list.setCurrentRow(index)
        else:
            self.new()

    def flip(self, delta):
        self.graph_page += delta
        start = self.graph_page * 12
        self.prev.setEnabled(start > 0)
        self.next.setEnabled(start + 12 < len(self.visible))
        nodes, links, groups = [], [], {}
        for r in self.visible[start:start+12]:
            state = "待核实" if not r["confirmed"] else "已核实" if r["active"] else "未生效或过期"
            brief = " ".join(r["text"].split())
            nodes.append(Node(r["id"], brief, event_date(r), status=state,
                              state="online" if r["active"] else "offline"))
            relations = list(r["links"].items()) + [("待核实关联", s) for s in r.get("suggestions", []) if s not in r["links"].values()]
            for key, value in relations or [("类别", r["category"])]:
                code = key + "/" + value
                groups[code] = Node(code, value, key)
                links.append((code, r["id"]))
        self.info.setText(f"第 {self.graph_page+1} 组，共 {len(self.visible)} 条  ·  点右侧查看原文，同名仅表示文字相同。")
        root = Node("resident", self.who.currentText().split("   ·")[0], "当前居民", icon="care")
        self.canvas.populate(([root], list(groups.values()), nodes),
                             tuple([("resident", k) for k in groups] + links), "")

    def follow(self, key):
        for i, row in enumerate(self.visible):
            if row["id"] == key:
                self.list.setCurrentRow(i)
                self.tabs.setCurrentIndex(0)
                break

    def new(self):
        self.list.setCurrentRow(-1)
        self.select(-1)
        self.note.setFocus()

    def select(self, index):
        if index >= 0 and index // 12 != self.graph_page:
            self.graph_page = index // 12
            self.flip(0)
        self.current = self.visible[index] if index >= 0 else None
        r = self.current or {}
        self.state.setText("新记录" if not r else f"修订  ·  第 {r['version']} 版  ·  {r['origin']}")
        self.note.setPlainText(r.get("text", ""))
        self.category.setCurrentText(r.get("category", "自动"))
        self.origin.setCurrentIndex(0)
        if r:
            self.origin.setCurrentText(r["origin"] if r["origin"] in SOURCES else "档案资料")
        for key, edit in self.fields.items():
            relation = {"person": "人物", "place": "地点"}.get(key)
            edit.setText(r.get("links", {}).get(relation, "") if relation else r.get(key, ""))
        self.confirmed.setChecked(bool(r.get("confirmed")))
        self.share.setChecked(r.get("visibility") == "self")
        self.index.setChecked(bool(r.get("index_consent")))
        self.remove.setEnabled(bool(r))
        self.save.setText("保存修订" if r else "保存记录")

    def suggest(self):
        def show(data):
            self.category.setCurrentText(data["category"])
            for key in ("person", "place", "happened"):
                if data.get(key) and not self.fields[key].text():
                    self.fields[key].setText(data[key])
            self.message.setText(data["method"] + "  ·  请核对后保存")
        self.call("POST", "/admin/life/suggest", {"text": self.note.toPlainText()}, show)

    def submit(self):
        text = self.note.toPlainText().strip()
        if not 1 <= len(text) <= 600:
            return self.message.setText("请输入 1 至 600 字")
        row = dict(member_id=self.who.currentData(), index_consent=self.index.isChecked(), text=text, origin=self.origin.currentText(),
                   category=self.category.currentText(), visibility="self" if self.share.isChecked() else "staff",
                   **{k: e.text() for k, e in self.fields.items()})
        confirmed = self.confirmed.isChecked()
        if self.current:
            self.focus = self.current["id"]
            self.call("PUT", "/admin/life/" + self.focus,
                      dict(row=row, version=self.current["version"], confirmed=confirmed), self.saved)
        else:
            self.call("POST", "/admin/life/import", dict(rows=[row], preview=False, confirmed=confirmed), self.saved)

    def saved(self, data):
        self.search.clear()
        self.review.setChecked(False)
        self.owner.refresh_memories()
        self.owner.refresh_knowledge()
        notice = f"新增 {data['count']} 条，跳过重复 {data['skipped']} 条" if "count" in data else "已更新"
        self.reload(notice)

    def delete(self):
        if QMessageBox.question(self, "删除记录", "删除原文、关联和修订历史？此操作无法撤销。",
                                defaultButton=QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.call("DELETE", f"/admin/memories/{self.current['id']}?version={self.current['version']}", None, self.saved)

    def template(self, enroll=False):
        path, _ = QFileDialog.getSaveFileName(self, "保存模板", "建档.csv" if enroll else "生活史.csv", "CSV (*.csv)")
        if path:
            try:
                with open(path, "w", newline="", encoding="utf-8-sig") as stream:
                    writer = csv.writer(stream)
                    if enroll:
                        writer.writerow([*ROSTER, *list(FIELDS)[1:]])
                        self.message.setText("每人一个唯一建档编号，例如 JD001。请勿使用身份证号。同一编号可填写多条经历。")
                        return
                    writer.writerow(FIELDS)
                    for m in self.owner.member_rows:
                        writer.writerow([m["id"]] + [""] * (len(FIELDS) - 1))
                self.message.setText("模板只包含编号。请删除不用的行，同一居民可复制编号填写多条。")
            except OSError:
                self.message.setText("无法保存，请检查目录权限")

    def invalidate(self):
        self.pending = None
        self.table.setRowCount(0)
        self.commit.setEnabled(False)

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择表格", "", "CSV (*.csv)")
        if path:
            self.raw.clear()
            self.invalidate()
            try:
                with Path(path).open("rb") as stream:
                    data = stream.read(2_000_001)
                if len(data) > 2_000_000:
                    raise ValueError("文件过大，请分批导入")
                self.preview(data.decode("utf-8-sig"))
            except (OSError, UnicodeError, ValueError):
                self.message.setText("请使用小于 2 MB 的 UTF-8 CSV 文件")

    def preview(self, csv_text=None):
        self.invalidate()
        try:
            rows = parse_sheet(csv_text if csv_text is not None else self.raw.toPlainText(),
                               self.who.currentData(), csv_text is not None)
        except (ValueError, csv.Error) as error:
            return self.message.setText(str(error))

        def show(data):
            self.pending = rows
            self.table.setRowCount(len(rows))
            for i, r in enumerate(data["rows"]):
                for j, value in enumerate(("重复" if r["duplicate"] else "新建居民" if r["created"] else "新增", r["name"], r["happened"],
                                           r["category"], r["origin"], r["text"])):
                    if j == 1:
                        value += " · " + (r.get("roster_code") or r["member_id"][:8])
                    item = QTableWidgetItem(value)
                    item.setToolTip("<p>" + escape(value) + "</p>")
                    self.table.setItem(i, j, item)
            self.message.setText(f"预计建档 {data['new_members']} 人，写入 {data['count']} 行，跳过重复 {data['skipped']} 条。请核对居民及来源。")
            self.commit.setEnabled(bool(data["count"]))
        self.call("POST", "/admin/life/import", {"rows": rows}, show)

    def apply(self):
        if self.pending:
            self.call("POST", "/admin/life/import", {"rows": self.pending, "preview": False}, self.applied)

    def applied(self, data):
        if data["new_members"] or not self.who.currentData():
            self.owner.refresh_members()
            QMessageBox.information(self, "导入结果", f"已建档 {data['new_members']} 人，写入 {data['count']} 行。请在居民档案中核对并绑定家庭。")
            self.accept()
            return
        self.invalidate()
        self.raw.clear()
        self.tabs.setCurrentIndex(0)
        self.saved(data)
