"""Exercise native Qt widgets against a real TLS server with isolated fixture data."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import httpx
from PySide6.QtWidgets import QApplication
from community_butler.client import API
from community_butler.gui import Workbench, STYLE, load_fonts
from community_butler.terminal import OrbWindow
from community_butler.store import Store, uid
from community_butler.credentials import load_registration
from create_tls_certificate import create


def main():
    data = root / ".runtime" / ("ui-tls-" + uid()[:8])
    data.mkdir(parents=True)
    cert, key = create(["localhost", "127.0.0.1"], data / "tls")
    (data / "server.json").write_text(json.dumps({"port":19765, "models_dir":str(data/"no-models"),
        "tls_cert":str(cert), "tls_key":str(key)}), encoding="utf-8")
    store = Store(data/"community.sqlite3")
    sample = store.create_member("小林（测试）", "喜欢散步；希望出门前提醒带钥匙。")
    store.add_memory("我今天去了市场，买了些水果。", sample["id"], location="社区入口", kind="self_report")
    store.create_device("入口电脑（测试）", "社区入口")
    logfile = (data / "server.log").open("wb")
    env = dict(os.environ, BUTLER_HOME=str(data), PYTHONIOENCODING="utf-8")
    os.environ["BUTLER_HOME"] = str(data)
    process = subprocess.Popen([sys.executable, "-m", "community_butler", "server"], cwd=root,
        env=env, stdout=logfile, stderr=logfile,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    app = QApplication([])
    app.setStyle("Fusion"); load_fonts(); app.setStyleSheet(STYLE)
    window = Workbench()
    operator = Workbench("operations")
    nursing = Workbench("care")
    errors = []
    window.error = lambda message: errors.append(message)
    def wait_until(predicate, timeout=15):
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            app.processEvents()
            if errors:raise RuntimeError("UI error: "+str(errors))
            if predicate():return
            time.sleep(.025)
        raise TimeoutError("Native UI operation did not finish")
    try:
        api = API("https://127.0.0.1:19765", ca_file=cert)
        for _ in range(80):
            try:
                api.call("GET", "/health", timeout=1);break
            except Exception:
                if process.poll() is not None:raise RuntimeError("Server exited: "+str(data/"server.log"))
                time.sleep(.1)
        else:raise RuntimeError("TLS server did not start")
        try:
            API("https://127.0.0.1:19765").call("GET", "/health", timeout=2)
            raise AssertionError("Untrusted certificate was accepted")
        except httpx.ConnectError:
            pass
        window.show()
        wait_until(lambda: window.api is not None and not window.jobs)
        wait_until(lambda: operator.api is not None and nursing.api is not None and operator.community_picker.count() == 2)
        assert window.members_table.rowCount()==1
        assert window.memories_table.rowCount()==1
        assert window.devices_table.rowCount()==1
        assert window.community_overview.tree.nodes["community"].text() == "挪德卡莱"
        assert len(operator.operations_overview.network.nodes) == 2
        issued = window.api.call("POST", "/coordination/carers", {"name": "异地护理测试"})
        nursing.logout()
        nursing.login(registration={"version": 1, "role": "care", "address": api.url,
                                   "certificate": api.public_certificate(), **issued})
        wait_until(lambda: nursing.api is not None and not nursing.jobs)
        assert load_registration("care")["id"] == issued["id"]
        nursing.logout()
        nursing.login()
        wait_until(lambda: nursing.api is not None and not nursing.jobs)
        assert nursing.api.call("GET", "/auth/session")["name"] == "异地护理测试"
        window.tabs.setCurrentIndex(0)
        window.new_member()
        window.member_name.setText("小雨（测试）")
        window.member_profile.setPlainText("偏好简短提醒。")
        window.save_member()
        wait_until(lambda:not window.jobs and window.members_table.rowCount()==2)
        window.members_table.selectRow(1)
        app.processEvents()
        window.member_profile.setPlainText("偏好简短提醒；喜欢听故事。")
        window.save_member()
        wait_until(lambda:not window.jobs)
        assert any("听故事" in row["profile"] for row in window.member_rows)
        screenshot=data/"screenshots";screenshot.mkdir(exist_ok=True)
        app.processEvents();window.grab().save(str(screenshot/"members.png"))
        window.tabs.setCurrentIndex(1);app.processEvents();window.grab().save(str(screenshot/"memories.png"))
        orb=OrbWindow(preview=True);orb.show();app.processEvents();orb.grab().save(str(screenshot/"orb.png"))
        orb.toggle();assert orb.mode=="paused"
        orb.toggle();assert orb.mode=="listening"
        orb.close()
        window.logout();wait_until(lambda:not window.jobs)
        assert window.members_table.rowCount()==0 and window.memories_table.rowCount()==0
        assert window.staff_content.currentWidget() is not window.tabs
        report={"local_device_connection":True,"tls_device_import_and_reconnect":True,
                "community_and_operations_charts":True,"native_member_create_edit":True,"memory_and_device_tables":True,
                "logout_clears_private_views":True,"orb_render_pause_resume":True,
                "trusted_https":True,"untrusted_certificate_rejected":True}
        (root/".runtime/ui-tls-report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
        print(json.dumps(report,indent=2))
    finally:
        window.close()
        operator.close()
        nursing.close()
        process.terminate()
        try:process.wait(timeout=5)
        except subprocess.TimeoutExpired:process.kill();process.wait(timeout=3)
        logfile.close()


if __name__=="__main__":main()
