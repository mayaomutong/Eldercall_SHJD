from __future__ import annotations

import base64
import json
import logging
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from .native import prepare_qt

prepare_qt()

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Qt, QProcess, QTimer, QIODevice, QUrl, QSignalBlocker
from PySide6.QtGui import QColor, QFont, QFontDatabase, QDesktopServices, QPalette
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QLineEdit, QTextEdit, QFormLayout, QTableWidget, QTableWidgetItem,
    QTabWidget, QMessageBox, QFileDialog, QInputDialog, QDialog, QDialogButtonBox,
    QComboBox, QProgressDialog, QHeaderView, QCheckBox, QFrame, QStackedWidget,
    QButtonGroup, QMenu, QToolButton,
)

from . import COMMUNITY
from .client import API, load_device, save_device, saved_devices
from .calendar_ui import ScheduleBoard, TAG_GROUPS
from .care_ui import CarePanel
from .credentials import local_device_key, load_registration, remember_registration, validate_registration, write_registration
from .config import chat_endpoint, home, local_connection, settings, save_settings, validate_server_url
from .knowledge import KnowledgeGraph
from .knowledge_ui import KnowledgeBasePanel
from .overview import CommunityOverview, OperationsOverview, family_online
from .schema_ui import DataModel
from .shared_workspace import is_shared_workspace, local_identities
from .store import Store
from .speech import wav_bytes
from .terminal import OrbWindow, require_audio
from .theme import WORKBENCH_STYLE as STYLE
from .voice_picker_ui import VoicePickerDialog
from .voice_prompts import ENROLLMENT_PROMPTS
from .voice_widgets import VoiceLevelMeter, VoiceMetricsCard
from .workbench_views import CareLoginPicker, DeskOverview


class JobSignals(QObject):
    result = Signal(object)
    error = Signal(str)
    done = Signal()


class Job(QRunnable):
    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self.signals = JobSignals()

    def run(self):
        try:
            self.signals.result.emit(self.fn())
        except Exception as error:
            self.signals.error.emit(str(error))
        finally:
            self.signals.done.emit()


def button(text, fn, primary=False):
    value = QPushButton(text)
    if primary:
        value.setObjectName("primary")
    value.clicked.connect(fn)
    return value


def table(headers):
    value = QTableWidget(0, len(headers))
    value.setHorizontalHeaderLabels(headers)
    value.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    value.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
    value.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    value.setAlternatingRowColors(True)
    value.setShowGrid(False)
    value.verticalHeader().hide()
    value.verticalHeader().setDefaultSectionSize(42)
    value.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    return value


def dialog_actions(dialog, form, confirm="保存"):
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QDialogButtonBox.StandardButton.Ok).setText(confirm)
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    form.addRow(buttons)


def fill(target, rows):
    target.setRowCount(len(rows))
    for i, row in enumerate(rows):
        for j, text in enumerate(row):
            target.setItem(i, j, QTableWidgetItem(str(text)))


def label(text, style=""):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    widget.setObjectName(style)
    return widget


def card():
    widget = QFrame()
    widget.setObjectName("card")
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(20, 18, 20, 18)
    layout.setSpacing(12)
    return widget, layout


def more_actions(*items):
    control = QToolButton()
    control.setText("更多操作")
    control.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    menu = QMenu(control)
    for title, action in items:
        menu.addAction(title, action)
    control.setMenu(menu)
    return control


def choose_family(parent=None):
    devices = saved_devices()
    if not devices:
        raise ValueError("请先在这台电脑的社区端登记家庭端设备。")
    if len(devices) == 1:
        return devices[0]
    if any(device.get("community_name") for device in devices):
        groups = {}
        for device in devices:
            groups.setdefault(device.get("community_name") or "其他已登记家庭", []).append(device)
        if len(groups) > 1:
            names = sorted(groups, key=lambda name: (name != COMMUNITY, name))
            selected, accepted = QInputDialog.getItem(parent, "打开家庭端", "选择社区", names, 0, False)
            if not accepted:
                return None
            devices = groups[selected]
        if len(devices) == 1:
            return devices[0]
    choices = {}
    for device in devices:
        name = device.get("name") or "家庭端"
        title = f"{name} · {device['location']}"
        choice = title
        number = 2
        while choice in choices:
            choice = f"{title}（{number}）"
            number += 1
        choices[choice] = device
    selected, accepted = QInputDialog.getItem(parent, "打开家庭端", "选择要使用的家庭端", list(choices), 0, False)
    return choices[selected] if accepted else None


class Workbench(QMainWindow):
    def __init__(self, role="community"):
        super().__init__()
        self.role = "community" if role == "staff" else role
        self.title = {"community": "社区端", "operations": "后端", "care": "护理端"}[self.role]
        self.setWindowTitle("社区管家 · " + self.title)
        if self.role != "operations":
            palette = self.palette()
            for role, color in {
                QPalette.ColorRole.Window: "#f4f7f6", QPalette.ColorRole.Base: "#ffffff",
                QPalette.ColorRole.AlternateBase: "#f2f6f4", QPalette.ColorRole.Button: "#ffffff",
                QPalette.ColorRole.WindowText: "#20352f", QPalette.ColorRole.Text: "#20352f",
                QPalette.ColorRole.ButtonText: "#20352f", QPalette.ColorRole.Highlight: "#dceee7",
                QPalette.ColorRole.HighlightedText: "#17483d",
            }.items():
                palette.setColor(role, QColor(color))
            self.setPalette(palette)
        self.shared = is_shared_workspace()
        self.local_accounts = local_identities(self.role)
        self.auto_retries = 0
        self.skip_auto_login = False
        self.registration = load_registration(self.role) if self.role != "operations" else None
        self.resize(1150, 750)
        self.setMinimumSize(925, 625)
        self.api = None
        self.auth_generation = 0
        self.jobs = set()
        self.windows = []
        self.member_rows, self.memory_rows, self.device_rows = [], [], []
        self.visible_members, self.visible_memories = [], []
        self.selected_member = None
        self.server_process = None
        self.status_request = 0
        self.pool = QThreadPool.globalInstance()
        self.build()
        QTimer.singleShot(0, self.connect_at_start)

    def connect_at_start(self):
        if not self.local_accounts or self.registration:
            self.auto_login()
        if self.role == "operations":
            self.refresh_status()

    def build(self):
        root = QWidget()
        content = QVBoxLayout(root)
        self.status = label("", "subtle")
        if self.role == "operations":
            content.setContentsMargins(28, 22, 28, 16)
            content.setSpacing(14)
            content.addWidget(self.build_staff(), 1)
            content.addWidget(self.status)
        else:
            content.setContentsMargins(0, 0, 0, 0)
            content.addWidget(self.build_staff(), 1)
        self.setCentralWidget(root)

    def build_staff(self):
        view = QWidget()
        self.scope_label = label("虚构测试数据" if self.shared else "", "subtle")
        if self.role == "operations":
            layout = QVBoxLayout(view)
            layout.setContentsMargins(0, 0, 0, 0)
        else:
            shell = QHBoxLayout(view)
            shell.setContentsMargins(0, 0, 0, 0)
            shell.setSpacing(0)
            self.build_workspace_rail(shell)
            canvas = QWidget()
            canvas.setObjectName("workspaceCanvas")
            canvas.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
            layout = QVBoxLayout(canvas)
            layout.setContentsMargins(24, 19, 24, 10)
            shell.addWidget(canvas, 1)
        layout.setSpacing(16)
        header = QHBoxLayout()
        self.workspace_title = label(self.title, "title" if self.role == "operations" else "workspaceTitle")
        header.addWidget(self.workspace_title)
        if self.role == "operations":
            header.addWidget(self.scope_label)
        header.addStretch()
        self.logout_button = button("断开连接", self.logout)
        self.logout_button.hide()
        header.addWidget(self.logout_button)
        layout.addLayout(header)

        self.staff_content = QStackedWidget()
        layout.addWidget(self.staff_content, 1)
        if self.role != "operations":
            layout.addWidget(self.status)
        login_page = QWidget()
        login_layout = QVBoxLayout(login_page)
        login_layout.setContentsMargins(0, 0, 0, 0)
        login_card, login_form = card()
        login_card.setMaximumWidth(650)
        login_form.addWidget(label("设备连接", "section"))
        if self.local_accounts:
            if self.role == "care":
                self.local_picker = CareLoginPicker(self.local_accounts)
                login_form.addWidget(self.local_picker)
            else:
                self.local_picker = QComboBox()
                for name, token in self.local_accounts:
                    self.local_picker.addItem(name, token)
                account_form = QFormLayout()
                account_form.addRow("社区", self.local_picker)
                login_form.addLayout(account_form)
        self.connection_status = label(
            "选择身份后连接本机后台。" if self.local_accounts and not self.registration else "正在连接…", "subtle"
        )
        login_form.addWidget(self.connection_status)
        actions = QHBoxLayout()
        if self.role != "operations":
            actions.addWidget(button("导入设备登记…", self.import_registration))
        actions.addStretch()
        if self.role != "operations" and self.local_accounts:
            self.reconnect_registration = button("重新连接登记设备", self.login)
            self.reconnect_registration.setVisible(self.registration is not None)
            actions.addWidget(self.reconnect_registration)
            local = button("连接本机", lambda: self.login(local_only=True), True)
            if self.role == "care":
                local.setEnabled(False)
                self.local_picker.person.currentIndexChanged.connect(
                    lambda index: local.setEnabled(index >= 0)
                )
            actions.addWidget(local)
        else:
            actions.addWidget(button("重新连接", self.login, True))
        login_form.addLayout(actions)
        login_layout.addWidget(login_card)
        login_layout.addStretch()
        if self.role == "operations":
            login_layout.insertWidget(0, self.build_operations())
        self.staff_content.addWidget(login_page)
        self.tabs = QTabWidget()
        self.staff_content.addWidget(self.tabs)
        if self.role == "operations":
            self.build_community_overview()
        else:
            self.care_panel = CarePanel(self, self.role)
            options = (
                ("家庭端设备…", self.open_devices),
                ("社区关系图…", self.open_community_map),
            ) if self.role == "community" else ()
            self.desk_overview = DeskOverview(self.role, options)
            if self.desk_overview.options_button:
                header.insertWidget(header.count() - 1, self.desk_overview.options_button)
            self.desk_overview.call_opened.connect(self.care_panel.focus_case)
            self.desk_overview.queue_opened.connect(lambda: self.care_panel.focus_case(None))
            self.tabs.addTab(self.desk_overview, "概览")
            self.tabs.addTab(self.care_panel, "聊天与呼叫")
            if self.role == "community":
                self.people_tabs = QTabWidget()
                self.people_tabs.setObjectName("peopleSwitch")
                self.tabs.addTab(self.people_tabs, "人员信息")
                self.build_members()
                self.build_memories()
                self.build_carers()
                self.build_devices()
                self.map_dialog = QDialog(self)
                self.map_dialog.setWindowTitle("社区关系图")
                self.map_dialog.resize(1060, 680)
                self.community_overview = CommunityOverview()
                self.community_overview.open_case.connect(self.open_map_case)
                QVBoxLayout(self.map_dialog).addWidget(self.community_overview)
                self.tabs.currentChanged.connect(self.update_staff_status)
                self.people_tabs.currentChanged.connect(self.update_staff_status)
            self.tabs.tabBar().hide()
            self.schedule_board = ScheduleBoard(self, self.role)
            self.staff_content.addWidget(self.schedule_board)
            self.knowledge_panel = KnowledgeBasePanel(self) if self.role == "community" else None
            if self.knowledge_panel is not None:
                self.staff_content.addWidget(self.knowledge_panel)

            self._nav_targets = {}
            nav_items = [
                ("工作概览", lambda: self._open_tab(0)),
                ("聊天与呼叫", lambda: self._open_tab(1)),
                ("日程日历" if self.role == "community" else "今日照护日程", self._open_schedules),
            ]
            if self.role == "community":
                nav_items.append(("知识库与宣教", self._open_knowledge))
                nav_items.append(("人员信息", lambda: self._open_tab(2)))

            for idx, (nav_title, handler) in enumerate(nav_items):
                item = button(nav_title, lambda checked=False, fn=handler: fn())
                item.setObjectName("workspaceNav")
                item.setCheckable(True)
                self.workspace_nav.addButton(item, idx)
                self._nav_targets[nav_title] = idx
                self.rail_layout.insertWidget(self.rail_layout.count() - 1, item)

            self.tabs.currentChanged.connect(self.update_workspace_title)
            self.staff_content.currentChanged.connect(self.update_workspace_title)
            self.update_workspace_title()
        self.staff_content.setCurrentIndex(0)
        return view

    def build_workspace_rail(self, shell):
        rail = QFrame()
        rail.setObjectName("workspaceRail")
        rail.setFixedWidth(172)
        self.rail_layout = QVBoxLayout(rail)
        self.rail_layout.setContentsMargins(15, 21, 15, 17)
        self.rail_layout.setSpacing(8)
        self.rail_layout.addWidget(label("社区管家", "workspaceBrand"))
        self.scope_label.setObjectName("workspaceScope")
        self.scope_label.setWordWrap(True)
        self.rail_layout.addWidget(self.scope_label)
        self.rail_layout.addSpacing(11)
        self.rail_layout.addStretch()
        self.workspace_nav = QButtonGroup(self)
        shell.addWidget(rail)
        self.workspace_rail = rail

    def _open_tab(self, index: int):
        self.staff_content.setCurrentWidget(self.tabs)
        self.tabs.setCurrentIndex(index)

    def _open_schedules(self):
        self.staff_content.setCurrentWidget(self.schedule_board)
        self.schedule_board.refresh()

    def _open_knowledge(self):
        if self.knowledge_panel is not None:
            self.staff_content.setCurrentWidget(self.knowledge_panel)
            self.knowledge_panel.refresh()

    def update_workspace_title(self, _index=None):
        current_view = self.staff_content.currentWidget()
        connected = current_view is not self.staff_content.widget(0)
        self.workspace_rail.setVisible(connected)
        if self.desk_overview.options_button:
            self.desk_overview.options_button.setVisible(
                current_view is self.tabs and self.tabs.currentIndex() == 0
            )
        if not connected:
            self.workspace_title.setText(self.title)
            return
        if current_view is self.schedule_board:
            nav_name = "日程日历" if self.role == "community" else "今日照护日程"
            self.workspace_title.setText(nav_name)
            btn_id = self._nav_targets.get(nav_name, 2)
            if self.workspace_nav.button(btn_id):
                self.workspace_nav.button(btn_id).setChecked(True)
        elif self.knowledge_panel is not None and current_view is self.knowledge_panel:
            self.workspace_title.setText("知识库与宣教")
            btn_id = self._nav_targets.get("知识库与宣教", 3)
            if self.workspace_nav.button(btn_id):
                self.workspace_nav.button(btn_id).setChecked(True)
        else:
            index = self.tabs.currentIndex()
            title_name = "工作概览" if index == 0 else self.tabs.tabText(index)
            self.workspace_title.setText(title_name)
            btn_id = self._nav_targets.get(title_name, 0)
            if self.workspace_nav.button(btn_id):
                self.workspace_nav.button(btn_id).setChecked(True)

    def page(self, title, tabs=None):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 14, 0, 0)
        layout.setSpacing(12)
        (self.tabs if tabs is None else tabs).addTab(widget, title)
        return layout

    def build_operations(self):
        view = QWidget()
        layout = QVBoxLayout(view)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        status_card, status_layout = card()
        layout.addWidget(status_card)
        header = QHBoxLayout()
        header.addWidget(label("本机后台", "section"))
        header.addStretch()
        header.addWidget(button("检查状态", self.refresh_status))
        self.service_action = button("启动后台", self.toggle_service, True)
        header.addWidget(self.service_action)
        status_layout.addLayout(header)
        self.service_status = label("正在检查…")
        self.speech_status = label("语音模型 · 待检查", "subtle")
        status_layout.addWidget(self.service_status)
        status_layout.addWidget(self.speech_status)

        setup_card, setup_layout = card()
        layout.addWidget(setup_card)
        setup_layout.addWidget(label("配置与维护", "section"))
        actions = QHBoxLayout()
        actions.addWidget(button("问答模型…", self.configure))
        actions.addWidget(button("语音与声纹参数…", self.configure_voice))
        actions.addWidget(button("高级设置…", self.configure_advanced))
        actions.addWidget(button("备份默认社区…", self.backup))
        actions.addWidget(button("打开对话记录", self.open_chat_logs))
        actions.addWidget(button("打开日志", self.open_log))
        actions.addStretch()
        setup_layout.addLayout(actions)
        self.model_status = label("", "subtle")
        setup_layout.addWidget(self.model_status)

        self.voice_metrics = VoiceMetricsCard()
        layout.addWidget(self.voice_metrics)
        return view

    def build_community_overview(self):
        self.tabs.addTab(self.build_operations_mirror(), "系统与模型")
        page = self.page("社区总览")
        row = QHBoxLayout()
        row.addWidget(button("新增社区", self.add_community))
        row.addWidget(button("导出社区端登记…", self.issue_community))
        row.addWidget(button("撤销社区端登记…", self.revoke_community))
        row.addStretch()
        self.community_picker = QComboBox()
        self.community_picker.setAccessibleName("查看社区")
        self.community_picker.setMinimumWidth(165)
        self.community_picker.setMaximumWidth(248)
        self.community_picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        row.addWidget(self.community_picker)
        page.addLayout(row)
        self.operations_overview = OperationsOverview()
        page.addWidget(self.operations_overview, 1)
        self.community_picker.currentIndexChanged.connect(
            lambda: self.operations_overview.select(self.community_picker.currentData() or ""))
        self.operations_overview.community_selected.connect(
            lambda key: self.community_picker.setCurrentIndex(self.community_picker.findData(key)))
        self.operations_timer = QTimer(self)
        self.operations_timer.setInterval(2500)
        self.operations_timer.timeout.connect(self.refresh_communities)
        self.community_busy = False
        self.data_model = DataModel()
        self.data_model.requested.connect(self.load_data_model)
        self.page("数据结构").addWidget(self.data_model, 1)
        self.tabs.currentChanged.connect(self.refresh_data_model)
        self.tabs.currentChanged.connect(self.refresh_voice_metrics)

    def refresh_voice_metrics(self, _index=0):
        if self.role != "operations" or not self.api or self.tabs.currentIndex() != 0:
            return
        api = self.api
        self.run_job(
            lambda: api.call("GET", "/operations/metrics", timeout=4),
            lambda data: self.voice_metrics.update_metrics(data),
            label="",
            on_error=lambda _: None,
        )

    def refresh_data_model(self, _index=0):
        self.data_model.refresh()

    def load_data_model(self, community):
        if not self.api or not self.data_model.isVisible():
            return
        api = self.api

        def done(result):
            if community == self.data_model.scope.currentData():
                self.data_model.show_schema(result)

        def failed(_):
            if community == self.data_model.scope.currentData():
                self.status.setText("暂时无法读取数据库结构。")

        self.run_job(lambda: api.call("GET", f"/operations/data-model/{community}"), done, label="", on_error=failed)

    def build_operations_mirror(self):
        view = QWidget()
        outer = QVBoxLayout(view)
        # Reuse the same controls before and after authentication.
        self.operations_view = self.staff_content.widget(0).layout().itemAt(0).widget()
        outer.addStretch()
        self.operations_tab_layout = outer
        return view

    def refresh_communities(self):
        if not self.api or self.community_busy:
            return
        api = self.api
        self.community_busy = True

        def done(rows):
            self.community_busy = False
            if self.status.text().startswith("社区统计暂不可用"):
                self.status.setText("社区统计已恢复更新。")
            choices = [("全部社区", ""), *((row["name"], row["id"]) for row in rows)]
            picker = self.community_picker
            if choices != [(picker.itemText(i), picker.itemData(i)) for i in range(picker.count())]:
                selected = picker.currentData()
                with QSignalBlocker(picker):
                    picker.clear()
                    for name, key in choices:
                        picker.addItem(name, key)
                    picker.setCurrentIndex(max(0, picker.findData(selected)))
            self.operations_overview.set_rows(rows, picker.currentData() or "")
            previously_empty = self.data_model.scope.count() == 0
            self.data_model.set_communities(rows)
            if previously_empty:
                self.refresh_data_model()

        def failed(error):
            self.community_busy = False
            if error.startswith(("401", "403")):
                self.logout()
                self.connection_status.setText("后端设备授权无效。")
            else:
                self.operations_overview.set_stale()
                self.status.setText("社区统计暂不可用。图表为上次收到的数据。")

        self.run_job(lambda: api.call("GET", "/operations/communities", timeout=4), done, label="", on_error=failed)

    def add_community(self):
        name, ok = QInputDialog.getText(self, "新增社区", "社区名称")
        if ok and name.strip():
            self.request("POST", "/operations/communities", {"name": name.strip()},
                         then=lambda _: self.refresh_communities())

    def issue_community(self):
        community = self.community_picker.currentData()
        if not community:
            self.status.setText("请先选中一个社区。")
            return
        self.export_registration("community", "/operations/community-access", {"community": community})

    def revoke_community(self):
        community = self.community_picker.currentData()
        if not community:
            return
        path = f"/operations/communities/{community}/devices"

        def choose(records):
            if not records:
                self.status.setText("该社区暂无可撤销的远程设备。")
                return
            options = [f"{index}. {record['name']}" for index, record in enumerate(records, 1)]
            selected, ok = QInputDialog.getItem(self, "撤销社区端登记", "选择要撤销的设备", options, 0, False)
            if ok:
                record = records[options.index(selected)]
                self.request("DELETE", f"{path}/{record['id']}")

        self.request("GET", path, then=choose)

    def build_carers(self):
        page = self.page("护理人员", self.people_tabs)
        row = QHBoxLayout()
        row.addWidget(button("新增护理人员", self.add_carer, True))
        row.addWidget(button("更新设备登记…", self.reissue_carer))
        row.addWidget(button("撤销账号", self.revoke_carer))
        row.addStretch()
        page.addLayout(row)
        self.carers_table = table(["护理人员", "状态", "值班安排", "服务方向"])
        page.addWidget(self.carers_table, 1)

    def show_carers(self, rows):
        current = self.carers_table.currentRow()
        fill(self.carers_table, [(row["name"], "已撤销" if row["revoked"] else "● 在线" if row["online"] else
                                  "○ 离线" if row["device"] else "待登记",
                                  row.get("shift") or "—", row.get("service_focus") or "—")
                                 for row in rows])
        if 0 <= current < len(rows):
            self.carers_table.selectRow(current)

    def add_carer(self):
        self.export_registration("care", "/coordination/carers")

    def reissue_carer(self):
        index = self.carers_table.currentRow()
        rows = self.care_panel.carers
        if 0 <= index < len(rows) and not rows[index]["revoked"] and rows[index]["id"] != "local-care":
            self.export_registration("care", f"/coordination/carers/{rows[index]['id']}/device", {}, rows[index]["name"])

    def revoke_carer(self):
        index = self.carers_table.currentRow()
        rows = self.care_panel.carers
        if not 0 <= index < len(rows):
            return
        if QMessageBox.question(self, "撤销护理账号", f"撤销 {rows[index]['name']} 的护理权限？",
                                defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.request("DELETE", "/coordination/carers/" + rows[index]["id"],
                     then=lambda _: self.care_panel.refresh())

    def build_members(self):
        page = self.page("居民信息", self.people_tabs)
        columns = QHBoxLayout()
        columns.setSpacing(14)
        directory, listing = card()
        directory.setObjectName("workspacePanel")
        title = QHBoxLayout()
        title.addWidget(label("居民", "workspaceHeading"))
        title.addStretch()
        title.addWidget(button("新增居民", self.new_member))
        listing.addLayout(title)
        self.member_search = QLineEdit()
        self.member_search.setPlaceholderText("搜索居民称呼")
        self.member_search.setAccessibleName("搜索居民称呼")
        self.member_search.setClearButtonEnabled(True)
        self.member_search.textChanged.connect(self.render_members)
        listing.addWidget(self.member_search)

        self.members_table = table(["居民", "声音登记"])
        self.members_table.itemSelectionChanged.connect(self.select_member)
        self.members_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        listing.addWidget(self.members_table, 1)
        footer = QHBoxLayout()
        footer.addWidget(button("服务记录", self.open_records))
        footer.addWidget(button("批量建档", lambda: self.open_life(bulk=True)))
        footer.addStretch()
        footer.addWidget(button("刷新", self.refresh_members))
        listing.addLayout(footer)
        columns.addWidget(directory, 3)

        details, editor = card()
        details.setObjectName("workspacePanel")
        heading = QHBoxLayout()
        self.member_heading = label("居民档案", "workspaceHeading")
        heading.addWidget(self.member_heading)
        heading.addStretch()
        self.life_dialog = None
        self.life_button = button("生活史与导入", self.open_life)
        self.life_button.setEnabled(False)
        heading.addWidget(self.life_button)
        self.member_graph_button = button("记忆图谱", self.open_resident_graph)
        self.member_graph_button.setEnabled(False)
        heading.addWidget(self.member_graph_button)
        editor.addLayout(heading)
        self.member_name = QLineEdit()
        self.member_name.setAccessibleName("居民称呼")
        self.member_household = QComboBox()
        self.member_household.setAccessibleName("归属家庭")
        self.member_household.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.member_profile = QTextEdit()
        self.member_profile.setAccessibleName("居民档案")
        self.member_profile.setAcceptRichText(False)
        self.member_profile.setPlaceholderText("记录本人提供的偏好与日常需要")
        editor.addWidget(label("称呼"))
        editor.addWidget(self.member_name)
        editor.addWidget(label("归属家庭"))
        editor.addWidget(self.member_household)
        self.set_household_options()

        # V2 Health & Care Tags Bar (Community/Care/Household 3-terminal shared tags)
        tags_head = QHBoxLayout()
        tags_head.addWidget(label("健康与照护标签"))
        tags_head.addStretch()
        self.add_tag_button = button("+ 添加健康标签", self.add_member_tag_dialog)
        self.add_tag_button.setMinimumHeight(30)
        self.add_tag_button.setEnabled(False)
        tags_head.addWidget(self.add_tag_button)
        editor.addLayout(tags_head)
        self.member_tags_box = QWidget()
        self.member_tags_layout = QHBoxLayout(self.member_tags_box)
        self.member_tags_layout.setContentsMargins(0, 2, 0, 2)
        self.member_tags_layout.setSpacing(6)
        self.member_tags_empty = label("暂无健康标签，点击右侧“+ 添加健康标签”录入慢病、过敏或行动能力。", "subtle")
        self.member_tags_layout.addWidget(self.member_tags_empty)
        self.member_tags_layout.addStretch()
        editor.addWidget(self.member_tags_box)

        editor.addWidget(label("档案"))
        editor.addWidget(self.member_profile, 1)
        row = QHBoxLayout()
        self.enroll_button = button("录入声音", self.enroll)
        self.member_actions = more_actions(
            ("定制音色与家属克隆…", self.open_voice_studio),
            ("清除已录声音", self.clear_voice),
            ("删除居民档案", self.delete_member),
        )
        self.enroll_button.setEnabled(False)
        self.member_actions.setEnabled(False)
        row.addWidget(self.enroll_button)
        row.addWidget(self.member_actions)
        row.addStretch()
        row.addWidget(button("保存档案", self.save_member, True))
        editor.addLayout(row)
        columns.addWidget(details, 4)
        page.addLayout(columns, 1)

    def build_memories(self):
        self.records_dialog = QDialog(self)
        self.records_dialog.setWindowTitle("服务记录")
        self.records_dialog.resize(850, 570)
        page = QVBoxLayout(self.records_dialog)
        page.setContentsMargins(18, 16, 18, 16)
        row = QHBoxLayout()
        self.memory_filter = QComboBox()
        self.memory_filter.addItems(["全部记录", "待核实", "待归属", "已核实"])
        self.memory_filter.setAccessibleName("记录筛选")
        self.memory_filter.currentIndexChanged.connect(self.render_memories)
        row.addWidget(self.memory_filter)
        row.addStretch()
        row.addWidget(button("刷新", self.refresh_memories))
        row.addWidget(button("新增记录", lambda: self.edit_memory(new=True), True))
        page.addLayout(row)
        self.memories_table = table(["居民", "记录内容", "时间", "状态"])
        for column in (0, 2, 3):
            self.memories_table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.memories_table.cellDoubleClicked.connect(lambda *_: self.edit_memory())
        page.addWidget(self.memories_table, 1)
        row = QHBoxLayout()
        row.addWidget(button("查看或修订…", self.edit_memory))
        row.addWidget(more_actions(("删除记录", self.delete_memory)))
        row.addStretch()
        page.addLayout(row)
        self.graph_dialog = QDialog(self)
        self.graph_dialog.resize(1060, 700)
        self.knowledge = KnowledgeGraph()
        self.knowledge.open_record.connect(lambda key: self.edit_memory(record=self.knowledge.records.get(key)))
        self.knowledge.requested.connect(self.load_knowledge)
        QVBoxLayout(self.graph_dialog).addWidget(self.knowledge)
        self.knowledge_request = 0

    def open_records(self):
        if self.require_api():
            self.records_dialog.show()
            self.refresh_memories()

    def open_life(self, checked=False, record=None, bulk=False):
        from .life_ui import LifeDialog
        resident = (record or {}).get("member_id") or (self.selected_member or {}).get("id")
        if bulk and not resident and self.member_rows:
            resident = self.member_rows[0]["id"]
        if not self.api or (not bulk and not any(r["id"] == resident for r in self.member_rows)):
            return
        dialog = self.life_dialog = LifeDialog(self, resident, (record or {}).get("id", ""))
        try:
            if resident:
                dialog.reload()
            if bulk:
                dialog.tabs.setCurrentIndex(2)
            dialog.exec()
        finally:
            self.life_dialog = None
            dialog.deleteLater()

    def open_resident_graph(self):
        if not self.selected_member or not self.api:
            return
        self.graph_dialog.setWindowTitle(f"记忆图谱 · {self.selected_member['name']}")
        self.graph_dialog.show()
        self.knowledge.set_directory(self.device_rows, self.member_rows)
        self.knowledge.focus_member(self.selected_member)

    def refresh_knowledge(self, _index=0):
        if self.api and self.graph_dialog.isVisible():
            self.knowledge.set_directory(self.device_rows, self.member_rows)
            if not self.knowledge.loading:
                self.knowledge.refresh()

    def load_knowledge(self, member_id, offset):
        if not self.api or not self.graph_dialog.isVisible():
            return
        api = self.api
        self.knowledge_request += 1
        request_id = self.knowledge_request
        path = f"/admin/memory-graph?offset={offset}"
        if member_id:
            path += f"&member_id={member_id}"

        def done(result):
            if request_id == self.knowledge_request and self.knowledge.member == member_id and self.knowledge.offset == offset:
                self.knowledge.show_page(result)

        def failed(_):
            if request_id == self.knowledge_request:
                self.knowledge.show_error()

        self.run_job(lambda: api.call("GET", path), done, label="", on_error=failed)

    def build_devices(self):
        self.devices_dialog = QDialog(self)
        self.devices_dialog.setWindowTitle("家庭端设备")
        self.devices_dialog.resize(850, 490)
        page = QVBoxLayout(self.devices_dialog)
        row = QHBoxLayout()
        row.addWidget(button("打开家庭端", self.open_terminal))
        row.addStretch()
        row.addWidget(button("刷新", self.refresh_devices))
        row.addWidget(button("登记这台电脑…", self.create_device, True))
        page.addLayout(row)
        self.devices_table = table(["家庭端", "地点", "连接", "最近活动", "语音轮次"])
        page.addWidget(self.devices_table, 1)
        row = QHBoxLayout()
        row.addWidget(button("预览家庭端", self.preview))
        row.addWidget(more_actions(("撤销选中设备", self.revoke_device)))
        row.addStretch()
        page.addLayout(row)

    def open_devices(self):
        self.devices_dialog.show()
        self.refresh_devices()

    def open_community_map(self):
        self.map_dialog.show()

    def open_map_case(self, case_id):
        self.map_dialog.close()
        self.care_panel.focus_case(case_id)

    def run_job(self, fn, then=None, label="正在处理…", on_error=None):
        if label:
            self.status.setText(label)
        job = Job(fn)
        self.jobs.add(job)
        generation = self.auth_generation
        handler = then or (lambda _: self.status.setText("已完成"))
        handle_error = on_error or self.error
        job.signals.result.connect(lambda result: handler(result) if generation == self.auth_generation else None)
        job.signals.error.connect(lambda error: handle_error(error) if generation == self.auth_generation else None)
        job.signals.done.connect(lambda: self.jobs.discard(job))
        self.pool.start(job)
        return job

    def request(self, method, path, payload=None, then=None):
        api = self.api
        return self.run_job(lambda: api.call(method, path, payload), then)

    def error(self, message):
        self.status.setText("操作未完成 · " + message[:250])
        dialog = QMessageBox(QMessageBox.Icon.Warning, "社区管家", message[:1000], parent=self)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.exec()

    def require_api(self):
        if not self.api:
            self.error("请先连接社区端。")
            return False
        return True

    def import_registration(self):
        filename, _ = QFileDialog.getOpenFileName(self, "导入设备登记", "", "设备登记 (*.butler-device)")
        if not filename:
            return
        try:
            data = validate_registration(json.loads(Path(filename).read_text(encoding="utf-8")), self.role)
        except (OSError, ValueError) as error:
            self.error(str(error))
            return
        self.login(registration=data)

    def export_registration(self, role, path, payload=None, existing_name=None):
        api = self.api
        if not api:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("导出设备登记")
        dialog.resize(540, 180)
        form = QFormLayout(dialog)
        name = QLineEdit(existing_name or "")
        if existing_name is None:
            form.addRow("设备名称" if role == "community" else "护理人员姓名", name)
        address = QLineEdit(api.url)
        form.addRow("目标电脑使用的服务器地址", address)
        form.addRow(label("跨电脑使用时填写目标电脑能访问的 HTTPS 地址。", "subtle"))
        dialog_actions(dialog, form, "选择保存位置…")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            server_url = validate_server_url(address.text().strip())
            certificate = api.public_certificate()
            if not name.text().strip():
                raise ValueError("请填写名称。")
        except (OSError, ValueError) as error:
            self.error(str(error))
            return
        filename, _ = QFileDialog.getSaveFileName(self, "保存设备登记", f"{role}.butler-device", "设备登记 (*.butler-device)")
        if not filename:
            return
        target = Path(filename)
        if target.suffix.lower() != ".butler-device":
            target = target.with_suffix(".butler-device")
        fields = {} if existing_name is not None else {**(payload or {}), "name": name.text().strip()}

        def export():
            device = api.call("POST", path, fields)
            data = {"version": 1, "role": role, "address": server_url, "certificate": certificate, **device}
            try:
                write_registration(target, json.dumps(data, ensure_ascii=False).encode("utf-8"))
            except OSError:
                if existing_name is None:
                    try:
                        endpoint = (f"/operations/communities/{fields['community']}/devices" if role == "community"
                                    else "/coordination/carers")
                        api.call("DELETE", f"{endpoint}/{device['id']}")
                    except Exception:
                        logging.getLogger(__name__).exception("Could not revoke unused device registration")
                raise

        self.run_job(export, lambda _: self.status.setText("登记文件已保存，请在对应终端导入。"))

    def login(self, _checked=False, *, automatic=False, registration=None, local_only=False):
        if automatic and self.skip_auto_login:
            return
        if not automatic:
            self.skip_auto_login = True
        imported = registration is not None
        selected = None if local_only else registration or self.registration
        self.auth_generation += 1
        try:
            if selected:
                api = API(selected["address"], token=selected["token"], ca_pem=selected["certificate"])
            else:
                address, certificate = self.local_connection(settings())
                token = self.local_picker.currentData() if self.local_accounts else local_device_key(self.role)
                if not token and self.local_accounts and self.role == "care":
                    self.connection_status.setText("请先选择社区，再选择护理人员。")
                    return
                api = API(address, token=token, ca_file=certificate)
        except (OSError, ValueError) as error:
            self.connection_status.setText(str(error))
            return

        def authenticate():
            if not api.token:
                raise RuntimeError("本机后台尚未启动。异地终端可导入设备登记文件。")
            account = api.call("GET", "/auth/session", timeout=4)
            if account["role"] != self.role:
                raise RuntimeError("设备登记与当前终端角色不匹配。")
            return account

        def success(account):
            if imported:
                try:
                    remember_registration(self.role, selected)
                except OSError as error:
                    self.connection_status.setText(str(error))
                    return
                self.registration = selected
                if self.local_accounts:
                    self.reconnect_registration.show()
            self.api = api
            if self.local_accounts and not selected:
                self.scope_label.setText(next(name for name, token in self.local_accounts if token == api.token))
            elif selected:
                self.scope_label.setText(account["name"])
            self.auto_retries = 0
            self.staff_content.setCurrentWidget(self.tabs)
            self.tabs.setCurrentIndex(1 if self.role == "operations" else 0)
            self.logout_button.show()
            self.status.setText("已连接。")
            if self.role == "community":
                self.refresh_members()
                self.refresh_memories()
                self.refresh_devices()
            if self.role != "operations":
                self.care_panel.start()
            else:
                self.operations_tab_layout.insertWidget(0, self.operations_view)
                self.refresh_status()
                self.refresh_communities()
                self.operations_timer.start()

        def failed(error):
            if error.startswith(("401", "403")):
                self.connection_status.setText("设备授权无效或已撤销。" if self.role == "operations" else
                                               "设备授权无效或已撤销，请导入新的设备登记。")
            else:
                self.connection_status.setText(f"尚未连接 {api.url} · {error[:160]}")
            if automatic and self.auto_retries < 3 and not error.startswith(("401", "403")):
                self.auto_retries += 1
                QTimer.singleShot(1500, self.auto_login)

        self.run_job(authenticate, success, "正在连接…", failed)

    def auto_login(self):
        if not self.api:
            self.login(automatic=True)

    def logout(self):
        self.auth_generation += 1
        self.api = None
        self.scope_label.setText("虚构测试数据" if self.shared else "")
        self.skip_auto_login = True
        if hasattr(self, "care_panel"):
            self.care_panel.stop()
            self.desk_overview.reset()
        if self.role == "operations":
            self.operations_timer.stop()
            with QSignalBlocker(self.community_picker):
                self.community_picker.clear()
            self.operations_overview.reset()
            self.data_model.clear()
            self.voice_metrics.reset()
            self.community_busy = False
            self.staff_content.widget(0).layout().insertWidget(0, self.operations_view)
        if self.role == "community":
            self.records_dialog.close()
            if self.life_dialog:
                self.life_dialog.reject()
            self.graph_dialog.close()
            self.devices_dialog.close()
            self.map_dialog.close()
            self.community_overview.reset()
            self.knowledge.clear()
            self.people_tabs.setCurrentIndex(0)
            self.member_rows, self.memory_rows, self.device_rows = [], [], []
            self.visible_members, self.visible_memories = [], []
            for widget in (self.members_table, self.memories_table, self.devices_table, self.carers_table):
                widget.setRowCount(0)
            self.new_member()
            self.member_search.clear()
            self.memory_filter.setCurrentIndex(0)
        self.staff_content.setCurrentIndex(0)
        self.logout_button.hide()
        self.connection_status.setText("已断开。")
        self.status.clear()

    def update_staff_status(self, _page=None):
        if not self.api:
            return
        if self.tabs.currentWidget() is not self.people_tabs:
            if self.status.text().endswith(("位居民", "位护理人员")):
                self.status.clear()
            return
        if self.people_tabs.currentIndex() == 1:
            self.status.setText(f"{len(self.care_panel.carers)} 位护理人员")
        else:
            self.status.setText(f"{len(self.member_rows)} 位居民")

    def refresh_members(self, select_id=None):
        if not self.require_api():
            return

        def success(data):
            self.member_rows = data
            self.render_members(select_id=select_id)
            self.refresh_knowledge()
            if self.tabs.currentIndex() == 0:
                self.update_staff_status()

        self.request("GET", "/admin/members", then=success)

    def render_members(self, _query="", *, select_id=None):
        selected_id = select_id or (self.selected_member["id"] if self.selected_member else None)
        query = self.member_search.text().strip().casefold()
        self.visible_members = [row for row in self.member_rows if query in row["name"].casefold()]
        with QSignalBlocker(self.members_table):
            self.members_table.clearSelection()
            self.members_table.setCurrentCell(-1, -1)
            fill(self.members_table, [
                (row["name"], f"{row['voice_count']} 段" if row["voice_count"] else "未录入")
                for row in self.visible_members
            ])
            for index, row in enumerate(self.visible_members):
                if row["id"] == selected_id:
                    self.members_table.selectRow(index)
                    break
        if select_id:
            self.select_member()

    def select_member(self):
        index = self.members_table.currentRow()
        if 0 <= index < len(self.visible_members):
            self.selected_member = self.visible_members[index]
            self.member_heading.setText("居民档案")
            self.member_name.setText(self.selected_member["name"])
            self.member_profile.setPlainText(self.selected_member["profile"])
            self.set_household_options(self.selected_member.get("household_id"))
            self.enroll_button.setEnabled(True)
            self.life_button.setEnabled(True)
            self.member_graph_button.setEnabled(True)
            self.member_actions.setEnabled(True)
            self.add_tag_button.setEnabled(True)
            self.refresh_member_tags()

    def refresh_member_tags(self):
        if not self.selected_member or not self.api:
            self._render_member_tags([])
            return
        mid = self.selected_member["id"]
        api = self.api

        def _fetch():
            try:
                return api.call("GET", f"/coordination/members/{mid}/tags", timeout=4)
            except Exception:
                return []

        self.run_job(
            _fetch,
            lambda rows: self._render_member_tags(rows) if self.selected_member and self.selected_member["id"] == mid else None,
            label="", on_error=lambda _: self._render_member_tags([]),
        )

    def _render_member_tags(self, tags: list[dict]):
        while self.member_tags_layout.count():
            item = self.member_tags_layout.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        if not tags:
            empty = label("暂无健康标签，可添加慢病、过敏禁忌或行动能力。", "subtle")
            self.member_tags_layout.addWidget(empty)
            self.member_tags_layout.addStretch()
            return
        for tag in tags[:6]:
            g_name, fg, bg = TAG_GROUPS.get(tag["tag_group"], ("标签", "#1a685b", "#e8f5f0"))
            chip = QPushButton(f"{g_name}·{tag['label']} ×")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setToolTip(f"来源：{tag.get('added_by', '')} · 点击删除该标签")
            chip.setStyleSheet(
                f"QPushButton {{ background:{bg}; color:{fg}; border:1px solid {fg}; border-radius:12px;"
                " padding:2px 9px; min-height:26px; font-size:12px; font-weight:700; }}"
            )
            chip.clicked.connect(lambda checked=False, tid=tag["id"]: self.delete_member_tag(tid))
            self.member_tags_layout.addWidget(chip)
        self.member_tags_layout.addStretch()

    def add_member_tag_dialog(self):
        if not self.selected_member or not self.require_api():
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"为 {self.selected_member['name']} 添加健康标签")
        dlg.resize(440, 175)
        form = QFormLayout(dlg)
        group_box = QComboBox()
        for k, (name, _, _) in TAG_GROUPS.items():
            group_box.addItem(name, k)
        val_edit = QLineEdit()
        val_edit.setPlaceholderText("如：高血压 / 青霉素过敏 / 需轮椅协助")
        form.addRow("标签类别", group_box)
        form.addRow("标签内容", val_edit)
        dialog_actions(dlg, form, "添加")
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        text = val_edit.text().strip()
        if not text:
            return
        mid = self.selected_member["id"]
        self.request(
            "POST", f"/coordination/members/{mid}/tags",
            {"tag_group": group_box.currentData(), "label": text, "confirmed": True},
            then=lambda _: self.refresh_member_tags(),
        )

    def delete_member_tag(self, tag_id: str):
        if not self.require_api():
            return
        self.request("DELETE", f"/coordination/tags/{tag_id}", then=lambda _: self.refresh_member_tags())

    def open_voice_studio(self):
        if not self.require_api():
            return
        VoicePickerDialog(self.api, is_household=False, parent=self).exec()

    def new_member(self):
        self.members_table.clearSelection()
        self.members_table.setCurrentCell(-1, -1)
        self.selected_member = None
        self.member_heading.setText("新增居民")
        self.member_name.clear()
        self.member_profile.clear()
        self.set_household_options()
        self.enroll_button.setEnabled(False)
        self.member_graph_button.setEnabled(False)
        self.life_button.setEnabled(False)
        self.member_actions.setEnabled(False)
        self.add_tag_button.setEnabled(False)
        self._render_member_tags([])
        self.member_name.setFocus()

    def save_member(self):
        if not self.require_api(): return
        data = {"name": self.member_name.text().strip(), "profile": self.member_profile.toPlainText()}
        if self.member_household.currentData() or (self.selected_member and self.selected_member.get("household_id")):
            data["household_id"] = self.member_household.currentData()
        if not data["name"]:
            self.error("请填写成员称呼。"); return
        member = self.selected_member
        if member:
            data["version"] = member["version"]
        def done(saved):
            self.member_search.clear()
            self.refresh_members(select_id=saved["id"])

        path = "/admin/members" + ("/" + member["id"] if member else "")
        self.request("PUT" if member else "POST", path, data, done)

    def set_household_options(self, selected=None):
        options = [("未绑定家庭", None)]
        options.extend((f"{row['name']} · {row['location']}" + ("（已撤销）" if row["revoked"] else ""), row["id"])
                       for row in self.device_rows if not row["revoked"] or row["id"] == selected)
        control = self.member_household
        if options != [(control.itemText(i), control.itemData(i)) for i in range(control.count())]:
            with QSignalBlocker(control):
                control.clear()
                for name, key in options:
                    control.addItem(name, key)
        control.setCurrentIndex(max(0, control.findData(selected)))

    def delete_member(self):
        if not self.selected_member or not self.require_api(): return
        member = self.selected_member
        if QMessageBox.question(self, "删除成员", f"删除 {member['name']} 的档案、声纹和全部个人记忆？此操作不能撤销。") != QMessageBox.StandardButton.Yes: return
        def done(_): self.new_member(); self.refresh_members(); self.refresh_memories()
        self.request("DELETE", "/admin/members/" + member["id"], then=done)

    def clear_voice(self):
        if not self.selected_member or not self.require_api(): return
        member = self.selected_member
        if QMessageBox.question(self, "清除声音", "清除这位成员的全部声音登记？之后需要重新录入。") != QMessageBox.StandardButton.Yes: return
        self.request("DELETE", f"/admin/members/{member['id']}/voice",
                     then=lambda _: self.refresh_members(select_id=member["id"]))

    def voice_prompt(self, member):
        dialog = QDialog(self)
        dialog.setWindowTitle("录入声音")
        dialog.resize(565, 290)
        form = QFormLayout(dialog)
        form.addRow(label(f"为 {member['name']} 录入约 15 秒声音", "section"))
        choice = QComboBox()
        choice.addItems([title for title, _ in ENROLLMENT_PROMPTS])
        form.addRow("录音方式", choice)
        text = label(ENROLLMENT_PROMPTS[0][1], "section")
        text.setMinimumHeight(76)
        choice.currentIndexChanged.connect(lambda index: text.setText(ENROLLMENT_PROMPTS[index][1]))
        form.addRow(text)
        form.addRow(label("请先确认本人同意。可用平时习惯的普通话或上海话说，录音处理后即丢弃。", "subtle"))
        dialog_actions(dialog, form, "开始录音")
        if dialog.exec() == QDialog.DialogCode.Accepted:
            return ENROLLMENT_PROMPTS[choice.currentIndex()][1]
        return None

    def enroll(self):
        if not self.selected_member or not self.require_api():
            self.error("请先保存并选中一位居民。")
            return
        if any(w.isVisible() and w.worker for w in self.windows):
            self.error("请先关闭正在收音的家庭端，再录入声音。")
            return
        try:
            sd = require_audio()
        except RuntimeError as error:
            self.error(str(error))
            return
        member = self.selected_member
        prompt = self.voice_prompt(member)
        if prompt is None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f"正在为 {member['name']} 录入声音")
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.resize(540, 270)
        box = QVBoxLayout(dialog)
        box.setContentsMargins(20, 18, 20, 16)
        box.setSpacing(12)
        display = label(prompt, "section")
        box.addWidget(display)
        meter = VoiceLevelMeter()
        box.addWidget(meter)
        quality_label = label("请保持室内相对安静，用平时说话的音量自然朗读…", "subtle")
        box.addWidget(quality_label)
        from PySide6.QtWidgets import QProgressBar
        progress_bar = QProgressBar()
        progress_bar.setRange(0, 150)
        progress_bar.setFormat("%v / 150")
        progress_bar.setTextVisible(False)
        progress_bar.setFixedHeight(10)
        box.addWidget(progress_bar)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        cancel_btn = QPushButton("取消")
        btn_row.addWidget(cancel_btn)
        box.addLayout(btn_row)
        dialog.show()

        start = None
        latest_rms = [0.0]
        chunks = []
        timer = QTimer(dialog)
        cancelled = threading.Event()
        cancel_btn.clicked.connect(lambda: cancelled.set())
        dialog.rejected.connect(lambda: cancelled.set())
        self.enroll_button.setEnabled(False)
        api = self.api

        def update_progress():
            if start is None:
                return
            elapsed = time.monotonic() - start
            rms = latest_rms[0]
            meter.push_level(rms)
            if elapsed >= 15.0:
                if display.text() != "正在分析并保存声纹特征…":
                    display.setText("正在分析并保存声纹特征…")
                    quality_label.setText("录音已完成，请稍候。")
                    cancel_btn.setEnabled(False)
            else:
                remain = max(0, int(15.5 - elapsed))
                if rms < 0.004:
                    quality_label.setText(f"剩余 {remain} 秒 · 声音偏小，请靠近麦克风正常说话")
                elif rms > 0.25:
                    quality_label.setText(f"剩余 {remain} 秒 · 音量偏大，请稍微远离一点")
                else:
                    quality_label.setText(f"剩余 {remain} 秒 · 收音清晰，请继续保持")
            progress_bar.setValue(min(150, int(elapsed * 10)))

        timer.timeout.connect(update_progress)
        timer.start(80)

        def record():
            nonlocal start
            import numpy as np
            if cancelled.is_set():
                return None
            start = time.monotonic()
            total_needed = 15 * 16000
            recorded = 0

            def _cb(indata, frames, _timing, _status):
                nonlocal recorded
                mono = indata[:, 0].copy()
                latest_rms[0] = float(np.sqrt(np.mean(mono * mono))) if len(mono) else 0.0
                chunks.append(mono)
                recorded += len(mono)

            with sd.InputStream(samplerate=16000, channels=1, dtype="float32", blocksize=1600, callback=_cb):
                while recorded < total_needed and not cancelled.is_set():
                    time.sleep(0.05)
            if cancelled.is_set() or not chunks:
                return None
            samples = np.concatenate(chunks)[:total_needed]
            payload = {"audio_b64": base64.b64encode(wav_bytes(samples)).decode()}
            return api.call("POST", f"/admin/members/{member['id']}/voice", payload, timeout=90)

        def done(result):
            if result is not None:
                self.refresh_members(select_id=member["id"])

        def finish():
            timer.stop()
            dialog.close()
            dialog.deleteLater()
            self.enroll_button.setEnabled(bool(self.selected_member))

        job = self.run_job(record, done, "正在录入声音…")
        job.signals.done.connect(finish)

    def refresh_memories(self):
        if not self.require_api():
            return

        def success(data):
            self.memory_rows = data
            self.render_memories()

        self.request("GET", "/admin/memories", then=success)

    def render_memories(self, _index=0):
        mode = self.memory_filter.currentIndex()
        self.visible_memories = [
            row for row in self.memory_rows
            if mode == 0 or (mode == 1 and not row["confirmed"])
            or (mode == 2 and not row["member_id"]) or (mode == 3 and row["confirmed"])
        ]
        self.memories_table.clearSelection()
        self.memories_table.setCurrentCell(-1, -1)
        self.update_staff_status()
        fill(self.memories_table, [
            (row["name"] or "待归属", row["text"].replace("\n", " "),
             datetime.fromtimestamp(row["captured"]).strftime("%m-%d %H:%M"),
             "已核实" if row["confirmed"] else "待核实")
            for row in self.visible_memories
        ])

    def edit_memory(self, checked=False, new=False, record=None):
        if not self.require_api():
            return
        index = self.memories_table.currentRow()
        if record is None and not new and 0 <= index < len(self.visible_memories):
            record = self.visible_memories[index]
        if record and record.get("kind") == "life":
            return self.open_life(record=record)
        if not new and record is None:
            self.status.setText("请选择一条记录。")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("新增服务记录" if new else "服务记录")
        dialog.resize(550, 360)
        form = QFormLayout(dialog)
        choice = QComboBox()
        choice.addItem("待归属", None)
        for member in self.member_rows:
            choice.addItem(member["name"], member["id"])
        if record:
            choice.setCurrentIndex(max(0, choice.findData(record["member_id"])))
            source = {"voice": "语音记录", "admin": "人工录入"}.get(record["source"], record["source"])
            place = record["location"]
            form.addRow("来源", label(f"{source} · {place}" if place else source, "subtle"))
        text = QTextEdit()
        text.setAcceptRichText(False)
        text.setPlainText(record["text"] if record else "")
        confirmed = QCheckBox("我已核实这条记录")
        confirmed.setChecked(bool(record and record["confirmed"]))
        form.addRow("居民", choice)
        form.addRow("内容", text)
        form.addRow(confirmed)
        dialog_actions(dialog, form)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        content = text.toPlainText().strip()
        if not content:
            self.status.setText("请填写记录内容。")
            return
        data = {"text": content, "member_id": choice.currentData(),
                "confirmed": confirmed.isChecked(), "version": record["version"] if record else 1}
        path = "/admin/memories" + ("/" + record["id"] if record else "")
        def done(_):
            self.refresh_memories()
            self.refresh_knowledge()

        self.request("PUT" if record else "POST", path, data, done)

    def delete_memory(self):
        if not self.require_api():
            return
        index = self.memories_table.currentRow()
        if not 0 <= index < len(self.visible_memories):
            self.status.setText("请选择一条记录。")
            return
        record = self.visible_memories[index]
        if QMessageBox.question(self, "删除记录", "删除这条记录？家庭端将无法再回忆这条内容。",
                                defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        def done(_):
            self.refresh_memories()
            self.refresh_knowledge()

        self.request("DELETE", "/admin/memories/" + record["id"] + "?version=" + str(record["version"]), then=done)

    def refresh_devices(self):
        if not self.require_api(): return
        self.request("GET", "/admin/devices", then=self.show_families)

    def show_families(self, data, observed_at=None):
        index = self.devices_table.currentRow()
        key = self.device_rows[index]["id"] if 0 <= index < len(self.device_rows) else None
        self.device_rows = data
        selected_household = self.member_household.currentData()
        if self.selected_member and self.member_household.count() <= 1:
            selected_household = self.selected_member.get("household_id") or selected_household
        self.set_household_options(selected_household)
        if self.api and self.graph_dialog.isVisible():
            self.knowledge.set_directory(self.device_rows, self.member_rows)
        now = time.time() if observed_at is None else observed_at
        fill(self.devices_table, [
            (row["name"], row["location"], "已撤销" if row["revoked"] else
             "● 在线" if family_online(row, now) else "○ 离线",
             datetime.fromtimestamp(row["last_seen"]).strftime("%m-%d %H:%M") if row["last_seen"] else "尚未连接",
             row.get("interactions", 0)) for row in data
        ])
        for i, row in enumerate(data):
            if row["id"] == key:
                self.devices_table.selectRow(i)
                break

    def create_device(self):
        if not self.require_api():
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("登记这台电脑")
        dialog.resize(470, 210)
        form = QFormLayout(dialog)
        name, location = QLineEdit(), QLineEdit()
        form.addRow("家庭端名称", name)
        form.addRow("使用地点", location)
        dialog_actions(dialog, form, "登记设备")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        payload = {"name": name.text().strip(), "location": location.text().strip()}
        if not all(payload.values()):
            self.error("请填写家庭端名称和使用地点。")
            return
        api = self.api
        try:
            ca_pem = api.public_certificate()
        except (OSError, ValueError):
            self.error("无法读取连接证书。请在社区端重新选择证书后再登记。")
            return

        def register():
            device = api.call("POST", "/admin/devices", payload)
            try:
                save_device(device, api.url, ca_pem)
            except (OSError, ValueError) as error:
                try:
                    api.call("DELETE", "/admin/devices/" + device["device_id"])
                except Exception:
                    logging.getLogger(__name__).exception("Could not revoke unassigned household device")
                raise RuntimeError("家庭端登记未能保存，请检查应用数据权限。") from error

        def success(_):
            self.refresh_devices()
            self.status.setText("这台电脑已登记，可以打开家庭端。")

        self.run_job(register, success)

    def revoke_device(self):
        if not self.require_api(): return
        index = self.devices_table.currentRow()
        if not 0 <= index < len(self.device_rows): return
        record = self.device_rows[index]
        if QMessageBox.question(self,"撤销设备",f"撤销 {record['name']} 的连接权限？") != QMessageBox.StandardButton.Yes: return
        self.request("DELETE", "/admin/devices/" + record["id"], then=lambda _: self.refresh_devices())

    def preview(self):
        window = OrbWindow(preview=True); self.windows.append(window); window.show()

    def open_terminal(self):
        args = ["terminal"] if getattr(sys, "frozen", False) else ["-m", "community_butler", "terminal"]
        started, _ = QProcess.startDetached(sys.executable, args)
        if not started:
            self.error("家庭端暂时无法打开。")

    local_connection = staticmethod(local_connection)

    def refresh_status(self):
        from .runtime import discover_llm
        config = settings()
        endpoint, ca_file = self.local_connection(config)
        if config["llm_url"]:
            model = f"已配置 API · {config['llm_model']}"
        else:
            model = "自动使用本机模型" if discover_llm(config) else "基础问答"
        self.model_status.setText("问答模型 · " + model)
        self.status_request += 1
        request_id = self.status_request
        self.service_status.setText("正在检查本机后台…")
        self.speech_status.setText("语音模型 · 待检查")
        self.sync_service_action()

        def online(result):
            if request_id != self.status_request:
                return
            self.service_status.setText("本机后台可连接")
            names = {"asr": "语音识别", "speaker": "声纹识别", "diarization": "讲话者分离", "tts": "语音播报"}
            missing = [names[key] for key in names if not result["models"].get(key)]
            recognition = "吴语识别模型" if result.get("asr_profile") == "wu" else "普通话识别模型"
            self.speech_status.setText("语音模型 · 缺少 " + "、".join(missing) if missing else f"语音模型 · 已就绪（{recognition}）")
            if hasattr(self, "voice_metrics"):
                self.voice_metrics.update_metrics(result)
            self.sync_service_action(online=True)

        def offline(_):
            if request_id != self.status_request:
                return
            running = self.server_process and self.server_process.state() != QProcess.ProcessState.NotRunning
            self.service_status.setText("后台正在启动或暂不可连接" if running else "本机后台未连接")
            self.sync_service_action()

        self.run_job(lambda: API(endpoint, ca_file=ca_file).call("GET", "/health", timeout=2),
                     online, label="", on_error=offline)

    def sync_service_action(self, online=False):
        process = self.server_process
        active = bool(process and process.state() != QProcess.ProcessState.NotRunning)
        self.service_action.setText("停止后台" if active else "后台已启动" if online else "启动后台")
        self.service_action.setEnabled(active or not online)

    def toggle_service(self):
        process = self.server_process
        if process and process.state() != QProcess.ProcessState.NotRunning:
            answer = QMessageBox.question(self, "停止后台", "停止后，已连接的家庭端将暂时无法使用。继续停止？",
                                          defaultButton=QMessageBox.StandardButton.No)
            if answer == QMessageBox.StandardButton.Yes:
                self.service_status.setText("正在停止后台…")
                self.service_action.setEnabled(False)
                process.terminate()
                QTimer.singleShot(3000, lambda: process.kill() if self.server_process is process
                                  and process.state() != QProcess.ProcessState.NotRunning else None)
            return
        self.start_local()

    def start_local(self):
        if self.server_process and self.server_process.state() != QProcess.ProcessState.NotRunning:
            return
        endpoint, _ = self.local_connection(settings())
        process = QProcess(self)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.setStandardOutputFile(str(home() / "server.log"), QIODevice.OpenModeFlag.Append)

        def stopped(*_):
            if self.server_process is not process:
                return
            self.server_process = None
            self.status_request += 1
            self.service_status.setText("本机后台已停止 · 可打开日志查看原因")
            self.speech_status.setText("语音模型 · 待检查")
            self.sync_service_action()
            if self.api and self.api.url == endpoint:
                self.logout()
            process.deleteLater()

        def failed(error):
            if error == QProcess.ProcessError.FailedToStart:
                stopped()
                self.service_status.setText("本机后台启动失败 · 请查看日志")

        def after_start():
            self.skip_auto_login = False
            self.auto_retries = 0
            self.connect_at_start()

        process.started.connect(lambda: QTimer.singleShot(800, after_start))
        process.finished.connect(stopped)
        process.errorOccurred.connect(failed)
        self.status_request += 1
        self.server_process = process
        args = ["server"] if getattr(sys, "frozen", False) else ["-m", "community_butler", "server"]
        self.service_status.setText("正在启动后台…")
        process.start(sys.executable, args)
        self.sync_service_action()

    def configure(self):
        self.edit_settings(
            "问答模型",
            {"llm_url": "AI API 地址", "llm_model": "AI 模型 ID", "llm_api_key": "AI API Key"},
            "地址留空时自动查找本机模型。使用外部 API 时，开放问答会发送本次问题的转写。",
        )

    def configure_voice(self):
        config = settings()
        dialog = QDialog(self)
        dialog.setWindowTitle("语音与声纹参数")
        dialog.resize(540, 260)
        form = QFormLayout(dialog)
        fields = {}
        specs = (
            ("tts_speed", "播报语速（0.75–1.20，老人推荐 0.90）"),
            ("vad_threshold", "人声检测灵敏度（0.25–0.80，越低越灵敏）"),
            ("speaker_threshold", "声纹匹配阈值（0.45–0.85，默认 0.62）"),
            ("speaker_margin", "声纹区分间隔（0.05–0.30，默认 0.12）"),
            ("guardian_pin", "家庭端监护人口令（防老人误删用药计划，默认 1234）"),
            ("voice_clone_url", "声音克隆服务地址（留空则使用免费本地多预设人声）"),
            ("voice_clone_api_key", "声音克隆 API Key（可选，仅云端克隆服务需要）"),
        )
        for key, title in specs:
            field = QLineEdit(str(config.get(key, "")))
            if key == "voice_clone_api_key":
                field.setEchoMode(QLineEdit.EchoMode.Password)
            fields[key] = field
            form.addRow(title, field)
        form.addRow(label("保存后新会话与重启后台即生效；留空克隆地址时自动启用免费多款中文预设人声。", "subtle"))
        dialog_actions(dialog, form)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            tts_speed = float(fields["tts_speed"].text().strip())
            vad_threshold = float(fields["vad_threshold"].text().strip())
            speaker_threshold = float(fields["speaker_threshold"].text().strip())
            speaker_margin = float(fields["speaker_margin"].text().strip())
            guardian_pin = fields["guardian_pin"].text().strip() or "1234"
            if not (0.72 <= tts_speed <= 1.25):
                raise ValueError("播报语速需在 0.72 到 1.25 之间。")
            if not (0.20 <= vad_threshold <= 0.85):
                raise ValueError("人声检测灵敏度需在 0.20 到 0.85 之间。")
            if not (0.40 <= speaker_threshold <= 0.90):
                raise ValueError("声纹匹配阈值需在 0.40 到 0.90 之间。")
            if not (0.04 <= speaker_margin <= 0.35):
                raise ValueError("声纹区分间隔需在 0.04 到 0.35 之间。")
            if len(guardian_pin) < 4:
                raise ValueError("监护人口令至少 4 位。")
            config.update(
                tts_speed=round(tts_speed, 2),
                vad_threshold=round(vad_threshold, 2),
                speaker_threshold=round(speaker_threshold, 2),
                speaker_margin=round(speaker_margin, 2),
                guardian_pin=guardian_pin,
                voice_clone_url=fields["voice_clone_url"].text().strip(),
                voice_clone_api_key=fields["voice_clone_api_key"].text().strip(),
            )
            save_settings(config)
            self.status.setText("语音与声纹参数已保存。")
        except ValueError as error:
            self.error(str(error))

    def configure_advanced(self):
        self.edit_settings(
            "后台高级设置",
            {"models_dir": "语音模型目录", "host": "监听地址", "port": "端口",
             "tls_cert": "HTTPS 证书文件", "tls_key": "HTTPS 私钥文件"},
            "同一台电脑使用默认设置即可。跨电脑连接时需要配置 HTTPS。",
        )

    def edit_settings(self, title, labels, note):
        config = settings()
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(610, 250)
        form = QFormLayout(dialog)
        fields = {}
        for key, title in labels.items():
            field = QLineEdit(str(config[key]))
            if key == "llm_api_key":
                field.setEchoMode(QLineEdit.EchoMode.Password)
            if key == "llm_url":
                field.setPlaceholderText("服务商的 Base URL 或完整请求地址")
            fields[key] = field
            form.addRow(title, field)
        form.addRow(label(note, "subtle"))
        dialog_actions(dialog, form)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            for key, field in fields.items():
                config[key] = int(field.text()) if key == "port" else field.text().strip()
            if "port" in fields:
                if not 1 <= config["port"] <= 65535:
                    raise ValueError("端口范围为 1–65535。")
                if not config["host"] or not config["models_dir"]:
                    raise ValueError("请填写监听地址和语音模型目录。")
                if bool(config["tls_cert"]) != bool(config["tls_key"]):
                    raise ValueError("请同时填写 HTTPS 证书和私钥。")
                if config["host"] not in ("127.0.0.1", "localhost", "::1") and not config["tls_cert"]:
                    raise ValueError("对外监听须填写 HTTPS 证书和私钥。")
            elif config["llm_url"]:
                chat_endpoint(config["llm_url"], config["llm_api_key"])
                if not config["llm_model"]:
                    raise ValueError("请填写服务商提供的模型 ID。")
            save_settings(config)
            self.status.setText("设置已保存，重启后台后生效。")
            self.refresh_status()
        except (OSError, ValueError) as error:
            self.error(str(error))

    def open_log(self):
        path = home() / "server.log"
        if not path.is_file():
            self.status.setText("暂无后台日志。启动后台后会生成日志。")
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.status.setText("后台日志位于 " + str(path))

    def open_chat_logs(self):
        from .chat_log import ConversationLogger
        folder = ConversationLogger().directory
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            self.status.setText("对话记录位于 " + str(folder))

    def backup(self):
        if not self.require_api():
            return
        endpoint, _ = self.local_connection(settings())
        connected, local = urlsplit(self.api.url), urlsplit(endpoint)
        loopback = ("127.0.0.1", "localhost", "::1")
        same_loopback = (connected.hostname in loopback and local.hostname in loopback
                         and (connected.scheme, connected.port, connected.path)
                         == (local.scheme, local.port, local.path))
        if self.api.url != endpoint and not same_loopback:
            self.error("请先连接本机后台，再备份本机数据。")
            return
        name = home() / f"backup-{datetime.now():%Y-%m-%d-%H%M%S}.sqlite3"
        filename, _ = QFileDialog.getSaveFileName(self, "保存数据库备份", str(name), "数据库 (*.sqlite3)")
        if filename:
            self.run_job(lambda: Store().backup(Path(filename)), lambda _: self.status.setText("数据备份已保存。"))

    def closeEvent(self, event):
        process = self.server_process
        running = process and process.state() != QProcess.ProcessState.NotRunning
        if running and QMessageBox.question(
            self, "关闭工作台", "关闭将停止本工作台启动的后台及本机终端。继续关闭？",
            defaultButton=QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            event.ignore()
            return
        self.skip_auto_login = True
        self.auth_generation += 1
        if self.role == "operations":
            self.operations_timer.stop()
        else:
            self.care_panel.stop()
        for window in self.windows:
            window.close()
        if running:
            process.terminate()
            if not process.waitForFinished(3000):
                process.kill()
                process.waitForFinished(1000)
        event.accept()


def main(device_file=None, preview=False, role="community", family=False):
    app=QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    load_fonts()
    app.setStyleSheet(STYLE)
    app.setFont(QFont("Microsoft YaHei UI",10))
    if family or device_file:
        try:
            config = load_device(device_file) if device_file else choose_family()
            if config is None:
                return 0
            if not device_file and config.get("local_test_device") and is_shared_workspace():
                endpoint, certificate = local_connection(settings())
                config.update(server_url=endpoint, ca_pem=API(endpoint, ca_file=certificate).public_certificate())
            window = OrbWindow(config)
        except ValueError as error:
            QMessageBox.warning(None, "家庭端", str(error))
            return 1
        except (OSError, RuntimeError):
            logging.getLogger(__name__).exception("Could not open household")
            QMessageBox.warning(None, "家庭端", "家庭端暂时无法打开。请检查麦克风和社区端登记状态。")
            return 1
    else:
        window = OrbWindow(preview=True) if preview else Workbench(role)
    window.show()
    return app.exec()


def load_fonts():
    # Also makes headless native render tests use the actual Windows Chinese font.
    import os
    font_root = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for name in ("msyh.ttc", "segoeui.ttf"):
        file = font_root / name
        if file.exists():
            QFontDatabase.addApplicationFont(str(file))
