import base64
import os
import time
from datetime import datetime, timedelta

import numpy as np
import pytest
from fastapi.testclient import TestClient

from community_butler.credentials import local_device_key
from community_butler.intents import classify_intent
from community_butler.rag import CommunityRAG
from community_butler.server import create_app
from community_butler.speech import Utterance, VOICE_MODEL, read_wav, wav_bytes
from community_butler.store import Store, uid
from community_butler.v2_seed import ensure_v2_seed
from community_butler.voice_cloning import VOICE_PRESETS, shape_voice_wav, synthesize_with_profile


class FakeSpeech:
    def __init__(self):
        self.utterances = [Utterance("你好。", [1.0, 0.0], 0, 2)]
        self.spoken = []

    def readiness(self):
        return {"asr": True, "speaker": True, "diarization": True, "tts": True}

    def analyze(self, samples):
        return self.utterances

    def synthesize(self, text):
        self.spoken.append(text)
        t = np.linspace(0, 0.4, 6400, dtype=np.float32)
        wave = (0.25 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
        return wav_bytes(wave)

    def enroll(self, samples):
        return [1.0, 0.0]


@pytest.fixture
def v2_system(tmp_path, monkeypatch):
    monkeypatch.setenv("BUTLER_HOME", str(tmp_path))
    store = Store(tmp_path / "v2.sqlite3")
    member = store.create_member("张奶奶", profile="独居，喜安静")
    store.add_voice(member["id"], [1.0, 0.0], VOICE_MODEL)
    speech = FakeSpeech()
    config = {
        "speaker_threshold": 0.62,
        "speaker_margin": 0.12,
        "greeting_seconds": 1800,
        "reminder_seconds": 1800,
        "llm_url": "",
        "guardian_pin": "1234",
        "voice_clone_url": "",
        "voice_clone_api_key": "",
    }
    app = create_app(store, speech, config)
    ensure_v2_seed(store)
    client = TestClient(app)
    admin = {"Authorization": "Bearer " + local_device_key("community", store.path)}
    carer = client.post("/coordination/carers", headers=admin, json={"name": "护工小周", "area": "东区"}).json()
    care_headers = {"Authorization": "Bearer " + carer["token"]}
    dev = client.post("/admin/devices", headers=admin, json={"name": "客厅终端", "location": "3号楼201"}).json()
    store.update_member(member["id"], "张奶奶", "独居，喜安静", member["version"], household_id=dev["device_id"])
    dev_headers = {"Authorization": "Bearer " + dev["token"]}
    session_id = client.post("/v1/sessions", headers=dev_headers, json={}).json()["session_id"]
    return {
        "store": store,
        "speech": speech,
        "client": client,
        "admin": admin,
        "care": care_headers,
        "device": dev,
        "device_id": dev["device_id"],
        "dev_headers": dev_headers,
        "session_id": session_id,
        "member": member,
        "tmp_path": tmp_path,
    }


def _send_turn(ctx, text, *, conversation=True, daily_chat=True):
    ctx["speech"].utterances = [Utterance(text, [1.0, 0.0], 0, 3)]
    body = {
        "event_id": uid(),
        "session_id": ctx["session_id"],
        "captured_at": time.time(),
        "audio_b64": base64.b64encode(wav_bytes(np.zeros(32000, dtype=np.float32))).decode(),
        "conversation": conversation,
        "daily_chat": daily_chat,
    }
    return ctx["client"].post("/v1/turn", headers=ctx["dev_headers"], json=body)


# ---------------------------------------------------------------------------
# 1. Free Multi-Preset Voices + Authorized Family Voice Cloning
# ---------------------------------------------------------------------------

def test_voice_presets_shaping_and_fallback(v2_system):
    client = v2_system["client"]
    dev_h = v2_system["dev_headers"]

    res = client.get("/v1/voices", headers=dev_h)
    assert res.status_code == 200
    data = res.json()
    assert len(data["presets"]) == len(VOICE_PRESETS) == 5

    # Select low-pitched male preset and preview audio
    sel = client.post("/v1/voices/select", headers=dev_h, json={"preset_ref": "preset:chenshu_calm"})
    assert sel.status_code == 200
    assert sel.json()["speaker_ref"] == "preset:chenshu_calm"

    prev = client.post("/v1/voices/preview", headers=dev_h, json={"preset_ref": "preset:night_soothe", "text": "您好，吃药时间到了。"})
    assert prev.status_code == 200
    wav_out = base64.b64decode(prev.json()["audio_b64"])
    samples = read_wav(wav_out)
    assert len(samples) > 1000

    # Pure NumPy shaping produces finite non-empty WAV
    base_wav = v2_system["speech"].synthesize("测试")
    shaped = shape_voice_wav(base_wav, pitch=0.82, warmth=0.35)
    shaped_samples = read_wav(shaped)
    assert len(shaped_samples) > 1000 and np.all(np.isfinite(shaped_samples))


def test_family_voice_clone_requires_consent_pin_and_falls_back(v2_system):
    client = v2_system["client"]
    dev_h = v2_system["dev_headers"]
    clip_4s = base64.b64encode(wav_bytes(np.zeros(16000 * 4, dtype=np.float32))).decode()
    clip_1s = base64.b64encode(wav_bytes(np.zeros(16000, dtype=np.float32))).decode()

    # Wrong Guardian PIN -> 403
    r_pin = client.post("/v1/voices/enroll-family", headers=dev_h, json={
        "name": "女儿小敏", "relation": "女儿", "audio_b64": clip_4s,
        "consent_confirmed": True, "guardian_pin": "9999",
    })
    assert r_pin.status_code == 403

    # Missing explicit consent -> 422
    r_no_consent = client.post("/v1/voices/enroll-family", headers=dev_h, json={
        "name": "女儿小敏", "relation": "女儿", "audio_b64": clip_4s,
        "consent_confirmed": False, "guardian_pin": "1234",
    })
    assert r_no_consent.status_code == 422

    # Clip too short (<3s) -> 422
    r_short = client.post("/v1/voices/enroll-family", headers=dev_h, json={
        "name": "女儿小敏", "relation": "女儿", "audio_b64": clip_1s,
        "consent_confirmed": True, "guardian_pin": "1234",
    })
    assert r_short.status_code == 422

    # Valid enrollment saves sample under BUTLER_HOME/voice_samples and activates profile
    r_ok = client.post("/v1/voices/enroll-family", headers=dev_h, json={
        "name": "女儿小敏", "relation": "女儿", "audio_b64": clip_4s,
        "consent_confirmed": True, "guardian_pin": "1234", "provider": "cosyvoice_local",
    })
    assert r_ok.status_code == 200
    profile = r_ok.json()
    assert bool(profile["consent_confirmed"]) is True
    assert os.path.isfile(profile["sample_path"])
    assert str(v2_system["tmp_path"]) in profile["sample_path"]

    # When clone URL is empty (free fallback), synthesize_with_profile seamlessly returns preset WAV
    out = synthesize_with_profile(v2_system["speech"], "妈，记得吃降压药。", profile, {"voice_clone_url": ""})
    assert len(read_wav(out)) > 1000


# ---------------------------------------------------------------------------
# 2. Community Information & Public Safety RAG Knowledge Base
# ---------------------------------------------------------------------------

def test_community_and_safety_rag_retrieval_expiry_and_turn(v2_system):
    store = v2_system["store"]
    client = v2_system["client"]
    admin = v2_system["admin"]

    rag = CommunityRAG(store)
    ans_fraud, meta_fraud = rag.answer("有人打电话说我孙子出车祸让我马上转账，是真的吗？")
    assert ans_fraud is not None and meta_fraud is not None
    assert "96110" in ans_fraud or "转账" in ans_fraud or "公安" in meta_fraud["source_org"]
    assert len(ans_fraud) <= 105

    ans_gas, meta_gas = rag.answer("家里闻到煤气味怎么办？")
    assert ans_gas is not None and ("燃气" in ans_gas or "开窗" in ans_gas or "阀门" in ans_gas)

    ans_canteen, _ = rag.answer("助老食堂几点开饭？")
    assert ans_canteen is not None and ("食堂" in ans_canteen or "11点" in ans_canteen)

    # Expired article must NOT be retrieved
    expired = client.post("/admin/knowledge", headers=admin, json={
        "category": "notice",
        "title": "已过期停水测试通知",
        "summary": "昨天下午全小区停水两小时。",
        "content": "昨天下午全小区停水两小时。",
        "source_org": "物业",
        "valid_until": time.time() - 3600,
    }).json()
    assert all(h["id"] != expired["id"] for h in rag.search("停水测试通知"))

    # Promote article to community schedule
    art = client.post("/admin/knowledge", headers=admin, json={
        "category": "activity",
        "title": "周六太极养生课",
        "summary": "周六上午8点半在中心广场练太极。",
        "content": "欢迎老年人参加太极养生课，请穿宽松鞋服。",
        "source_org": "挪德卡莱居委会",
    }).json()
    sched = client.post(f"/admin/knowledge/{art['id']}/to-schedule?time_of_day=08:30&date_rule=weekly:sat", headers=admin)
    assert sched.status_code == 200
    assert sched.json()["scope"] == "community"

    # Voice turn hits RAG directly for public safety question
    turn_res = _send_turn(v2_system, "小刘，家里闻到煤气味怎么办？")
    assert turn_res.status_code == 200
    body = turn_res.json()
    assert body["reply"] and ("阀门" in body["reply"] or "开窗" in body["reply"] or "燃气" in body["reply"])


# ---------------------------------------------------------------------------
# 3. 3-Terminal Health Management & Personal Tags
# ---------------------------------------------------------------------------

def test_three_terminal_health_tags_and_pin_guard(v2_system):
    client = v2_system["client"]
    mid = v2_system["member"]["id"]

    # Community adds condition tag
    t1 = client.post(f"/coordination/members/{mid}/tags", headers=v2_system["admin"], json={
        "tag_group": "condition", "label": "高血压二级",
    })
    assert t1.status_code == 200

    # Care adds mobility tag
    t2 = client.post(f"/coordination/members/{mid}/tags", headers=v2_system["care"], json={
        "tag_group": "mobility", "label": "下楼需搀扶",
    })
    assert t2.status_code == 200

    # Household with wrong PIN -> 403
    bad = client.post("/v1/household/tags", headers=v2_system["dev_headers"], json={
        "member_id": mid, "tag_group": "allergy", "label": "海鲜过敏", "guardian_pin": "0000",
    })
    assert bad.status_code == 403

    # Household with correct PIN -> 200
    t3 = client.post("/v1/household/tags", headers=v2_system["dev_headers"], json={
        "member_id": mid, "tag_group": "allergy", "label": "青霉素过敏", "guardian_pin": "1234",
    })
    assert t3.status_code == 200

    # Resident listing includes all 3 tags
    residents = client.get("/v1/household/residents", headers=v2_system["dev_headers"]).json()
    labels = {t["label"] for r in residents if r["id"] == mid for t in r["tags"]}
    assert {"高血压二级", "下楼需搀扶", "青霉素过敏"}.issubset(labels)


# ---------------------------------------------------------------------------
# 4. Elder Protection Guardrail (Voice cannot delete/modify medication plans)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("phrase", [
    "小刘，把吃药提醒删了",
    "以后别提醒我吃药了",
    "把降压药提醒取消掉",
    "帮我把吃药计划改成明天",
])
def test_elder_protection_blocks_voice_schedule_deletion(v2_system, phrase):
    intent = classify_intent(phrase)
    assert intent is not None and intent.kind == "protected_refusal"

    store = v2_system["store"]
    mid = v2_system["member"]["id"]
    sched = store.create_schedule(
        scope="member", member_id=mid, device_id=v2_system["device_id"],
        kind="medication", title="早间降压药", spoken_text="张奶奶，该吃早间降压药了。",
        time_of_day="08:00", date_rule="daily", dosage_note="1片温水送服", locked=True,
    )
    before_count = len(store.schedules(active_only=True))

    res = _send_turn(v2_system, phrase)
    assert res.status_code == 200
    reply = res.json()["reply"]
    assert "不能" in reply and ("家属" in reply or "社区" in reply or "安全" in reply)
    # Schedule MUST remain intact and active
    assert len(store.schedules(active_only=True)) == before_count
    assert any(s["id"] == sched["id"] for s in store.schedules(active_only=True))
    # Audit note MUST be logged in unverified review queue for staff/family review
    notes = store.memories()
    assert any("安全护栏拦截" in n["text"] for n in notes)


def test_household_schedule_delete_requires_guardian_pin(v2_system):
    client = v2_system["client"]
    dev_h = v2_system["dev_headers"]
    created = client.post("/v1/household/schedules", headers=dev_h, json={
        "kind": "medication", "title": "晚间降糖药", "time_of_day": "19:30",
        "dosage_note": "饭前一片", "guardian_pin": "1234",
    })
    assert created.status_code == 200
    sid = created.json()["id"]
    assert bool(created.json()["locked"]) is True

    # Wrong PIN rejected
    assert client.delete(f"/v1/household/schedules/{sid}?guardian_pin=0000", headers=dev_h).status_code == 403
    # Valid PIN succeeds
    assert client.delete(f"/v1/household/schedules/{sid}?guardian_pin=1234", headers=dev_h).status_code == 200


# ---------------------------------------------------------------------------
# 5. Proactive Reminders, Voice Ack/Snooze, Missed Alerts & Month Calendar
# ---------------------------------------------------------------------------

def test_proactive_reminder_delivery_voice_ack_snooze_and_calendar(v2_system):
    store = v2_system["store"]
    client = v2_system["client"]
    dev_h = v2_system["dev_headers"]
    now = datetime.now()
    due_hm = (now - timedelta(minutes=2)).strftime("%H:%M")

    # Clear seeded schedules so test timing is 100% deterministic at any clock minute
    with store.db() as db:
        db.execute("DELETE FROM schedule_logs")
        db.execute("DELETE FROM schedules")

    sched = store.create_schedule(
        scope="household", device_id=v2_system["device_id"],
        kind="medication", title="测试定时降压药", spoken_text="张奶奶，现在该吃降压药了。",
        time_of_day=due_hm, date_rule="daily", dosage_note="温水送服1片", locked=True,
    )

    # Month calendar API returns month_dots
    month_str = now.strftime("%Y-%m")
    cal_res = client.get(f"/coordination/schedules?month={month_str}", headers=v2_system["admin"])
    assert cal_res.status_code == 200
    cal_data = cal_res.json()
    assert now.strftime("%Y-%m-%d") in cal_data["month_dots"]
    assert "medication" in cal_data["month_dots"][now.strftime("%Y-%m-%d")]

    # Household polls due reminders -> gets audio + log_id
    due_res = client.get(f"/v1/reminders/due?session_id={v2_system['session_id']}", headers=dev_h)
    assert due_res.status_code == 200
    reminders = [r for r in due_res.json()["reminders"] if r["schedule_id"] == sched["id"]]
    assert len(reminders) == 1
    assert reminders[0]["audio_b64"]
    log_id = reminders[0]["log_id"]

    # Voice snooze postpones reminder
    snz = _send_turn(v2_system, "等会儿，十分钟后再提醒我")
    assert snz.status_code == 200
    assert "十分钟后" in snz.json()["reply"]

    # Simulate unconfirmed reminder past 25 min -> appears in missed_reminders & overview
    with store.db() as db:
        db.execute(
            "UPDATE schedule_logs SET status='delivered', delivered_at=?, snooze_until=NULL WHERE id=?",
            (time.time() - 1500, log_id),
        )
    overview = client.get("/coordination/overview", headers=v2_system["admin"]).json()
    assert any(m["id"] == log_id for m in overview["missed_reminders"])

    # Voice ack marks reminder completed -> no longer in missed_reminders
    ack = _send_turn(v2_system, "已经吃过药了")
    assert ack.status_code == 200
    assert "已" in ack.json()["reply"] and "记录" in ack.json()["reply"]
    overview_after = client.get("/coordination/overview", headers=v2_system["admin"]).json()
    assert all(m["id"] != log_id for m in overview_after["missed_reminders"])


# ---------------------------------------------------------------------------
# 6. Native PySide6 V2 UI Smoke Tests
# ---------------------------------------------------------------------------

def test_v2_native_widgets_smoke():
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from community_butler.calendar_ui import HouseholdScheduleDialog, MonthCalendarGrid, ScheduleBoard
    from community_butler.knowledge_ui import KnowledgeBasePanel
    from community_butler.terminal import OrbWindow
    from community_butler.voice_picker_ui import VoicePickerDialog

    app = QApplication.instance() or QApplication([])

    class DummyAPI:
        def call(self, method, path, payload=None, timeout=10):
            if "/coordination/schedules" in path:
                return {"date": "2026-12-07", "items": [], "all": [], "missed": [], "month_dots": {"2026-12-07": ["medication", "activity"]}}
            if "/coordination/knowledge" in path:
                return {"categories": {}, "articles": []}
            if "/v1/schedules/today" in path:
                return {"date": "2026-12-07", "items": []}
            if "/v1/voices" in path or "/coordination/voices" in path:
                return {"presets": [p.to_dict() for p in VOICE_PRESETS], "profiles": [], "active": None, "clone_configured": False}
            return {}

    class DummyHost:
        def __init__(self, api_obj):
            self.api = api_obj
            self.member_rows = []
            self.device_rows = []
            self.role = "community"
            self.status = type("S", (), {"setText": lambda self, t: None})()

        def run_job(self, fn, then=None, label="", on_error=None):
            res = fn()
            if then:
                then(res)

        def error(self, msg):
            pass

    api = DummyAPI()
    host = DummyHost(api)
    grid = MonthCalendarGrid()
    grid.set_month_dots({"2026-12-07": ["medication", "activity"]})
    grid.show()

    board = ScheduleBoard(host, role="community")
    board.show()

    kb = KnowledgeBasePanel(host)
    kb.show()

    picker = VoicePickerDialog(api, is_household=True)
    picker.show()

    hsd = HouseholdScheduleDialog(api)
    hsd.show()

    # Household OrbWindow proactive reminder banner has ONLY ack & snooze (NO delete button)
    orb = OrbWindow(preview=True)
    orb.resize(460, 470)
    orb.show()
    app.processEvents()
    QTest.qWait(50)
    assert orb.captions_panel.geometry().top() > orb.control.geometry().bottom()
    orb.show_proactive_reminder({
        "log_id": "log-1", "kind": "medication", "title": "早间降压药",
        "spoken_text": "该吃降压药了", "dosage_note": "1片温水送服", "time_of_day": "08:00",
    })
    assert not orb.reminder_banner.isHidden()
    assert "删除" not in orb.reminder_ack_btn.text()
    assert "删除" not in orb.reminder_snooze_btn.text()
    for w in (grid, board, kb, picker, hsd, orb):
        w.close()
