from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QHeaderView, QHBoxLayout, QListWidget, QListWidgetItem,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .overview import STYLE, button, frame, text


class DataModel(QWidget):
    requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.setStyleSheet(STYLE)
        self.rows = []
        main = QVBoxLayout(self)
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(11)
        toolbar = QHBoxLayout()
        toolbar.addWidget(text("数据库结构", "overviewTitle"))
        toolbar.addStretch()
        self.scope = QComboBox()
        self.scope.setMinimumWidth(170)
        self.scope.setMaximumWidth(264)
        self.scope.setAccessibleName("数据库社区")
        self.scope.currentIndexChanged.connect(self.refresh)
        toolbar.addWidget(self.scope)
        toolbar.addWidget(button("刷新", self.refresh, "railAction"))
        main.addLayout(toolbar)
        content = QHBoxLayout()
        left, index = frame("inspector", margins=(9, 10, 9, 10))
        left.setFixedWidth(230)
        index.addWidget(text("数据表", "nodeTitle"))
        self.tables = QListWidget()
        self.tables.setAlternatingRowColors(True)
        self.tables.setStyleSheet("QListWidget::item { min-height: 30px; padding: 0 6px; }")
        self.tables.setAccessibleName("数据库表")
        self.tables.currentRowChanged.connect(self.show_table)
        index.addWidget(self.tables)
        content.addWidget(left)

        detail, pane = frame("inspector", margins=(15, 12, 15, 12))
        self.title = text("等待数据库数据", "overviewTitle", wrap=True)
        self.description = text("", "mapHint", wrap=True)
        pane.addWidget(self.title)
        pane.addWidget(self.description)
        self.columns = QTableWidget(0, 4)
        self.columns.setAccessibleName("字段结构")
        self.columns.setHorizontalHeaderLabels(["字段", "类型", "约束", "外键目标"])
        self.columns.verticalHeader().hide()
        self.columns.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.columns.setAlternatingRowColors(True)
        self.columns.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        pane.addWidget(self.columns, 1)
        content.addWidget(detail, 1)
        main.addLayout(content, 1)

    def set_communities(self, rows):
        selected = self.scope.currentData()
        choices = [(row["name"], row["id"]) for row in rows]
        if choices == [(self.scope.itemText(i), self.scope.itemData(i)) for i in range(self.scope.count())]:
            return
        self.scope.blockSignals(True)
        self.scope.clear()
        for name, key in choices:
            self.scope.addItem(name, key)
        self.scope.setCurrentIndex(max(0, self.scope.findData(selected or "default")))
        self.scope.blockSignals(False)

    def refresh(self, _=None):
        if key := self.scope.currentData():
            self.requested.emit(key)

    def clear(self):
        self.set_communities([])
        self.show_schema({"tables": []})

    def show_schema(self, data):
        key = self.tables.currentItem()
        selected = key.data(Qt.ItemDataRole.UserRole) if key else None
        self.rows = data["tables"]
        self.tables.blockSignals(True)
        self.tables.clear()
        row_index = 0
        for index, row in enumerate(self.rows):
            item = QListWidgetItem(f"{row['title']}   ·   {row['count']} 条")
            item.setData(Qt.ItemDataRole.UserRole, row["table"])
            item.setToolTip(row["table"])
            self.tables.addItem(item)
            if row["table"] == selected:
                row_index = index
        self.tables.setCurrentRow(row_index)
        self.tables.blockSignals(False)
        self.show_table(row_index)

    def show_table(self, index):
        if not 0 <= index < len(self.rows):
            self.title.setText("等待数据库数据")
            self.description.clear()
            self.columns.setRowCount(0)
            return
        table = self.rows[index]
        self.title.setText(f"{table['title']}  ·  {table['table']}")
        scope = "共享库" if table["scope"] == "root" else "本社区库"
        self.description.setText(f"{scope} · {table['count']} 条\n{table['description']}")
        self.columns.setRowCount(len(table["columns"]))
        for position, column in enumerate(table["columns"]):
            flags = [label for label, enabled in (("主键", column["pk"]), ("必填", column["notnull"])) if enabled]
            values = (column["name"], column["type"], " · ".join(flags), table["relations"].get(column["name"], ""))
            for field, value in enumerate(values):
                self.columns.setItem(position, field, QTableWidgetItem(value))
