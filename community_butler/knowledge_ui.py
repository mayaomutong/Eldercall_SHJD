"""Community Information Service & Public Safety Education RAG Knowledge Base Panel."""
from __future__ import annotations

import time
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QPushButton, QSplitter, QTextEdit, QVBoxLayout, QWidget,
)

from .rag import ARTICLE_CATEGORIES


class KnowledgeBasePanel(QWidget):
    """Community Workbench maintenance console for RAG notices, activities, shops & safety education."""

    def __init__(self, workbench):
        super().__init__()
        self.host = workbench
        self.articles: list[dict] = []
        self.filtered: list[dict] = []
        self.selected: dict | None = None
        self.filter_category = "all"

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # Category filter strip + search + add
        top = QHBoxLayout()
        top.setSpacing(6)
        self.cat_group = QButtonGroup(self)
        for key, label_text in (("all", "全部"), *((k, v[0]) for k, v in ARTICLE_CATEGORIES.items())):
            pill = QPushButton(label_text)
            pill.setObjectName("filterPill")
            pill.setCheckable(True)
            pill.setChecked(key == "all")
            pill.setCursor(Qt.CursorShape.PointingHandCursor)
            pill.clicked.connect(lambda checked=False, c=key: self._set_category(c))
            self.cat_group.addButton(pill)
            top.addWidget(pill)
        top.addStretch()
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("搜索标题/内容/来源")
        self.search_box.setMaximumWidth(210)
        self.search_box.setClearButtonEnabled(True)
        self.search_box.textChanged.connect(self._render_list)
        top.addWidget(self.search_box)
        root.addLayout(top)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(12)

        # Left list
        left_card = QFrame()
        left_card.setObjectName("workspacePanel")
        left = QVBoxLayout(left_card)
        left.setContentsMargins(14, 12, 14, 12)
        left.setSpacing(8)
        lh = QHBoxLayout()
        lh.addWidget(QLabel("知识条目（RAG 语音检索源）"))
        lh.addStretch()
        new_btn = QPushButton("+ 新增条目")
        new_btn.setObjectName("primary")
        new_btn.clicked.connect(self.new_article)
        lh.addWidget(new_btn)
        left.addLayout(lh)

        self.article_list = QListWidget()
        self.article_list.currentRowChanged.connect(self._select_row)
        left.addWidget(self.article_list, 1)

        lf = QHBoxLayout()
        self.count_label = QLabel("0 条知识")
        self.count_label.setObjectName("subtle")
        lf.addWidget(self.count_label)
        lf.addStretch()
        ref_btn = QPushButton("刷新")
        ref_btn.clicked.connect(self.refresh)
        lf.addWidget(ref_btn)
        left.addLayout(lf)
        split.addWidget(left_card)

        # Right editor
        right_card = QFrame()
        right_card.setObjectName("workspacePanel")
        right = QVBoxLayout(right_card)
        right.setContentsMargins(16, 14, 16, 14)
        right.setSpacing(8)

        rh = QHBoxLayout()
        self.editor_title = QLabel("新增知识条目")
        self.editor_title.setObjectName("workspaceHeading")
        rh.addWidget(self.editor_title)
        rh.addStretch()
        self.promote_btn = QPushButton("📅 加入社区日历")
        self.promote_btn.setEnabled(False)
        self.promote_btn.clicked.connect(self.promote_to_schedule)
        rh.addWidget(self.promote_btn)
        right.addLayout(rh)

        form = QFormLayout()
        form.setSpacing(8)
        self.cat_box = QComboBox()
        for k, (name, _) in ARTICLE_CATEGORIES.items():
            self.cat_box.addItem(name, k)
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("例如：反诈防骗提醒 / 周三免费测血压")
        self.source_edit = QLineEdit("社区服务中心")
        self.time_edit = QLineEdit()
        self.time_edit.setPlaceholderText("活动时间或有效期说明，如：本周三 09:00–11:30")
        self.loc_edit = QLineEdit()
        self.loc_edit.setPlaceholderText("活动地点或商户地址")
        self.part_edit = QLineEdit()
        self.part_edit.setPlaceholderText("参与方式，如：直接前往或语音呼叫护工陪同")
        self.summary_edit = QTextEdit()
        self.summary_edit.setMaximumHeight(74)
        self.summary_edit.setPlaceholderText("适老语音播报摘要（建议 60–90 字，小刘会直接用这段清晰念给老人听）")
        self.content_edit = QTextEdit()
        self.content_edit.setPlaceholderText("详细权威内容（公安/消防/街道原文或社区通知详情）")
        self.valid_days = QComboBox()
        for lbl, days in (("长期有效（安全常识）", 0), ("7 天有效", 7), ("14 天有效", 14), ("30 天有效", 30), ("90 天有效", 90)):
            self.valid_days.addItem(lbl, days)
        self.broadcast_cb = QCheckBox("纳入定期安全/活动语音播报池")

        form.addRow("分类", self.cat_box)
        form.addRow("标题", self.title_edit)
        form.addRow("权威来源", self.source_edit)
        form.addRow("时间说明", self.time_edit)
        form.addRow("地点", self.loc_edit)
        form.addRow("参与方式", self.part_edit)
        form.addRow("有效期", self.valid_days)
        form.addRow("语音摘要", self.summary_edit)
        form.addRow("详细内容", self.content_edit)
        form.addRow(self.broadcast_cb)
        right.addLayout(form, 1)

        actions = QHBoxLayout()
        self.delete_btn = QPushButton("删除条目")
        self.delete_btn.setEnabled(False)
        self.delete_btn.clicked.connect(self.delete_article)
        save_btn = QPushButton("保存发布")
        save_btn.setObjectName("primary")
        save_btn.clicked.connect(self.save_article)
        actions.addWidget(self.delete_btn)
        actions.addStretch()
        actions.addWidget(save_btn)
        right.addLayout(actions)

        split.addWidget(right_card)
        split.setSizes([380, 560])
        split.setStretchFactor(1, 1)
        root.addWidget(split, 1)

    def _set_category(self, category: str):
        self.filter_category = category
        self._render_list()

    def refresh(self):
        api = getattr(self.host, "api", None)
        if not api:
            return
        self.host.run_job(
            lambda: api.call("GET", "/coordination/knowledge?include_archived=true", timeout=5),
            self._loaded, label="", on_error=lambda _: None,
        )

    def _loaded(self, data: dict):
        self.articles = data.get("articles", [])
        self._render_list()

    def _render_list(self, _text=""):
        query = self.search_box.text().strip().casefold()
        self.filtered = [
            art for art in self.articles
            if (self.filter_category == "all" or art["category"] == self.filter_category)
            and (not query or query in f"{art['title']} {art.get('summary','')} {art.get('source_org','')}".casefold())
        ]
        now = time.time()
        selected_id = self.selected["id"] if self.selected else None
        self.article_list.blockSignals(True)
        self.article_list.clear()
        chosen = -1
        for idx, art in enumerate(self.filtered):
            cat_name = ARTICLE_CATEGORIES.get(art["category"], ("其他", ""))[0]
            expired = bool(art.get("valid_until") and art["valid_until"] < now)
            stamp = datetime.fromtimestamp(art.get("updated", now)).strftime("%m-%d")
            flag = " · [已过期]" if expired else ""
            text = f"【{cat_name}】{art['title']}\n{art.get('source_org', '')} · 更新 {stamp}{flag}"
            item = QListWidgetItem(text)
            self.article_list.addItem(item)
            if art["id"] == selected_id:
                chosen = idx
        if chosen >= 0:
            self.article_list.setCurrentRow(chosen)
        self.article_list.blockSignals(False)
        self.count_label.setText(f"{len(self.filtered)} / {len(self.articles)} 条知识")

    def _select_row(self, row: int):
        if not (0 <= row < len(self.filtered)):
            return
        art = self.filtered[row]
        self.selected = art
        self.editor_title.setText("编辑知识条目")
        self.cat_box.setCurrentIndex(max(0, self.cat_box.findData(art["category"])))
        self.title_edit.setText(art["title"])
        self.source_edit.setText(art.get("source_org", ""))
        self.time_edit.setText(art.get("event_time", ""))
        self.loc_edit.setText(art.get("event_location", ""))
        self.part_edit.setText(art.get("participation", ""))
        self.summary_edit.setPlainText(art.get("summary", ""))
        self.content_edit.setPlainText(art.get("content", ""))
        self.broadcast_cb.setChecked(bool(art.get("broadcast_enabled")))
        self.delete_btn.setEnabled(True)
        self.promote_btn.setEnabled(True)

    def new_article(self):
        self.selected = None
        self.article_list.clearSelection()
        self.editor_title.setText("新增知识条目")
        self.title_edit.clear()
        self.source_edit.setText("社区服务中心")
        self.time_edit.clear()
        self.loc_edit.clear()
        self.part_edit.clear()
        self.summary_edit.clear()
        self.content_edit.clear()
        self.broadcast_cb.setChecked(False)
        self.delete_btn.setEnabled(False)
        self.promote_btn.setEnabled(False)
        self.title_edit.setFocus()

    def save_article(self):
        title = self.title_edit.text().strip()
        content = self.content_edit.toPlainText().strip()
        if not title or not content:
            self.host.error("请填写知识条目的标题和详细内容。")
            return
        days = int(self.valid_days.currentData() or 0)
        valid_until = (time.time() + days * 86400) if days > 0 else None
        payload = {
            "category": self.cat_box.currentData(),
            "title": title,
            "summary": self.summary_edit.toPlainText().strip(),
            "content": content,
            "source_org": self.source_edit.text().strip() or "社区服务中心",
            "event_time": self.time_edit.text().strip(),
            "event_location": self.loc_edit.text().strip(),
            "participation": self.part_edit.text().strip(),
            "valid_until": valid_until,
            "broadcast_enabled": self.broadcast_cb.isChecked(),
            "status": "published",
        }
        if self.selected:
            self.host.request("PUT", f"/admin/knowledge/{self.selected['id']}", payload, then=lambda _: self.refresh())
        else:
            def created(row):
                self.selected = row
                self.refresh()
            self.host.request("POST", "/admin/knowledge", payload, then=created)

    def delete_article(self):
        if not self.selected:
            return
        if QMessageBox.question(self, "删除知识条目", f"确定删除“{self.selected['title']}”？") != QMessageBox.StandardButton.Yes:
            return
        self.host.request("DELETE", f"/admin/knowledge/{self.selected['id']}", then=lambda _: (self.new_article(), self.refresh()))

    def promote_to_schedule(self):
        if not self.selected:
            return
        self.host.request(
            "POST", f"/admin/knowledge/{self.selected['id']}/to-schedule?time_of_day=09:00&date_rule=daily",
            {}, then=lambda _: self.host.status.setText("已同步加入社区日程日历。"),
        )
