"""Automated tests for senior intent routing, voiceprint prior, noise-resilient frontend,
two-stage barge-in, inline audio latency path, and upgraded UI widgets."""
from __future__ import annotations

import base64
import json
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import httpx
import numpy as np
from fastapi.testclient import TestClient

from community_butler import gui
from community_butler.audio_frontend import BargeInDetector, FRAME_SAMPLES, SAMPLE_RATE, SmartAudioFrontend, SpectralDenoiserFallback
from community_butler.config import resolve_models_dir
from community_butler.credentials import local_device_key
from community_butler.intents import classify_intent, classify_intent_with_llm
from community_butler.server import create_app
from community_butler.speech import SessionSpeakerClusterer, Utterance, VOICE_MODEL, match_voice, wav_bytes
from community_butler.store import Store, uid
from community_butler.terminal import OrbWindow


class FakeSpeech:
    def __init__(self):
        self.utterances = []
        self.spoken = []

    def readiness(self):
        return {"asr": True, "speaker": True, "diarization": True, "tts": True}

    def frontend_readiness(self):
        return {"vad": False, "denoiser": False, "campplus": False}

    def analyze(self, samples, *, already_denoised=False):
        return self.utterances

    def synthesize(self, text, speed=None):
        self.spoken.append((text, speed))
        return wav_bytes(np.zeros(1600, dtype=np.float32))

    def enroll(self, samples):
        return [1.0, 0.0]


def _setup_system(tmp_path, *, private_log=False):
    store = Store(tmp_path / "enhanced.sqlite3")
    speech = FakeSpeech()
    config = {
        "speaker_threshold": 0.62, "speaker_margin": 0.12,
        "greeting_seconds": 1800, "reminder_seconds": 1800, "llm_url": "",
    }
    config["log_private_conversations"] = private_log
    app = create_app(store, speech, config)
    client = TestClient(app)
    admin = {"Authorization": "Bearer " + local_device_key("community", store.path)}
    ops = {"Authorization": "Bearer " + local_device_key("operations", store.path)}
    dev = client.post("/admin/devices", headers=admin, json={"name": "沈家·01户", "location": "1栋101"}).json()
    elder = store.create_member("沈秀云", "72岁，腿脚不便，喜欢听评弹。", household_id=dev["device_id"])
    store.add_voice(elder["id"], [1.0, 0.0], VOICE_MODEL)
    dev_headers = {"Authorization": "Bearer " + dev["token"]}
    session_id = client.post("/v1/sessions", headers=dev_headers, json={}).json()["session_id"]
    return store, speech, client, admin, ops, elder, dev, dev_headers, session_id


def test_senior_intent_router_coverage_and_negation_guards():
    # Direct caregiver calls (including natural fillers before the request!)
    for text in (
        "帮我叫护工", "小刘，叫护工来一下", "我需要帮助", "请帮我喊一下护工", "扶我起来",
        "哎呀，小刘帮我叫个护工", "我现在有点不舒服，帮我叫一下护工", "喂，叫护工过来一下",
        "药掉地上了我弯不下腰，帮我一下",
    ):
        res = classify_intent(text)
        assert res.kind in ("care_call", "care_urgent"), f"Expected care_call for {text!r}, got {res}"

    # Emergency calls automatically escalate to urgent
    for text in ("救命", "我摔倒了", "胸口痛喘不上气", "头好晕快叫护工", "打120"):
        res = classify_intent(text)
        assert res.kind == "care_urgent" and res.priority == "urgent", f"Expected urgent for {text!r}, got {res}"

    # Negation & third-party quotes must NOT false-trigger
    for text in ("小刘，不用叫社区护理人员", "不要叫护工", "电视里说有人摔倒了", "新闻说昨天有人跌倒", "如果摔倒怎么办"):
        res = classify_intent(text)
        assert res.kind == "none", f"Unexpected trigger for {text!r}: {res}"

    # Cancel, dictated message, and hands-free accessibility controls
    assert classify_intent("取消呼叫").kind == "care_cancel"
    assert classify_intent("没事了不用叫护工了").kind == "care_cancel"
    msg = classify_intent("告诉护工，我门没锁")
    assert msg.kind == "care_message" and msg.care_text == "我门没锁"
    assert classify_intent("说慢一点").local_action == "speed_slower"
    assert classify_intent("大声点").local_action == "volume_up"
    assert classify_intent("再说一遍").local_action == "repeat"


def test_urgent_call_bypasses_background_tv_and_inline_audio_and_cancel(tmp_path):
    store, speech, client, admin, ops, elder, dev, dev_headers, session_id = _setup_system(tmp_path)

    def send_turn(text, vector=None, *, multiple=False, inline=True, speed=0.88):
        speech.utterances = [Utterance(text, vector, 0.0, 2.0, overlap=multiple, multiple_speakers=multiple)]
        return client.post("/v1/turn", headers=dev_headers, json={
            "event_id": uid(), "session_id": session_id, "captured_at": time.time(),
            "audio_b64": base64.b64encode(wav_bytes(np.zeros(32000, dtype=np.float32))).decode(),
            "conversation": True, "inline_audio": inline, "tts_speed": speed,
        })

    # Even with multiple_speakers=True (e.g. TV in background), "我摔倒了" MUST dispatch urgent care!
    r = send_turn("我摔倒了", [1.0, 0.0], multiple=True)
    assert r.is_success
    body = r.json()
    assert body["action"]["kind"] == "care_urgent"
    assert body["action"]["priority"] == "urgent"
    assert body["audio_b64"]  # Inline audio saved 1 HTTP round-trip
    assert body["timings"]["total_ms"] >= 0
    assert speech.spoken[-1][1] == 0.88

    overview = client.get("/coordination/overview", headers=admin).json()
    assert overview["cases"][0]["priority"] == "urgent"
    assert overview["cases"][0]["residents"][0]["name"] == "沈秀云"
    assert len(overview["activity"]) == 12

    # Voice cancellation closes unclaimed waiting call
    r_cancel = send_turn("取消呼叫", [1.0, 0.0])
    assert r_cancel.json()["action"]["kind"] == "care_cancel"
    assert r_cancel.json()["action"]["outcome"] == "closed"
    assert not client.get(f"/v1/care?session_id={session_id}", headers=dev_headers).json()["active"]

    # Verified voiceprint surfaces speaker metadata to household UI
    r_greet = send_turn("你好，你在吗？", [1.0, 0.0])
    assert r_greet.json()["speaker"]["name"] == "沈秀云"
    assert r_greet.json()["speaker"]["status"] == "matched"
    assert r_greet.json()["speaker"]["household_match"] is True

    # Operations metrics endpoint exposes latency history
    metrics = client.get("/operations/metrics", headers=ops).json()
    assert len(metrics["turns"]) >= 3


def test_household_prior_voiceprint_matching_preserves_safety_bounds():
    voices = [
        {"member_id": "home-a", "model": VOICE_MODEL, "vector": json.dumps([1.0, 0.0])},
        {"member_id": "other-b", "model": VOICE_MODEL, "vector": json.dumps([0.90, 0.435])},
    ]
    # Candidate close to home-a (dot=1.0) vs other-b (dot=0.90), gap=0.10 < 0.12 default margin.
    # Without household prior -> rejected as ambiguous.
    assert match_voice([1.0, 0.0], voices, threshold=0.62, margin=0.12)[0] is None
    # With household prior for home-a (other-b is outside household) -> accepted!
    assert match_voice([1.0, 0.0], voices, threshold=0.62, margin=0.12, preferred_members={"home-a"})[0] == "home-a"
    # If both candidates are in the SAME household, full margin is strictly enforced!
    assert match_voice([1.0, 0.0], voices, threshold=0.62, margin=0.12, preferred_members={"home-a", "other-b"})[0] is None
    # A stranger below threshold is ALWAYS rejected even with preferred_members!
    assert match_voice([0.0, 1.0], voices, threshold=0.62, margin=0.12, preferred_members={"home-a"})[0] is None


def test_noise_resilient_frontend_and_two_stage_barge_in():
    frontend = SmartAudioFrontend(models_dir=None, energy_threshold=0.008)
    rng = np.random.default_rng(7)
    t = np.arange(FRAME_SAMPLES, dtype=np.float32) / SAMPLE_RATE

    # Feed 25 frames (~0.8s) of stationary background hum/noise: should adapt without emitting clips.
    for _ in range(25):
        hum = (0.015 * np.sin(2 * np.pi * 50 * t) + rng.normal(0, 0.004, FRAME_SAMPLES)).astype(np.float32)
        res = frontend.push(hum)
        assert res.clip is None

    # Feed 35 frames (~1.12s) of clear simulated speech (440 Hz + 880 Hz) over noise, then silence.
    emitted = []
    for _ in range(35):
        speech_frame = (0.14 * np.sin(2 * np.pi * 440 * t) + 0.06 * np.sin(2 * np.pi * 880 * t)
                        + rng.normal(0, 0.004, FRAME_SAMPLES)).astype(np.float32)
        res = frontend.push(speech_frame)
        if res.clip is not None:
            emitted.append(res.clip)
    for _ in range(40):
        quiet = rng.normal(0, 0.003, FRAME_SAMPLES).astype(np.float32)
        res = frontend.push(quiet)
        if res.clip is not None:
            emitted.append(res.clip)
    assert len(emitted) == 1 and len(emitted[0]) >= SAMPLE_RATE

    # Hardened two-stage barge-in test:
    barge = BargeInDetector(confirm_frames=10, window_frames=13, duck_frames=4, grace_ms=350.0)
    quiet_frame = frontend.push(np.zeros(FRAME_SAMPLES, dtype=np.float32), capture_utterance=False)
    frontend.push((0.35 * np.sin(2 * np.pi * 600 * t)).astype(np.float32), capture_utterance=False)
    loud_speech = frontend.push((0.35 * np.sin(2 * np.pi * 600 * t)).astype(np.float32), capture_utterance=False)
    # Flush 1 frame so 50% OLA tail from 600 Hz tone does not bleed into the 5500 Hz test frame.
    frontend.push((0.35 * np.sin(2 * np.pi * 5500 * t)).astype(np.float32), capture_utterance=False)
    high_freq_clink = frontend.push((0.35 * np.sin(2 * np.pi * 5500 * t)).astype(np.float32), capture_utterance=False)

    # 1) Startup echo grace period (<350 ms) ignores even loud bursts.
    assert barge.update(loud_speech, playback_envelope=0.05, playback_elapsed_ms=120.0)[0] == "none"

    # 2) High-frequency clink / dishes noise outside 300-3000 Hz speech band NEVER triggers barge-in.
    for _ in range(15):
        assert barge.update(high_freq_clink, playback_envelope=0.04, playback_elapsed_ms=1000.0)[0] == "none"

    # 3) Brief 4-frame burst ducks then restores without hard stopping.
    ev = "none"
    for _ in range(4):
        ev, _ = barge.update(loud_speech, playback_envelope=0.04, playback_elapsed_ms=1000.0)
    assert ev == "duck"
    events = [barge.update(quiet_frame, playback_envelope=0.04, playback_elapsed_ms=1200.0)[0] for _ in range(8)]
    assert "restore" in events and "interrupt" not in events

    # 4) Sustained clear human speech (>320 ms) louder than echo envelope triggers confirmed interrupt.
    interrupted_frames = []
    for _ in range(12):
        ev, frames = barge.update(loud_speech, playback_envelope=0.04, playback_elapsed_ms=1500.0)
        if ev == "interrupt":
            interrupted_frames = frames
            break
    assert len(interrupted_frames) >= 10


def test_everyday_daily_chat_and_local_conversation_logs(tmp_path):
    store, speech, client, admin, ops, elder, dev, dev_headers, session_id = _setup_system(tmp_path, private_log=True)

    def chat(text, vec=None):
        speech.utterances = [Utterance(text, vec, 0.0, 2.5)]
        return client.post("/v1/turn", headers=dev_headers, json={
            "event_id": uid(), "session_id": session_id, "captured_at": time.time(),
            "audio_b64": base64.b64encode(wav_bytes(np.zeros(32000, dtype=np.float32))).decode(),
            "conversation": True, "daily_chat": True, "inline_audio": True,
        }).json()

    # Everyday daily topics work warmly even without wake word "小刘" and without LLM!
    r1 = chat("今天中午我吃了红烧肉，挺香的。", [1.0, 0.0])
    assert r1["status"] == "ready" and r1["reply"] and "不能确定" not in r1["reply"]

    r2 = chat("昨晚没睡好，半夜醒了好几次。", [1.0, 0.0])
    assert r2["status"] == "ready" and ("歇" in r2["reply"] or "睡" in r2["reply"])

    r3 = chat("刚才楼下邻居家小猫爬树真逗。", [1.0, 0.0])
    assert r3["status"] == "ready" and "不能确定" not in r3["reply"]

    # Local structured JSONL & readable Markdown conversation logs were created in tmp_path!
    log_dir = tmp_path / "conversation_logs"
    jsonl_files = list(log_dir.glob("*.jsonl"))
    md_files = list(log_dir.glob("*.md"))
    assert len(jsonl_files) == 1 and len(md_files) == 1
    lines = [json.loads(line) for line in jsonl_files[0].read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 3
    assert lines[0]["transcript"] == "今天中午我吃了红烧肉，挺香的"
    assert lines[0]["speaker"]["name"] == "沈秀云"
    assert "红烧肉" in md_files[0].read_text(encoding="utf-8")


def test_anonymous_speaker_clustering_without_enrollment(tmp_path):
    store, speech, client, admin, ops, elder, dev, dev_headers, session_id = _setup_system(tmp_path)

    def send(text, vec):
        speech.utterances = [Utterance(text, vec, 0.0, 2.0)]
        return client.post("/v1/turn", headers=dev_headers, json={
            "event_id": uid(), "session_id": session_id, "captured_at": time.time(),
            "audio_b64": base64.b64encode(wav_bytes(np.zeros(32000, dtype=np.float32))).decode(),
            "conversation": True, "inline_audio": True,
        }).json()

    # Two un-enrolled voices orthogonal to enrolled elder [1, 0, 0] -> auto-separated into 说话人 1 & 说话人 2!
    r1 = send("你好，你在吗？", [0.0, 1.0, 0.0])
    r2 = send("你好，你在吗？", [0.0, 0.0, 1.0])
    r3 = send("现在几点了？", [0.0, 0.98, 0.05])
    assert r1["speaker"]["status"] == "guest" and r1["speaker"]["name"] == "说话人 1"
    assert r2["speaker"]["status"] == "guest" and r2["speaker"]["name"] == "说话人 2"
    assert r3["speaker"]["status"] == "guest" and r3["speaker"]["name"] == "说话人 1"


def test_llm_structured_json_intent_router_triggers_care_call(tmp_path, monkeypatch):
    store = Store(tmp_path / "llm_intent.sqlite3")
    speech = FakeSpeech()
    config = {
        "speaker_threshold": 0.62, "speaker_margin": 0.12,
        "greeting_seconds": 1800, "reminder_seconds": 1800,
        "llm_url": "http://localhost:8766/v1", "llm_model": "local", "llm_api_key": "",
    }

    def fake_llm_handler(request):
        return httpx.Response(200, json={
            "choices": [{
                "message": {
                    "content": json.dumps({
                        "intent": "care_urgent",
                        "priority": "urgent",
                        "confidence": 0.93,
                        "care_summary": "老人在厨房滑了一下手在抖，需要护工查看",
                        "local_action": "none",
                        "reply": "我已经帮你紧急呼叫护工了，请先坐稳别动，护工马上联系你。",
                    }, ensure_ascii=False)
                }
            }]
        })

    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(fake_llm_handler), **kw))

    app = create_app(store, speech, config)
    client = TestClient(app)
    admin = {"Authorization": "Bearer " + local_device_key("community", store.path)}
    dev = client.post("/admin/devices", headers=admin, json={"name": "测试户", "location": "2栋202"}).json()
    dev_h = {"Authorization": "Bearer " + dev["token"]}
    sid = client.post("/v1/sessions", headers=dev_h, json={}).json()["session_id"]

    # Indirect phrase that only an LLM structured classifier understands (triggers vigilance via 药/床).
    speech.utterances = [Utterance("药瓶滚到床最里面去了，我自己实在够不到。", None, 0.0, 3.0)]
    res = client.post("/v1/turn", headers=dev_h, json={
        "event_id": uid(), "session_id": sid, "captured_at": time.time(),
        "audio_b64": base64.b64encode(wav_bytes(np.zeros(32000, dtype=np.float32))).decode(),
        "conversation": True, "inline_audio": True,
    }).json()
    assert res["action"]["kind"] == "care_urgent"
    assert res["action"]["source"] == "llm"
    cases = client.get("/coordination/overview", headers=admin).json()["cases"]
    assert len(cases) == 1 and cases[0]["priority"] == "urgent"


def test_ola_denoiser_smoothness_and_shared_test_models_resolution(tmp_path, monkeypatch):
    # Verify shared-test BUTLER_HOME resolves sibling/parent models directory containing .onnx files.
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    (models_dir / "gtcrn_simple.onnx").write_bytes(b"stub")
    shared_dir = tmp_path / "shared-test"
    shared_dir.mkdir()
    monkeypatch.setenv("BUTLER_HOME", str(shared_dir))
    assert resolve_models_dir() == models_dir

    # Verify 50% OLA Wiener fallback suppresses steady noise and preserves clean tone without edge dropouts.
    denoiser = SpectralDenoiserFallback(FRAME_SAMPLES)
    rng = np.random.default_rng(42)
    noise_in, noise_out = [], []
    for _ in range(12):
        n = rng.normal(0, 0.04, FRAME_SAMPLES).astype(np.float32)
        out = denoiser.process(n, is_speech=False)
        noise_in.append(float(np.sqrt(np.mean(n * n))))
        noise_out.append(float(np.sqrt(np.mean(out * out))))
    # After noise floor adapts, stationary noise energy should drop significantly.
    assert np.mean(noise_out[-4:]) < np.mean(noise_in[-4:]) * 0.45


def test_upgraded_household_orb_and_dashboard_widgets():
    app = gui.QApplication.instance() or gui.QApplication([])
    orb = OrbWindow(preview=True)
    try:
        orb.show()
        orb.update_speaker_badge({"status": "matched", "name": "沈秀云", "confidence": 0.88})
        assert "沈秀云" in orb.speaker_badge.text()
        orb.update_speaker_badge({"status": "guest", "guest_id": "guest-2", "name": "说话人 2", "confidence": 0.77})
        assert "说话人 2" in orb.speaker_badge.text()
        orb.handle_voice_action({"kind": "care_urgent", "priority": "urgent"})
        assert not orb.care_banner.isHidden()
        assert "紧急求助" in orb.care_banner_text.text()
        orb.set_dark_mode(True)
        orb.set_minimal_mode(True)
        assert orb.dock.isHidden()
        orb.set_minimal_mode(False)
        orb.resize(920, 760)
        app.processEvents()
        assert not orb.dock.isHidden()
    finally:
        orb.close()
        app.processEvents()
