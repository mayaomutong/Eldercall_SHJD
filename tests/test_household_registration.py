"""Household registration keeps credentials internal and outlives its form."""
import json
import os
from concurrent.futures import ThreadPoolExecutor

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from community_butler import gui
from community_butler.client import saved_devices
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit
import shiboken6


@pytest.mark.parametrize("with_certificate", [False, True])
def test_registration_saves_internally_after_dialog_destroyed(tmp_path, monkeypatch, with_certificate):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("BUTLER_HOME", str(tmp_path / "data"))
    window = gui.Workbench()
    window.skip_auto_login = True
    dialogs, jobs, requests = [], [], []

    class FakeAPI(gui.API):
        url = "https://butler.example.test:8765"

        def __init__(self):
            self.ca_file, self.ca_pem = "", ""

        def call(self, method, path, payload):
            requests.append((method, path, payload))
            return {"device_id": "test-device", "token": "test-only-token", **payload}

    window.api = FakeAPI()
    pem = "-----BEGIN CERTIFICATE-----\npublic-test-certificate\n-----END CERTIFICATE-----"
    if with_certificate:
        certificate = tmp_path / "test-ca.pem"
        certificate.write_text(pem, encoding="utf-8")
        window.api.ca_file = certificate

    def accept(dialog):
        dialogs.append(dialog)
        fields = dialog.findChildren(QLineEdit)
        fields[0].setText("  入口终端  ")
        fields[1].setText("  社区入口  ")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", accept)
    monkeypatch.setattr(window, "run_job", lambda fn, success: jobs.append((fn, success)))
    monkeypatch.setattr(window, "refresh_devices", lambda: None)
    def unexpected_file_dialog(*_):
        pytest.fail("Household registration and launch must not show file dialogs")

    monkeypatch.setattr(gui.QFileDialog, "getSaveFileName", unexpected_file_dialog)
    monkeypatch.setattr(gui.QFileDialog, "getOpenFileName", unexpected_file_dialog)
    try:
        window.create_device()
        assert len(jobs) == 1
        # Force the original failure condition before the queued worker runs.
        for dialog in dialogs:
            shiboken6.delete(dialog)
        window.api.ca_file = ""
        window.api = None
        fn, success = jobs[0]
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(fn).result(timeout=5)
        success(result)
        assert requests == [("POST", "/admin/devices",
                             {"name": "入口终端", "location": "社区入口"})]
        saved = tmp_path / "data" / "devices" / "test-device.device.json"
        data = json.loads(saved.read_text(encoding="utf-8"))
        assert data["server_url"] == FakeAPI.url
        assert data["token"] == "test-only-token"
        assert data["protocol"] == 1
        assert data.get("ca_pem") == (pem if with_certificate else None)
        assert list(saved.parent.iterdir()) == [saved]
        assert gui.choose_family(window) == data
        assert list(saved.parent.iterdir()) == [saved]
    finally:
        window.deleteLater()
        app.processEvents()


def test_reading_household_registration_does_not_create_app_files(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("BUTLER_HOME", str(data))
    assert not saved_devices()
    assert not data.exists()
