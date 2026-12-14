import base64
import json
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from community_butler.config import chat_endpoint, validate_server_url
from community_butler.coordination import Coordination, DEFAULT_COMMUNITY
from community_butler.credentials import local_device_key
from community_butler.dialogue import Dialogue, constrain, memory_kind
from community_butler.server import create_app
from community_butler.speech import Utterance, VOICE_MODEL, match_voice, read_wav, wav_bytes
from community_butler.store import Store, token_hash, uid


class FakeSpeech:
    def __init__(self):
        self.utterances = [Utterance("我今天去了市场。", [1.0,0.0], 0, 4)]
        self.spoken = []
        self.hook = None
    def readiness(self): return {"asr":True,"speaker":True,"diarization":True,"tts":True}
    def analyze(self, samples):
        if self.hook:self.hook()
        return self.utterances
    def synthesize(self, text):
        self.spoken.append(text)
        return wav_bytes(np.zeros(1600,dtype=np.float32))
    def enroll(self, samples):return [1.0,0.0]


@pytest.fixture
def system(tmp_path):
    store=Store(tmp_path/"test.sqlite3")
    member=store.create_member("小林")
    store.add_voice(member["id"],[1.0,0.0],VOICE_MODEL)
    speech=FakeSpeech()
    config={"speaker_threshold":0.62,"speaker_margin":0.12,"greeting_seconds":1800,"reminder_seconds":1800,"llm_url":""}
    app=create_app(store,speech,config)
    client=TestClient(app)
    token = local_device_key("community", store.path)
    admin={"Authorization":"Bearer "+token}
    def device(location):
        record=client.post("/admin/devices",headers=admin,json={"name":location,"location":location}).json()
        header={"Authorization":"Bearer "+record["token"]}
        session=client.post("/v1/sessions",headers=header,json={}).json()["session_id"]
        return record,header,session
    a=device("入口");b=device("活动室")
    return store,speech,client,admin,member,a,b


def turn(client,device,event=None,*,conversation=False):
    _,headers,session=device
    body={"event_id":event or uid(),"session_id":session,"captured_at":time.time(),"audio_b64":base64.b64encode(wav_bytes(np.zeros(64000,dtype=np.float32))).decode(),"conversation":conversation}
    return client.post("/v1/turn",headers=headers,json=body)


@pytest.mark.parametrize("text,expected", [("小刘，你是谁？", True), ("小刘你能帮我做什么吗？", True),
                                         ("管家，你是谁？", False), ("管佳，你是谁？", False),
                                         ("你是谁？", False), ("小刘，我今天去了市场。", False)])
def test_only_xiaoliu_question_triggers_answer_for_unknown_voice(system, text, expected):
    _,speech,client,_,_,a,_=system
    speech.utterances=[Utterance(text,None,0,4)]
    result=turn(client,a)
    assert result.status_code==200
    assert bool(result.json()['response_id']) is expected


def test_family_greeting_speaks_without_voice_registration(system):
    store, speech, client, _, _, a, b = system
    speech.utterances = [Utterance("你好。你好。", None, 0, 2)]
    data = turn(client, a, conversation=True).json()
    assert data["status"] == "ready" and "我在听" in data["reply"]
    playback = client.post("/v1/playback", headers=a[1], json={"session_id": a[2], "response_id": data["response_id"]})
    assert playback.is_success and playback.json()["audio_b64"]
    assert not store.memories()

    speech.utterances = [Utterance("你好。", None, 0, 1, True, True),
                         Utterance("您好。", None, .2, 1.2, True, True)]
    assert "我在听" in turn(client, b, conversation=True).json()["reply"]
    assert not store.memories()

    speech.utterances = [Utterance("我今天去了市场。", None, 0, 4)]
    assert turn(client, b, conversation=True).json()["response_id"] is None


def test_family_short_conversation_and_text_when_synthesis_fails(system, monkeypatch):
    _, speech, client, _, _, a, _ = system
    speech.utterances = [Utterance("现在几点了。", None, 0, 2)]
    assert "点" in turn(client, a, conversation=True).json()["reply"]
    speech.utterances = [Utterance("我想和你聊聊天。", None, 0, 2)]

    def unavailable(_):
        raise RuntimeError("test synthesis failure")

    monkeypatch.setattr(speech, "synthesize", unavailable)
    result = turn(client, a, conversation=True).json()
    assert "想从哪里聊起" in result["reply"]
    assert result["audio_unavailable"] and not result["response_id"]


def test_xiaoliu_prefix_removed_from_memory_and_quiet_control(system):
    store,speech,client,_,member,a,_=system
    speech.utterances=[Utterance("小刘，我今天去了市场。",[1,0],0,4)]
    assert turn(client,a).status_code==200
    assert store.memories(member['id'])[0]['text']=="我今天去了市场。"
    speech.utterances=[Utterance("小刘，请安静。",[1,0],0,4)]
    assert turn(client,a).json()['response_id']
    assert speech.spoken[-1]=="好，我先安静下来。"
    assert len(store.memories(member['id']))==1


def test_auth_boundaries(system):
    _,_,client,_,_,a,_=system
    assert client.get("/admin/members").status_code==401
    assert client.get("/admin/members",headers=a[1]).status_code==401
    assert client.get("/docs").status_code==404
    assert client.get("/openapi.json").status_code==404


def test_household_memory_graph_enforces_scope_and_uses_current_records(system):
    store, _, client, admin, elder, home, _ = system
    device_id = home[0]["device_id"]
    second = client.post("/admin/members", headers=admin,
                         json={"name": "测试住户", "household_id": device_id}).json()
    updated = client.put(f"/admin/members/{elder['id']}", headers=admin,
                         json={"name": elder["name"], "household_id": device_id}).json()
    assert updated["household_id"] == second["household_id"] == device_id
    assert client.put(f"/admin/members/{elder['id']}", headers=admin,
                      json={"name": elder["name"], "version": updated["version"]}).json()["household_id"] == device_id
    for i in range(9):
        store.add_memory(f"记录 {i}", elder["id"], captured=100 + i)
    first = client.get("/admin/memory-graph", headers=admin, params={"member_id": elder["id"]}).json()
    last = client.get("/admin/memory-graph", headers=admin, params={"member_id": elder["id"], "offset": 8}).json()
    assert first["total"] == 9 and len(first["records"]) == 8 and last["records"][0]["text"] == "记录 0"
    key = first["records"][0]["id"]
    store.delete_memory(key)
    assert client.get("/admin/memory-graph", headers=admin, params={"member_id": elder["id"]}).json()["total"] == 8
    assert client.get("/admin/memory-graph", headers=home[1]).status_code == 401
    path = "/operations/data-model/default"
    assert client.get(path, headers=admin).status_code == 403
    ops = {"Authorization": "Bearer " + local_device_key("operations", store.path)}
    structure = client.get(path, headers=ops).json()["tables"]
    households = next(table for table in structure if table["table"] == "household_members")
    assert households["count"] == 2 and households["relations"]["member_id"] == "members.id"


def test_cross_terminal_memory_and_no_broadcast(system):
    store,speech,client,_,member,a,b=system
    result=turn(client,a).json()
    assert len(store.memories(member["id"]))==1
    ticket=result["response_id"]
    assert ticket
    assert client.post("/v1/playback",headers=b[1],json={"session_id":b[2],"response_id":ticket}).status_code==404
    own=client.post("/v1/playback",headers=a[1],json={"session_id":a[2],"response_id":ticket})
    assert own.status_code==200
    assert "text" not in own.json()
    assert client.post("/v1/playback",headers=a[1],json={"session_id":a[2],"response_id":ticket}).status_code==404
    speech.utterances=[Utterance("小刘，我今天去了哪里？",[1,0],0,4)]
    assert turn(client,b).status_code==200
    assert "市场" in speech.spoken[-1]
    assert len(store.memories(member["id"]))==1


def test_family_name_recall_correction_and_admin_delete_across_terminals(system):
    store, speech, client, admin, member, a, b = system

    def say(device, text):
        speech.utterances = [Utterance(text, [1, 0], 0, 4)]
        response = turn(client, device)
        assert response.status_code == 200
        return response.json()["response_id"]

    say(a, "我女儿叫小敏。")
    say(b, "我女儿叫小敏。")
    first, = store.memories(member["id"])
    assert first["source"] == "voice" and not first["confirmed"]
    ticket = say(b, "小刘我女儿叫啥")
    assert ticket and "小敏" in speech.spoken[-1]

    say(a, "我女儿不叫小敏，叫小兰。")
    corrected, = store.memories(member["id"])
    assert (corrected["id"], corrected["version"]) == (first["id"], first["version"] + 1)
    assert client.post("/v1/playback", headers=b[1], json={"session_id": b[2], "response_id": ticket}).status_code == 410
    assert say(b, "小刘，我女儿叫什么？") and "小兰" in speech.spoken[-1]

    updated = {"member_id": member["id"], "text": "我女儿叫小玲。", "confirmed": True, "version": corrected["version"]}
    url = f"/admin/memories/{corrected['id']}"
    assert client.put(url, headers=admin, json=updated).is_success
    assert say(b, "小刘，我女儿叫什么？") and "小玲" in speech.spoken[-1]
    assert client.delete(url, headers=admin).is_success
    assert say(b, "小刘，我女儿叫什么？") and "没有" in speech.spoken[-1]


def test_family_name_distinguishes_conflict_and_private_scope(system):
    store, speech, client, _, member, a, b = system
    other = store.create_member("小雨")
    store.add_voice(other["id"], [0, 1], VOICE_MODEL)
    store.add_memory("我女儿叫小兰。", member["id"], confirmed=True)

    for text, vector, multiple in (
        ("我女儿叫小敏。", [1, 0], True),
        ("我女儿叫小芳。", None, False),
        ("我女儿叫小花。", [0, 1], False),
    ):
        speech.utterances = [Utterance(text, vector, 0, 4, multiple_speakers=multiple)]
        assert turn(client, a).is_success

    for vector, multiple, wanted in (([1, 0], False, "小兰"), ([0, 1], False, "小花"), ([1, 0], True, "单独聊")):
        speech.utterances = [Utterance("小刘，我女儿叫什么？", vector, 0, 4, multiple_speakers=multiple)]
        assert turn(client, b).json()["response_id"]
        assert wanted in speech.spoken[-1]

    speech.utterances = [Utterance("我女儿叫小敏。", [1, 0], 0, 4)]
    assert turn(client, a).is_success
    speech.utterances = [Utterance("小刘，我女儿叫什么？", [1, 0], 0, 4)]
    assert turn(client, b).json()["response_id"]
    assert "哪一位" in speech.spoken[-1] and "小敏" not in speech.spoken[-1]


def test_idempotency_and_session_binding(system):
    store,_,client,_,member,a,b=system
    event=uid()
    assert turn(client,a,event).status_code==200
    assert turn(client,a,event).json()["status"]=="duplicate"
    assert len(store.memories(member["id"]))==1
    assert turn(client,b,event).status_code==409


def test_admin_deletion_cancels_pending_playback(system):
    store,_,client,admin,member,a,_=system
    ticket=turn(client,a).json()["response_id"]
    memory=store.memories(member["id"])[0]
    assert client.delete("/admin/memories/"+memory["id"],headers=admin).status_code==200
    assert client.post("/v1/playback",headers=a[1],json={"session_id":a[2],"response_id":ticket}).status_code==404
    assert not store.memories(member["id"])


def test_delete_during_inference_does_not_restore_member(system):
    store,speech,client,admin,member,a,_=system
    speech.hook=lambda:store.delete_member(member["id"])
    assert turn(client,a).json()["status"]=="cancelled"
    assert not store.members() and not store.voices() and not store.memories()


def test_unknown_and_overlapping_not_assigned(system):
    store,speech,client,_,member,a,_=system
    speech.utterances=[Utterance("我去了码头。",[0,1],0,4)]
    assert turn(client,a).json()["response_id"] is None
    assert store.memories()[0]["member_id"] is None
    speech.utterances=[Utterance("我们在聊天。",[1,0],0,4,True)]
    turn(client,a)
    assert not store.memories(member["id"])


def test_revoke_and_session_replacement(system):
    _,_,client,admin,_,a,_=system
    client.post("/v1/sessions",headers=a[1],json={})
    assert turn(client,a).status_code==409
    client.delete("/admin/devices/"+a[0]["device_id"],headers=admin)
    assert client.post("/v1/sessions",headers=a[1],json={}).status_code==401


def test_optimistic_member_revision(system):
    _,_,client,admin,member,_,_=system
    body={"name":"小林","profile":"喜欢散步","version":1}
    assert client.put("/admin/members/"+member["id"],headers=admin,json=body).status_code==200
    assert client.put("/admin/members/"+member["id"],headers=admin,json=body).status_code==409


def test_one_reminder_across_terminals(system):
    _,speech,client,_,_,a,b=system
    speech.utterances=[Utterance("我要出门了。",[1,0],0,4)]
    turn(client,a);turn(client,b)
    assert sum("关火" in text for text in speech.spoken)==1


def test_claim_is_atomic(system):
    store,_,_,_,member,_,_=system
    with ThreadPoolExecutor(max_workers=8) as pool:
        result=list(pool.map(lambda _:store.claim(member["id"],"test",60),range(12)))
    assert sum(result)==1


def test_short_answer_never_exceeds_contract():
    for text in ["长"*101,"第一句。第二句！第三句？第四句。","<think>私密推理</think>你好。","<think>unfinished","好的\n*你好*",""]:
        output=constrain(text)
        assert len(output)<=100
        assert sum(output.count(c) for c in "。！？!?")<=3
        assert "think" not in output


def test_speaker_ambiguity_and_weak_score():
    voices=[{"member_id":"a","model":VOICE_MODEL,"vector":json.dumps([1,0])},{"member_id":"b","model":VOICE_MODEL,"vector":json.dumps([.99,.01])}]
    assert match_voice([1,0],voices)[0] is None
    assert match_voice([0,1],voices)[0] is None
    assert match_voice([1,0],voices[:1])[0]=="a"


def test_no_response_to_member_question(system):
    store,speech,client,_,member,a,_=system
    store.claim(member["id"],"greeting",1800)
    speech.utterances=[Utterance("你今天去了哪里？",[1,0],0,4)]
    assert turn(client,a).json()["response_id"] is None


def test_future_plan_is_not_completed_history(system):
    store,_,_,_,member,_,_=system
    store.add_memory("我明天去市场",member["id"],kind="plan")
    answer=Dialogue(store,{"llm_url":""}).answer(member,"小刘，我今天去了哪里？",True)
    assert "还没有" in answer
    assert memory_kind("我明天去市场")=="plan"


def test_shanghai_transcripts_use_existing_identity_and_quiet_rules(system):
    store, speech, client, _, member, device, _ = system
    speech.utterances = [Utterance("小刘，侬晓得我叫啥名字伐", [1, 0], 0, 4)]
    assert turn(client, device).json()["response_id"]
    assert member["name"] in speech.spoken[-1]
    speech.utterances = [Utterance("小刘，勿要讲了", [1, 0], 0, 4)]
    assert turn(client, device).json()["response_id"]
    assert "安静" in speech.spoken[-1]
    assert not store.memories(member["id"])


def test_shanghai_asr_profile_requires_complete_assets(tmp_path):
    from community_butler.speech import SHANGHAI_ASR_DIR, SHANGHAI_ASR_FILES, SpeechEngine

    engine = SpeechEngine({"models_dir": tmp_path})
    assert engine.asr_profile() == "mandarin" and not engine.readiness()["asr"]
    for relative_file in SHANGHAI_ASR_FILES:
        path = tmp_path / SHANGHAI_ASR_DIR / relative_file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    assert engine.asr_profile() == "wu" and engine.readiness()["asr"]


def test_four_roles_scope_calls_chat_and_targeted_playback(system):
    import time

    store, speech, client, community, _, a, b = system

    def headers(token, role):
        auth = {"Authorization": "Bearer " + token}
        assert client.get("/auth/session", headers=auth).json()["role"] == role
        return auth

    ops = headers(local_device_key("operations", store.path), "operations")
    assert client.get("/auth/session").status_code == 401
    assert client.post("/admin/login", json={"password": "test-password-123"}).status_code == 404
    community_id = client.post("/operations/communities", headers=ops, json={"name": "第二社区"}).json()["id"]
    issued = client.post("/operations/community-access", headers=ops, json={"name": "另一社区", "community": community_id})
    other_community = headers(issued.json()["token"], "community")
    other_device = issued.json()["id"]
    issued = client.post("/coordination/carers", headers=community, json={"name": "周护理"})
    first_carer = issued.json()["id"]
    nursing = headers(issued.json()["token"], "care")
    second = headers(client.post("/coordination/carers", headers=community,
                                 json={"name": "李护理"}).json()["token"], "care")
    assert client.get("/admin/members", headers=nursing).status_code == 403
    assert client.get("/admin/members", headers=ops).status_code == 403
    assert client.get("/operations/communities", headers=community).status_code == 403
    assert client.get("/admin/devices", headers=other_community).json() == []
    assert client.get("/admin/members", headers=other_community).json() == []

    def family_utterance(terminal, text):
        record, headers, sid = terminal
        speech.utterances = [Utterance(text, None, 0, 4)]
        body = {"session_id": sid, "event_id": uid(), "captured_at": time.time(),
                "audio_b64": base64.b64encode(wav_bytes(np.zeros(64000, dtype=np.float32))).decode(),
                "conversation": True}
        result = client.post("/v1/turn", headers=headers, json=body)
        assert result.is_success, result.text
        return result.json()

    assert "我在听" in family_utterance(a, "你好，你在吗？")["reply"]
    assert "我在听" in family_utterance(a, "老刘，你在吗？")["reply"]
    assert "我在听" in family_utterance(a, "阿牛，你在吗？")["reply"]
    assert "没认出" in family_utterance(a, "我叫什么名字？")["reply"]
    family_utterance(a, "小刘，不用叫社区护理人员。")
    assert client.get("/coordination/overview", headers=community).json()["cases"] == []
    assert "已发送呼叫" in family_utterance(a, "老刘帮我叫一下社区护理人员。")["reply"]
    assert "已发送呼叫" in family_utterance(b, "帮我联系社区护理人员。")["reply"]
    family_utterance(a, "帮我叫护理员。")
    overview = client.get("/coordination/overview", headers=community).json()
    assert overview["summary"]["waiting"] == 2
    assert overview["summary"]["families_online"] == 2
    rows = client.get("/operations/communities", headers=ops).json()
    assert {row["id"]: row["waiting"] for row in rows} == {DEFAULT_COMMUNITY: 2, community_id: 0}
    cases = overview["cases"]
    assert [case["device_id"] for case in cases] == [a[0]["device_id"], b[0]["device_id"]]
    assert len(cases[0]["messages"]) == 2
    assert client.get("/coordination/overview", headers=other_community).json()["cases"] == []
    path = f"/coordination/cases/{cases[0]['id']}/action"
    assert client.post(path, headers=other_community, json={"action": "message", "text": "跨社区"}).status_code == 404
    assert client.post(path, headers=nursing, json={"action": "claim"}).is_success
    assert client.get("/coordination/overview", headers=community).json()["summary"]["active"] == 1
    assert client.post(path, headers=second, json={"action": "claim"}).status_code in (404, 409)
    assert client.post(path, headers=nursing, json={"action": "message", "text": "我已收到。"}).is_success
    assert client.post(path, headers=community, json={"action": "message", "text": "社区已跟进。"}).is_success
    response = client.get(f"/v1/care?session_id={a[2]}", headers=a[1]).json()
    assert [message["text"] for message in response["messages"]][-2:] == ["我已收到。", "社区已跟进。"]
    message_id = response["messages"][-1]["id"]
    assert client.post("/v1/care/playback", headers=b[1], json={"session_id": b[2], "message_id": message_id}).status_code == 404
    assert client.post("/v1/care/playback", headers=a[1], json={"session_id": a[2], "message_id": message_id}).json()["audio_b64"]
    assert "已将你的话" in family_utterance(a, "告诉社区，我在家等。")["reply"]
    assert client.get("/coordination/overview", headers=nursing).json()["cases"][1]["messages"][-1]["text"] == "我在家等。"
    assert client.post(path, headers=nursing, json={"action": "close"}).is_success
    assert not client.get(f"/v1/care?session_id={a[2]}", headers=a[1]).json()["active"]
    updated = client.post(f"/coordination/carers/{first_carer}/device", headers=community).json()
    assert client.get("/auth/session", headers=nursing).status_code == 401
    headers(updated["token"], "care")
    assert client.delete(f"/operations/communities/{community_id}/devices/{other_device}", headers=ops).is_success
    assert client.get("/auth/session", headers=other_community).status_code == 401


def test_backup_restart_and_cascade(system,tmp_path):
    store,_,_,_,member,_,_=system
    store.add_memory("喜欢散步",member["id"])
    backup=tmp_path/"backup.sqlite3"
    store.backup(backup)
    copy=Store(backup)
    assert Coordination(copy).session(local_device_key("community", store.path))["role"] == "community"
    assert copy.memories(member["id"])[0]["text"]=="喜欢散步"
    copy.delete_member(member["id"])
    assert not copy.voices() and not copy.memories()


def test_family_menu_creates_scoped_contact_and_preserves_history(system):
    _, _, client, staff, _, a, b = system
    session = client.post("/v1/care/session", headers=a[1]).json()
    assert session == {"session_id": a[2], "device_id": a[0]["device_id"]}
    event = {"session_id": a[2], "event_id": uid(), "priority": "normal"}
    assert client.post("/v1/care/request", headers=b[1], json=event).status_code == 409
    for _ in range(2):
        assert client.post("/v1/care/request", headers=a[1], json=event).is_success
    cases = client.get("/coordination/overview", headers=staff).json()["cases"]
    assert len(cases) == 1 and len(cases[0]["messages"]) == 1
    raise_priority = {**event, "priority": "urgent", "event_id": uid()}
    assert client.post("/v1/care/request", headers=a[1], json=raise_priority).is_success
    message = {"session_id": a[2], "event_id": uid(), "text": "下午请回电话。"}
    assert client.post("/v1/care/message", headers=a[1], json=message).is_success
    cases = client.get("/coordination/overview", headers=staff).json()["cases"]
    assert len(cases) == 1 and cases[0]["priority"] == "urgent"
    path = f"/coordination/cases/{cases[0]['id']}/action"
    assert client.post(path, headers=staff, json={"action": "close"}).is_success
    own = client.get("/v1/care/history", headers=a[1], params={"session_id": a[2]}).json()
    other = client.get("/v1/care/history", headers=b[1], params={"session_id": b[2]}).json()
    assert not own["active"] and any(row["text"] == message["text"] for row in own["messages"])
    assert other["messages"] == []


def test_legacy_care_registration_keeps_record_but_disables_code(tmp_path):
    store = Store(tmp_path / "legacy.sqlite3")
    with store.db() as db:
        db.execute("CREATE TABLE role_access(id TEXT PRIMARY KEY, community TEXT NOT NULL, role TEXT NOT NULL, "
                   "name TEXT NOT NULL, digest TEXT NOT NULL UNIQUE, last_seen REAL, revoked INTEGER NOT NULL DEFAULT 0)")
        db.execute("INSERT INTO role_access VALUES(?,?,?,?,?,?,?)",
                   ("carer", DEFAULT_COMMUNITY, "care", "周护理", token_hash("old-code"), time.time(), 0))
    coordination = Coordination(store)
    assert coordination.session("old-code") is None
    assert not next(row for row in coordination.carers(DEFAULT_COMMUNITY) if row["id"] == "carer")["online"]
    registration = coordination.reissue_carer(DEFAULT_COMMUNITY, "carer")
    assert coordination.session(registration["token"])["actor"] == "carer"
    assert Coordination(store).session(registration["token"])["name"] == "周护理"


def test_remote_requires_tls():
    assert validate_server_url("http://127.0.0.1:8765")=="http://127.0.0.1:8765"
    assert validate_server_url("https://example.test/")=="https://example.test"
    with pytest.raises(ValueError):validate_server_url("http://192.168.1.2:8765")
    with pytest.raises(ValueError):validate_server_url("https://user:pass@example.test")


@pytest.mark.parametrize("remote", [True, False])
def test_chat_api_request_uses_model_auth_and_limits_remote_context(monkeypatch, remote):
    url = "https://provider.example/v1/chat/completions" if remote else "http://localhost:8766/v1/"

    def handle(request):
        assert str(request.url) == url.rstrip("/") + ("" if remote else "/chat/completions")
        assert request.headers.get("Authorization") == ("Bearer test-only-key" if remote else None)
        body = json.loads(request.content)
        assert body["model"] == "selected-model"
        assert body["messages"][-1]["content"] == "小刘，怎么给绿萝浇水？"
        assert ("私人档案样例" in body["messages"][0]["content"]) is not remote
        return httpx.Response(200, json={"choices": [{"message": {"content": "土干了再浇水。"}}]})

    client_class = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client_class(transport=httpx.MockTransport(handle), **kwargs))
    config = {"llm_url": url, "llm_model": "selected-model", "llm_api_key": "test-only-key" if remote else ""}
    answer = Dialogue(None, config).answer({"name": "小林", "profile": "私人档案样例"}, "小刘，怎么给绿萝浇水？", True)
    assert answer == "土干了再浇水。"


def test_remote_chat_api_rejects_plain_http_with_key():
    with pytest.raises(ValueError, match="HTTPS"):
        chat_endpoint("http://provider.example/v1", "test-only-key")


def test_audio_validation():
    raw=wav_bytes(np.zeros(16000,dtype=np.float32))
    assert len(read_wav(raw))==16000
    with pytest.raises(ValueError):read_wav(b"invalid")
    with pytest.raises(ValueError):read_wav(wav_bytes(np.zeros(16000,dtype=np.float32),22050))


def test_oversize_and_stale_audio_rejected(system):
    _,_,client,_,_,a,_=system
    assert client.post("/v1/turn",headers=a[1],content=b"x"*1000001).status_code==413
    payload={"session_id":a[2],"event_id":uid(),"captured_at":time.time()-1000,"audio_b64":"AAAA"}
    assert client.post("/v1/turn",headers=a[1],json=payload).status_code==422


def test_member_context_isolated(system):
    store,speech,client,_,member,a,b=system
    other=store.create_member("小雨")
    store.add_voice(other["id"],[0,1],VOICE_MODEL)
    store.add_memory("我去了秘密花园",member["id"],kind="self_report")
    speech.utterances=[Utterance("小刘，我今天去了哪里？",[0,1],0,4)]
    turn(client,b)
    assert "秘密花园" not in speech.spoken[-1]


def test_spoken_profile_follows_admin_edits_and_identity(system):
    store, speech, client, admin, member, device, _ = system
    for version, hobby in enumerate(("游泳", "绘画"), 1):
        update = {"name": "小林", "profile": f"喜欢{hobby}。", "version": version}
        assert client.put(f"/admin/members/{member['id']}", headers=admin, json=update).is_success
        store.add_memory("我去过公园。", member["id"])
        speech.utterances = [Utterance("小刘，我的爱好是什么？", [1, 0], 0, 3)]
        assert turn(client, device).json()["response_id"]
        assert hobby in speech.spoken[-1] and "公园" not in speech.spoken[-1]
    for vector, multiple in ((None, False), ([1, 0], True)):
        speech.utterances = [Utterance("小刘，我的爱好是什么？", vector, 0, 3, multiple_speakers=multiple)]
        assert turn(client, device).json()["response_id"]
        assert "绘画" not in speech.spoken[-1]


def test_single_speaker_pause_uses_combined_voiced_audio(monkeypatch):
    from types import SimpleNamespace
    from community_butler.speech import SpeechEngine
    engine = SpeechEngine({"models_dir": "."})
    segments = [SimpleNamespace(start=0, end=.6, speaker=0), SimpleNamespace(start=.9, end=1.8, speaker=0)]
    engine.diarizer = SimpleNamespace(process=lambda _: SimpleNamespace(sort_by_start_time=lambda: segments))
    monkeypatch.setattr(engine, "load", lambda: None)
    monkeypatch.setattr(engine, "transcribe", lambda clip: "小刘，我是谁？" if len(clip) == 28800 else "")
    monkeypatch.setattr(engine, "embedding", lambda clip: [1, 0] if len(clip) == 24000 else None)
    result, = engine.analyze(np.zeros(32000, dtype=np.float32))
    assert result.text == "小刘，我是谁？" and result.vector == [1, 0]


def test_paused_session_rejects_inflight(system):
    store,speech,client,_,_,a,_=system
    speech.hook=lambda:store.close_session(a[2],a[0]["device_id"])
    assert turn(client,a).json()["status"]=="cancelled"
    assert not store.memories()
