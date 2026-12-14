from datetime import datetime

from community_butler import gui
from community_butler.terminal import OrbWindow
from community_butler.voice_prompts import ENROLLMENT_PROMPTS
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest


def test_staff_workflow_filters_records_and_clears_private_views(tmp_path, monkeypatch):
    app = gui.QApplication.instance() or gui.QApplication([])
    monkeypatch.setenv("BUTLER_HOME", str(tmp_path))
    window = gui.Workbench()
    members = []
    records = [
        {"id": "note-one", "member_id": None, "name": None, "text": "需要核实", "confirmed": False,
         "captured": datetime.now().timestamp()},
        {"id": "note-two", "member_id": "member-one", "name": "测试居民", "text": "喜欢散步",
         "confirmed": True, "captured": datetime.now().timestamp()},
    ]

    class FakeAPI:
        def __init__(self, url, token, **_):
            self.url = url
            self.token = token

        def call(self, method, path, data=None, timeout=None):
            if path == "/auth/session":
                return {"role": "community"}
            if path.endswith("/memories"):
                return records
            if path.endswith("/devices"):
                return []
            if path == "/coordination/overview":
                now = datetime.now().timestamp()
                household = {"id": "home-one", "name": "测试家庭", "location": "一号楼",
                             "interactions": 7, "last_seen": now - 2, "revoked": 0}
                case = {"id": "call-one", "device_id": household["id"], "name": household["name"],
                        "location": household["location"], "state": "waiting", "created": now,
                        "assignee": None, "assignee_name": None, "messages": []}
                return {"community_name": "挪德卡莱", "observed_at": now,
                        "summary": dict(waiting=1, active=0, families=1, families_online=1, carers=0, carers_online=0),
                        "cases": [case], "carers": [], "families": [household]}
            assert path.endswith("/members")
            if method == "POST":
                saved = {**data, "id": "member-one", "voice_count": 0, "version": 1}
                members.append(saved)
                return saved
            return members

    def run_synchronously(job, done=None, label="", on_error=None):
        result = job()
        if done:
            done(result)

    monkeypatch.setattr(gui, "API", FakeAPI)
    monkeypatch.setattr(gui, "local_device_key", lambda _: "test-token")
    monkeypatch.setattr(window, "run_job", run_synchronously)
    try:
        assert window.staff_content.currentWidget() is not window.tabs
        window.care_panel.unseen.add("call-one")
        window.login()
        assert window.staff_content.currentWidget() is window.tabs
        assert [window.tabs.tabText(i) for i in range(window.tabs.count())] == ["概览", "聊天与呼叫", "人员信息"]
        assert window.tabs.currentWidget() is window.desk_overview
        assert window.desk_overview.metrics["waiting"].text() == "1"
        overview = window.community_overview
        assert overview.tree.nodes["community"].text() == "挪德卡莱"
        assert overview.calls.counts[0].text() == "1"
        assert overview.tree.nodes["family:home-one"].node.status == "待接单"
        overview.tree.nodes["family"].click()
        assert "family:home-one" not in overview.tree.nodes
        overview.search.setText("一号")
        overview.tree.nodes["family:home-one"].click()
        assert "累计语音互动 7 次" in overview.node_details.text()
        overview.node_case.click()
        assert window.tabs.currentWidget() is window.care_panel
        assert window.care_panel.selected == "call-one"
        window.tabs.setCurrentIndex(0)

        window.new_member()
        window.member_name.setText("测试居民")
        window.save_member()
        assert window.selected_member["id"] == "member-one"
        assert window.enroll_button.isEnabled()
        window.member_search.setText("没有匹配的称呼")
        assert window.members_table.rowCount() == 0
        window.member_search.clear()
        assert window.members_table.currentRow() == 0

        window.memory_filter.setCurrentIndex(2)
        assert [row["id"] for row in window.visible_memories] == ["note-one"]
        window.memory_filter.setCurrentIndex(3)
        assert [row["id"] for row in window.visible_memories] == ["note-two"]
        window.logout()
        assert window.staff_content.currentWidget() is not window.tabs
        assert not overview.tree.nodes and not overview.node_case.isVisible()
        assert not window.member_rows and not window.visible_memories and not window.member_name.text()
    finally:
        window.close()
        app.processEvents()


def test_operations_network_selects_community_and_preserves_scope_on_refresh(tmp_path, monkeypatch):
    app = gui.QApplication.instance() or gui.QApplication([])
    monkeypatch.setenv("BUTLER_HOME", str(tmp_path))
    monkeypatch.setattr(gui.Workbench, "refresh_status", lambda self: None)
    window = gui.Workbench("operations")
    window.skip_auto_login = True
    rows = [dict(id=f"zone-{i}", name=f"测试社区 {i}", families=2, families_online=1,
                 carers=1, carers_online=1, waiting=i, active=0) for i in range(7)]

    class FakeAPI:
        def call(self, method, path, timeout):
            assert method == "GET" and path == "/operations/communities"
            return rows

    window.api = FakeAPI()
    monkeypatch.setattr(window, "run_job", lambda fn, done, **_: done(fn()))
    try:
        window.refresh_communities()
        dashboard = window.operations_overview
        assert len(dashboard.network.nodes) == 7
        dashboard.network.nodes["zone-2"].click()
        assert window.community_picker.currentData() == "zone-2"
        assert dashboard.calls.counts[0].text() == "2"
        dashboard.next.click()
        assert window.community_picker.currentData() == "zone-6"
        assert set(dashboard.network.nodes) == {"server", "zone-6"}
        rows[-1]["waiting"] = 8
        window.refresh_communities()
        assert dashboard.calls.counts[0].text() == "8"
        assert dashboard.network.nodes["zone-6"].node.state == "waiting"
        dashboard.network.nodes["server"].click()
        assert dashboard.focus_title.text() == "全部社区"
        assert dashboard.family.total == 14
        dashboard.set_stale()
        assert "上次数据" in dashboard.freshness.text()
    finally:
        window.close()
        app.processEvents()


def test_maintenance_keeps_question_model_separate_from_network(tmp_path, monkeypatch):
    app = gui.QApplication.instance() or gui.QApplication([])
    monkeypatch.setenv("BUTLER_HOME", str(tmp_path))
    monkeypatch.setattr(gui.Workbench, "refresh_status", lambda self: None)
    window = gui.Workbench("operations")

    def fill_model(dialog):
        assert dialog.windowTitle() == "问答模型"
        address, model, key = dialog.findChildren(gui.QLineEdit)
        address.setText("https://example.test/v1")
        model.setText("test-model")
        key.setText("test-only-key")
        assert key.echoMode() == gui.QLineEdit.EchoMode.Password
        return gui.QDialog.DialogCode.Accepted

    try:
        assert window.role == "operations" and not hasattr(window, "members_table")
        monkeypatch.setattr(gui.QDialog, "exec", fill_model)
        window.configure()
        config = gui.settings()
        assert config["llm_url"] == "https://example.test/v1"
        assert config["llm_model"] == "test-model"
        assert config["llm_api_key"] == "test-only-key" and config["port"] == 8765
    finally:
        window.close()
        app.processEvents()


def test_elder_control_pauses_and_resumes_by_keyboard_and_pointer():
    app = gui.QApplication.instance() or gui.QApplication([])
    orb = OrbWindow(preview=True)
    try:
        orb.show()
        app.processEvents()
        assert orb.control.text() == ""
        QTest.keyClick(orb.control, Qt.Key.Key_Space)
        assert orb.mode == "paused" and not orb.timer.isActive()
        assert orb.control.accessibleName() == "恢复聆听"
        QTest.mouseClick(orb.control, Qt.MouseButton.LeftButton)
        assert orb.mode == "listening" and orb.timer.isActive()
        assert not orb.menu_button.isHidden()
        orb.toggle_menu()
        assert orb.menu_button.isHidden()
        orb.toggle_menu()
        assert not orb.menu_button.isHidden()
        orb.show_captions("你好", "你好，我在听。")
        orb.resize(460, 470)
        app.processEvents()
        assert orb.assistant_caption.text() == "你好，我在听。"
        assert orb.captions_panel.geometry().top() > orb.control.geometry().bottom()
        assert not hasattr(orb, "guide_button")
    finally:
        orb.close()
        app.processEvents()


def test_voice_enrollment_can_use_guided_or_free_speech(tmp_path, monkeypatch):
    app = gui.QApplication.instance() or gui.QApplication([])
    monkeypatch.setenv("BUTLER_HOME", str(tmp_path))
    window = gui.Workbench()
    try:
        for selected in (0, 2):
            def choose(dialog):
                picker = dialog.findChild(gui.QComboBox)
                assert picker.count() == len(ENROLLMENT_PROMPTS)
                picker.setCurrentIndex(selected)
                return gui.QDialog.DialogCode.Accepted

            monkeypatch.setattr(gui.QDialog, "exec", choose)
            assert window.voice_prompt({"name": "测试居民"}) == ENROLLMENT_PROMPTS[selected][1]
    finally:
        window.close()
        app.processEvents()
