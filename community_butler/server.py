from __future__ import annotations

import base64
import binascii
import logging
import re
import threading
import time
from collections import deque

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

from . import COMMUNITY, PROTOCOL, __version__
from .care import Care, Priority, install_care_routes
from .chat_log import ConversationLogger
from .coordination import Coordination
from .config import settings
from .dialogue import Dialogue, addressed, constrain, intent_text, memory_kind, question, quiet_requested, social_reply, strip_address
from .intents import classify_intent, classify_intent_with_llm, needs_llm_vigilance
from .memory import family_name_statement
from .life import install_routes as install_life_routes, private_question
from .rag import CommunityRAG
from .speech import SessionSpeakerClusterer, SpeechEngine, VOICE_MODEL, match_voice, read_wav
from .store import Store, uid
from .v2_routes import install_v2_routes
from .v2_seed import ensure_v2_seed
from .voice_cloning import synthesize_with_profile

log = logging.getLogger("butler")


class MemberInput(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    profile: str = Field(default="", max_length=3000)
    version: int = Field(default=1, ge=1)
    household_id: str | None = Field(default=None, max_length=40)


class MemoryInput(BaseModel):
    text: str = Field(min_length=1, max_length=3000)
    member_id: str | None = Field(default=None, max_length=40)
    version: int = Field(default=1, ge=1)
    confirmed: bool = True


class DeviceInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    location: str = Field(min_length=1, max_length=80)


class AudioInput(BaseModel):
    audio_b64: str = Field(min_length=1, max_length=900000)


class TurnInput(AudioInput):
    event_id: str = Field(min_length=16, max_length=64)
    session_id: str = Field(min_length=16, max_length=64)
    captured_at: float = Field(allow_inf_nan=False)
    conversation: bool = False
    care_message: bool = False
    daily_chat: bool = False
    inline_audio: bool = False
    denoised: bool = False
    tts_speed: float | None = Field(default=None, ge=0.72, le=1.25)


class SessionInput(BaseModel):
    session_id: str = Field(min_length=16, max_length=64)


class CarePlayback(SessionInput):
    message_id: int = Field(ge=1)


class CareRequest(SessionInput):
    event_id: str = Field(min_length=16, max_length=64)
    priority: Priority = "normal"


class CareCancel(SessionInput):
    event_id: str = Field(min_length=16, max_length=64)


class CareMessage(SessionInput):
    event_id: str = Field(min_length=16, max_length=64)
    text: str = Field(min_length=1, max_length=160)


class PlaybackInput(SessionInput):
    response_id: str = Field(min_length=16, max_length=64)


def decode_audio(value):
    try:
        return read_wav(base64.b64decode(value, validate=True))
    except (binascii.Error, ValueError) as error:
        raise HTTPException(422, str(error)) from error


def _synthesize(engine, text, speed=None):
    if speed is not None:
        try:
            return engine.synthesize(text, speed=speed)
        except TypeError:
            pass
    return engine.synthesize(text)


def _analyze(engine, samples, denoised=False):
    if denoised:
        try:
            return engine.analyze(samples, already_denoised=True)
        except TypeError:
            pass
    return engine.analyze(samples)


def create_app(store=None, engine=None, config=None):
    store = store or Store()
    config = config or settings()
    custom_engine = engine is not None
    engine = engine or SpeechEngine(config)
    coordination = Coordination(store)
    app = FastAPI(title="Community Butler", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store, app.state.engine = store, engine
    playback, conversations = {}, {}
    session_speakers, last_replies, session_clusters = {}, {}, {}
    metrics_history = deque(maxlen=40)
    chat_logger = ConversationLogger(store.path.parent / "conversation_logs")
    state_lock = threading.RLock()
    inference_lock = threading.Lock()
    slots = threading.BoundedSemaphore(4)

    if not custom_engine and hasattr(engine, "warmup"):
        engine.warmup()
        for scoped_store in coordination.stores.values():
            ensure_v2_seed(scoped_store)

    @app.middleware("http")
    async def body_limit(request: Request, call_next):
        # Reject the actual body length, including chunked requests, before JSON parsing.
        if request.method in ("POST", "PUT", "PATCH"):
            from starlette.responses import JSONResponse
            parts, total = [], 0
            async for chunk in request.stream():
                total += len(chunk)
                if total > 1000000:
                    return JSONResponse({"detail": "请求体过大"}, status_code=413)
                parts.append(chunk)
            request._body = b"".join(parts)
        return await call_next(request)

    def bearer(authorization):
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "请先登记设备")
        return authorization[7:]

    def identity(authorization: str | None = Header(default=None)):
        actor = coordination.session(bearer(authorization))
        if not actor:
            raise HTTPException(401, "设备未授权或已撤销")
        return actor

    def staff_or_care(actor=Depends(identity)):
        if actor["role"] not in ("community", "care"):
            raise HTTPException(403, "此账号不能访问社区通信")
        return actor

    def operator(actor=Depends(identity)):
        if actor["role"] != "operations":
            raise HTTPException(403, "需要后端账号")
        return actor

    def admin(actor=Depends(identity)):
        if actor["role"] != "community":
            raise HTTPException(403, "需要社区端账号")
        return coordination.stores[actor["community"]]

    def device(authorization: str | None = Header(default=None)):
        result = coordination.device(bearer(authorization))
        if not result:
            raise HTTPException(401, "设备未注册或已撤销")
        return result

    def mutation(fn, *args, **kwargs):
        try:
            result = fn(*args, **kwargs)
            owner = getattr(fn, "__self__", None)
            with state_lock:
                for key in [key for key, value in playback.items() if value["store"] is owner]:
                    playback.pop(key, None)
                for key in [key for key, value in conversations.items() if value[4] is owner]:
                    conversations.pop(key, None)
                for key in [key for key, value in session_speakers.items() if value[5] is owner]:
                    session_speakers.pop(key, None)
            return result
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @app.get("/health")
    def health():
        return {
            "version": __version__, "protocol": PROTOCOL, "community": COMMUNITY,
            "models": engine.readiness(),
            "frontend_models": getattr(engine, "frontend_readiness", lambda: {})(),
            "asr_profile": getattr(engine, "asr_profile", lambda: None)(),
        }

    @app.get("/auth/session")
    def session_info(actor=Depends(identity)):
        return {key: actor[key] for key in ("role", "community", "name")}

    @app.get("/operations/metrics")
    def operations_metrics(_=Depends(operator)):
        with state_lock:
            recent = list(metrics_history)
        return {
            "models": engine.readiness(),
            "frontend_models": getattr(engine, "frontend_readiness", lambda: {})(),
            "asr_profile": getattr(engine, "asr_profile", lambda: None)(),
            "llm_configured": bool(config.get("llm_url")),
            "turns": recent,
        }

    install_care_routes(app, coordination, staff_or_care, operator)
    install_life_routes(app, admin, identity, mutation, config)
    install_v2_routes(app, coordination, engine, config, admin, staff_or_care, device)

    @app.get("/admin/status")
    def status(store=Depends(admin)):
        return {
            **health(), "members": len(store.members()), "devices": store.devices(),
            "llm_configured": bool(config.get("llm_url")), "data_epoch": store.epoch(),
            "mode": "实时降噪与神经人声检测；支持打断播报；声纹优先匹配本户成员；紧急求助优先直通",
        }

    @app.get("/admin/members")
    def members(store=Depends(admin)):
        return store.members()

    @app.post("/admin/members")
    def create_member(body: MemberInput, store=Depends(admin)):
        if not body.name.strip():
            raise HTTPException(422, "称呼不能为空")
        return mutation(store.create_member, body.name.strip(), body.profile, household_id=body.household_id)

    @app.put("/admin/members/{member_id}")
    def update_member(member_id: str, body: MemberInput, store=Depends(admin)):
        if not body.name.strip():
            raise HTTPException(422, "称呼不能为空")
        return mutation(store.update_member, member_id, body.name.strip(), body.profile, body.version,
                        household_id=body.household_id if "household_id" in body.model_fields_set else ...)

    @app.delete("/admin/members/{member_id}")
    def delete_member(member_id: str, store=Depends(admin)):
        mutation(store.delete_member, member_id)
        return {"ok": True}

    @app.post("/admin/members/{member_id}/voice")
    def enroll(member_id: str, body: AudioInput, store=Depends(admin)):
        if not store.member(member_id):
            raise HTTPException(404, "成员不存在")
        samples = decode_audio(body.audio_b64)
        try:
            with inference_lock:
                vector = engine.enroll(samples)
            if vector is None:
                raise ValueError("声音不够清晰，请重新录制")
            mutation(store.add_voice, member_id, vector, VOICE_MODEL)
            return {"ok": True}
        except (RuntimeError, ValueError) as error:
            raise HTTPException(422, str(error)) from error

    @app.delete("/admin/members/{member_id}/voice")
    def clear_voice(member_id: str, store=Depends(admin)):
        mutation(store.clear_voices, member_id)
        return {"ok": True}

    @app.get("/admin/memories")
    def memories(member_id: str | None = None, store=Depends(admin)):
        return store.memories(member_id)

    @app.get("/admin/memory-graph")
    def memory_graph(member_id: str | None = None, offset: int = 0, store=Depends(admin)):
        if offset < 0 or (member_id and not store.member(member_id)):
            raise HTTPException(422, "居民或页码无效")
        return store.memory_graph(member_id, unassigned=member_id is None, offset=offset)

    @app.post("/admin/memories")
    def add_memory(body: MemoryInput, store=Depends(admin)):
        if body.member_id and not store.member(body.member_id):
            raise HTTPException(404, "成员不存在")
        result = mutation(store.add_memory, body.text, body.member_id, "admin", None, None, None, 1.0, body.confirmed)
        return {"id": result}

    @app.put("/admin/memories/{memory_id}")
    def edit_memory(memory_id: str, body: MemoryInput, store=Depends(admin)):
        mutation(store.update_memory, memory_id, body.text, body.member_id, body.version, body.confirmed)
        return {"ok": True}

    @app.delete("/admin/memories/{memory_id}")
    def delete_memory(memory_id: str, version: int | None = None, store=Depends(admin)):
        mutation(store.delete_memory, memory_id, version)
        return {"ok": True}

    @app.get("/admin/devices")
    def devices(store=Depends(admin)):
        return store.devices()

    @app.post("/admin/devices")
    def add_device(body: DeviceInput, store=Depends(admin)):
        if not body.name.strip() or not body.location.strip():
            raise HTTPException(422, "终端名称与地点不能为空")
        return store.create_device(body.name.strip(), body.location.strip())

    @app.delete("/admin/devices/{device_id}")
    def revoke_device(device_id: str, store=Depends(admin)):
        mutation(store.revoke_device, device_id)
        return {"ok": True}

    @app.post("/v1/sessions")
    def session(current=Depends(device)):
        store = coordination.stores[current["community_id"]]
        return {"session_id": store.create_session(current["id"]), "device_id": current["id"],
                "community": current["community_id"], "protocol": PROTOCOL, "server_time": time.time()}

    @app.post("/v1/sessions/close")
    def close_session(body: SessionInput, current=Depends(device)):
        store = coordination.stores[current["community_id"]]
        store.close_session(body.session_id, current["id"])
        with state_lock:
            conversations.pop(body.session_id, None)
            session_speakers.pop(body.session_id, None)
            session_clusters.pop(body.session_id, None)
            last_replies.pop(body.session_id, None)
            for key in [key for key, value in playback.items() if value["session_id"] == body.session_id and value["device_id"] == current["id"]]:
                playback.pop(key, None)
        return {"ok": True}

    @app.post("/v1/ping")
    def ping(body: SessionInput, current=Depends(device)):
        store = coordination.stores[current["community_id"]]
        if not store.session_valid(body.session_id, current["id"]):
            raise HTTPException(409, "会话已结束")
        return {"ok": True, "server_time": time.time()}

    @app.get("/v1/care")
    def family_care(session_id: str, since: int = 0, current=Depends(device)):
        scoped = coordination.stores[current["community_id"]]
        if not scoped.session_valid(session_id, current["id"]):
            raise HTTPException(409, "会话已结束")
        return Care(scoped).family_updates(current["id"], max(0, since))

    @app.post("/v1/care/session")
    def care_session(current=Depends(device)):
        scoped = coordination.stores[current["community_id"]]
        return {"session_id": scoped.contact_session(current["id"]), "device_id": current["id"]}

    @app.post("/v1/care/request")
    def request_care(body: CareRequest, current=Depends(device)):
        scoped = coordination.stores[current["community_id"]]
        if not Care(scoped).open(current["id"], body.session_id, "家庭端请求联系社区。", body.event_id, body.priority):
            raise HTTPException(409, "家庭端会话已结束")
        return {"ok": True}

    @app.post("/v1/care/cancel")
    def cancel_care(body: CareCancel, current=Depends(device)):
        scoped = coordination.stores[current["community_id"]]
        outcome = Care(scoped).cancel_by_family(current["id"], body.session_id, body.event_id)
        if outcome is None:
            raise HTTPException(409, "家庭端会话已结束")
        return {"ok": True, "outcome": outcome}

    @app.post("/v1/care/message")
    def send_care_message(body: CareMessage, current=Depends(device)):
        scoped = coordination.stores[current["community_id"]]
        text = body.text.strip()
        if not text:
            raise HTTPException(422, "请输入要发送的内容")
        if not Care(scoped).say_as_family(current["id"], body.session_id, text, body.event_id):
            raise HTTPException(409, "请先呼叫社区，再发送消息")
        return {"ok": True}

    @app.get("/v1/care/history")
    def care_history(session_id: str, active_only: bool = False, current=Depends(device)):
        scoped = coordination.stores[current["community_id"]]
        if not scoped.session_valid(session_id, current["id"]):
            raise HTTPException(409, "家庭端会话已结束")
        return Care(scoped).family_history(current["id"], active_only=active_only)

    @app.post("/v1/care/playback")
    def family_care_audio(body: CarePlayback, current=Depends(device)):
        scoped = coordination.stores[current["community_id"]]
        if not scoped.session_valid(body.session_id, current["id"]):
            raise HTTPException(409, "会话已结束")
        row = Care(scoped).outgoing_message(current["id"], body.message_id)
        if not row:
            raise HTTPException(404, "这条消息已过期或不属于当前家庭")
        audio = _synthesize(engine, constrain(row["text"]))
        if not scoped.session_valid(body.session_id, current["id"]):
            raise HTTPException(409, "会话已结束")
        return {"audio_b64": base64.b64encode(audio).decode()}

    @app.post("/v1/turn")
    def turn(body: TurnInput, current=Depends(device)):
        t_start = time.perf_counter()
        store = coordination.stores[current["community_id"]]
        dialogue = Dialogue(store, config)
        if not store.session_valid(body.session_id, current["id"]):
            raise HTTPException(409, "会话已结束，请重新连接")
        if abs(time.time() - body.captured_at) > 90:
            raise HTTPException(422, "音频已过期或设备时间不正确")
        if body.captured_at < store.not_before():
            return {"status": "cancelled", "response_id": None}
        samples = decode_audio(body.audio_b64)
        if not slots.acquire(blocking=False):
            raise HTTPException(429, "服务器正在处理其他会话，请稍后再说")
        began = False
        try:
            if time.time() - body.captured_at > 90:
                raise HTTPException(408, "音频排队超时，请再说一次")
            try:
                began = store.begin_turn(body.event_id, body.session_id, current["id"])
            except ValueError as error:
                raise HTTPException(409, str(error)) from error
            if not began:
                return {"status": "duplicate", "response_id": None}
            epoch = store.epoch()
            if body.captured_at < store.not_before():
                store.finish_turn(body.event_id, "cancelled")
                return {"status": "cancelled", "response_id": None}

            t_analyze_0 = time.perf_counter()
            utterances = _analyze(engine, samples, denoised=body.denoised)
            t_analyze_ms = round((time.perf_counter() - t_analyze_0) * 1000, 1)

            voices = store.voices()
            household_ids = store.household_member_ids(current["id"])
            recognized = []
            for utterance in utterances:
                member, score = match_voice(
                    utterance.vector, voices,
                    config["speaker_threshold"], config["speaker_margin"],
                    preferred_members=household_ids or None,
                )
                if utterance.overlap:
                    member = None
                recognized.append((utterance, member, score))
            alone = len({m or "unknown" for _, m, _ in recognized}) == 1 and not any(
                u.overlap or u.multiple_speakers for u, _, _ in recognized
            )

            # Build transparent speaker metadata (enrolled real-name OR automatic anonymous clustering).
            speaker_info = {"id": None, "guest_id": None, "name": "", "confidence": 0.0, "status": "unknown", "household_match": False}
            sticky_member = None
            speaker_context_key = None
            if not alone and recognized:
                speaker_info["status"] = "multiple"
            elif recognized:
                first_u, first_m, first_score = recognized[0]
                if first_m:
                    row = store.member(first_m)
                    name = row["name"] if row else ""
                    speaker_context_key = first_m
                    speaker_info = {
                        "id": first_m, "guest_id": None, "name": name, "confidence": round(float(first_score), 3),
                        "status": "matched", "household_match": first_m in household_ids,
                    }
                    if first_score >= 0.72 and name:
                        with state_lock:
                            session_speakers[body.session_id] = (time.time() + 25, first_m, name, first_score, epoch, store)
                elif first_u.vector is not None:
                    # Automatic anonymous speaker clustering even without pre-enrolled voiceprints.
                    with state_lock:
                        clusterer = session_clusters.setdefault(body.session_id, SessionSpeakerClusterer())
                        assigned = clusterer.assign(first_u.vector)
                    if assigned:
                        guest_id, guest_name, guest_sim = assigned
                        speaker_context_key = guest_id
                        speaker_info = {
                            "id": None, "guest_id": guest_id, "name": guest_name,
                            "confidence": round(float(guest_sim), 3),
                            "status": "guest", "household_match": False,
                        }
                        with state_lock:
                            session_speakers[body.session_id] = (time.time() + 25, guest_id, guest_name, guest_sim, epoch, store)
                else:
                    # Short utterances (<0.6s) may inherit high-confidence session speaker for UI continuity only.
                    with state_lock:
                        cached = session_speakers.get(body.session_id)
                    if (cached and cached[0] > time.time() and cached[4] == epoch and cached[5] is store
                            and (first_u.end - first_u.start) <= 1.6):
                        cached_key = cached[1]
                        is_guest = isinstance(cached_key, str) and cached_key.startswith("guest-")
                        sticky_member = None if is_guest else cached_key
                        speaker_context_key = cached_key
                        speaker_info = {
                            "id": None if is_guest else cached_key,
                            "guest_id": cached_key if is_guest else None,
                            "name": cached[2], "confidence": round(float(cached[3]), 3),
                            "status": "guest" if is_guest else "sticky",
                            "household_match": (not is_guest) and (cached_key in household_ids),
                        }
                    else:
                        speaker_info["confidence"] = round(float(first_score), 3)

            t_dialogue_0 = time.perf_counter()
            reply = ""
            action_info = None
            transcript = "。".join(u.text.rstrip("。") for u, _, _ in recognized)[:500]
            care = Care(store)

            def _execute_intent(intent, plain_text):
                nonlocal reply, action_info
                if intent.kind == "protected_refusal":
                    # Elder safety guardrail: refuse voice deletion/modification of medication/health plans
                    # and leave an unconfirmed review note for caregivers.
                    reply = constrain(intent.reply)
                    action_info = {"kind": "protected_refusal", "source": "guardrail"}
                    store.add_memory(
                        f"【安全护栏拦截】老人尝试语音修改或删除健康提醒：{plain_text[:120]}",
                        member_id=None, source="voice", device_id=current["id"],
                        location=current["location"], captured=time.time(),
                        score=1.0, confirmed=False, kind="reported", expected_epoch=epoch,
                    )
                    return True
                if intent.kind in ("schedule_ack", "schedule_snooze"):
                    pending = store.latest_delivered_reminder(current["id"])
                    if not pending:
                        return False
                    act = "ack" if intent.kind == "schedule_ack" else "snooze"
                    store.respond_reminder(pending["id"], act, note=f"语音回应：{plain_text[:80]}")
                    reply = constrain(intent.reply)
                    action_info = {"kind": intent.kind, "log_id": pending["id"], "title": pending["title"]}
                    return True
                if intent.kind in ("care_urgent", "care_call"):
                    if care.open(current["id"], body.session_id, intent.care_text or plain_text[:160], body.event_id, intent.priority):
                        reply = constrain(intent.reply)
                        action_info = {"kind": intent.kind, "priority": intent.priority, "source": intent.source}
                        return True
                elif intent.kind == "care_cancel":
                    outcome = care.cancel_by_family(current["id"], body.session_id, body.event_id)
                    if outcome == "closed":
                        reply = constrain(intent.reply)
                        action_info = {"kind": "care_cancel", "outcome": "closed", "source": intent.source}
                        return True
                    if outcome == "notified":
                        reply = "护工已经接单，我已转告对方你目前没事了。"
                        action_info = {"kind": "care_cancel", "outcome": "notified", "source": intent.source}
                        return True
                elif intent.kind == "care_message":
                    message = intent.care_text or plain_text
                    if care.say_as_family(current["id"], body.session_id, message[:160], body.event_id, auto_open=body.conversation):
                        reply = constrain(intent.reply or "已将你的话发给社区。")
                        action_info = {"kind": "care_message", "source": intent.source}
                        return True
                    reply = "这次没有发出。可以等环境安静一些再试，或重新呼叫社区护理人员。"
                    return True
                elif intent.kind == "local_control":
                    action_info = {"kind": "local_control", "local_action": intent.local_action, "source": intent.source}
                    if intent.local_action == "repeat":
                        with state_lock:
                            previous_reply = last_replies.get(body.session_id, "")
                        reply = constrain(previous_reply or "刚才还没有播报过内容，你可以直接和我说话。")
                    else:
                        reply = constrain(intent.reply)
                    return True
                return False

            # High-priority safety & caregiver intents: L1/L1.5 deterministic rules (<1 ms),
            # followed by L2 LLM structured JSON classification when vigilance cues appear.
            for utterance, member, score in recognized:
                if store.epoch() != epoch or not store.session_valid(body.session_id, current["id"]):
                    break
                plain = utterance.text
                if body.care_message:
                    if alone and care.say_as_family(current["id"], body.session_id, plain[:160], body.event_id, auto_open=body.conversation):
                        reply = "已将你的话发给社区。"
                        action_info = {"kind": "care_message", "source": "button"}
                    else:
                        reply = "这次没有发出。可以等环境安静一些再试，或重新呼叫社区护理人员。"
                    break
                intent = classify_intent(plain, conversation=body.conversation)
                if intent.kind != "none" and _execute_intent(intent, plain):
                    break
                if private_question(plain):
                    continue
                # V2 Community Info & Public Safety RAG (authoritative, non-expired entries with source citation).
                if body.conversation and CommunityRAG.is_knowledge_query(plain):
                    rag_answer, rag_meta = CommunityRAG(store).answer(plain)
                    if rag_answer:
                        reply = rag_answer
                        action_info = {"kind": "community_rag", "source": "rag", "citation": rag_meta}
                        break
                # L2: Structured JSON LLM vigilance & daily-chat check.
                if config.get("llm_url") and (
                    needs_llm_vigilance(plain)
                    or (body.conversation and (addressed(plain) or body.daily_chat))
                ):
                    with state_lock:
                        prev = conversations.get(body.session_id)
                    llm_hist = prev[3] if (prev and prev[0] > time.time() and prev[2] == epoch) else ()
                    llm_intent = classify_intent_with_llm(
                        plain, config,
                        member=store.member(member) if member else None,
                        alone=alone, history=llm_hist,
                    )
                    if llm_intent is not None:
                        if llm_intent.kind not in ("none", "chat") and _execute_intent(llm_intent, plain):
                            break
                        if llm_intent.kind == "chat" and llm_intent.reply and body.conversation and alone and not quiet_requested(plain):
                            reply = llm_intent.reply
                            with state_lock:
                                ctx_key = speaker_context_key or member or sticky_member
                                context = [
                                    *llm_hist,
                                    {"role": "user", "content": plain[:200]},
                                    {"role": "assistant", "content": reply[:120]},
                                ][-8:]
                                conversations[body.session_id] = (time.time() + 120, ctx_key, epoch, context, store)
                            break

            if not reply and body.conversation and recognized and not alone:
                # A public greeting may be spoken even if the speaker cannot be separated.
                # Keep any personal lookup, care action and conversation history out of this path.
                choices = {social_reply(utterance.text) for utterance, _, _ in recognized}
                if len(choices) == 1:
                    reply = choices.pop()

            for utterance, member, score in (() if reply else recognized):
                if store.epoch() != epoch or not store.session_valid(body.session_id, current["id"]):
                    break
                plain = utterance.text
                if body.conversation and alone and not quiet_requested(plain):
                    with state_lock:
                        now = time.time()
                        for key in [key for key, turn_state in conversations.items() if turn_state[0] < now]:
                            conversations.pop(key, None)
                        previous = conversations.get(body.session_id)
                    effective_member = speaker_context_key or member or sticky_member
                    follow_up = previous and previous[1:3] == (effective_member, epoch)
                    if addressed(plain) or follow_up or question(plain) or social_reply(plain) or body.daily_chat:
                        history = previous[3] if follow_up else []
                        # Personal memory/profile lookup strictly uses verified voiceprint `member` (never sticky).
                        reply = constrain(dialogue.answer(
                            store.member(member) if member else None,
                            intent_text(plain), alone, history,
                            daily_chat=body.daily_chat,
                        ))
                        is_private_lookup = bool(member) or private_question(plain) or bool(re.search(r"档案|资料|登记|记忆|去过|女儿|儿子|我叫什么|我是谁", plain))
                        with state_lock:
                            # Keep casual multi-turn replies for natural chat; never cache private archive lookups.
                            next_turns = [] if is_private_lookup else [{"role": "user", "content": plain[:200]}]
                            if not is_private_lookup and reply:
                                next_turns.append({"role": "assistant", "content": reply[:120]})
                            context = [*history, *next_turns][-8:]
                            conversations[body.session_id] = (time.time() + 120, effective_member, epoch, context, store)
                        break
                if quiet_requested(plain):
                    with state_lock:
                        conversations.pop(body.session_id, None)
                narrative = strip_address(utterance.text)
                if narrative and not question(utterance.text) and not quiet_requested(utterance.text):
                    fact = family_name_statement(narrative)
                    if fact and member and alone:
                        next_epoch = store.remember_family_name(
                            member, fact, device_id=current["id"], location=current["location"],
                            session_id=body.session_id, captured=body.captured_at + utterance.start,
                            score=score, epoch=epoch,
                        )
                        if epoch != next_epoch:
                            reply, epoch = "", next_epoch
                    else:
                        store.add_memory(
                            narrative, member if alone else None, source="voice", device_id=current["id"],
                            location=current["location"], captured=body.captured_at + utterance.start,
                            score=score, confirmed=False,
                            kind="overlap" if utterance.overlap else memory_kind(narrative),
                            expected_epoch=epoch,
                        )
                # Explicit questions outrank an earlier greeting within the same clip.
                candidate, action = dialogue.decide(member, utterance.text, alone)
                if candidate and (not reply or action in ("answer", "quiet")):
                    reply = constrain(candidate)
            if body.conversation and recognized and not alone and not reply:
                if any(addressed(u.text) or question(u.text) or social_reply(u.text) for u, _, _ in recognized):
                    reply = "刚才的声音没分清。请你单独再说一次。"
            t_dialogue_ms = round((time.perf_counter() - t_dialogue_0) * 1000, 1)

            if store.epoch() != epoch or not store.session_valid(body.session_id, current["id"]):
                store.finish_turn(body.event_id, "cancelled")
                return {"status": "cancelled", "response_id": None}

            response_id = None
            audio_unavailable = False
            inline_audio_b64 = None
            t_tts_ms = 0.0
            if reply:
                t_tts_0 = time.perf_counter()
                try:
                    voice_prof = store.active_voice_profile(current["id"])
                    if voice_prof:
                        audio = synthesize_with_profile(engine, reply, voice_prof, config, speed_override=body.tts_speed)
                    else:
                        audio = _synthesize(engine, reply, speed=body.tts_speed)
                except Exception:
                    if not body.conversation:
                        raise
                    audio = None
                    audio_unavailable = True
                    log.warning("Family reply synthesis failed", exc_info=True)
                t_tts_ms = round((time.perf_counter() - t_tts_0) * 1000, 1)
                if audio is not None and store.epoch() == epoch and store.session_valid(body.session_id, current["id"]):
                    with state_lock:
                        last_replies[body.session_id] = reply
                    if body.inline_audio:
                        inline_audio_b64 = base64.b64encode(audio).decode()
                        response_id = uid()
                    else:
                        response_id = uid()
                        with state_lock:
                            for expired in [k for k, v in playback.items() if v["expires"] < time.time()]:
                                playback.pop(expired, None)
                            playback[response_id] = {
                                "device_id": current["id"], "session_id": body.session_id,
                                "store": store, "epoch": epoch, "expires": time.time() + 15, "audio": audio,
                            }

            store.finish_turn(body.event_id)
            t_total_ms = round((time.perf_counter() - t_start) * 1000, 1)
            timings = {
                "analyze_ms": t_analyze_ms,
                "dialogue_ms": t_dialogue_ms,
                "tts_ms": t_tts_ms,
                "total_ms": t_total_ms,
            }
            with state_lock:
                metrics_history.append({
                    "at": time.time(),
                    "device": current["name"],
                    "speaker_status": speaker_info["status"],
                    "action": action_info["kind"] if action_info else "reply" if reply else "listen",
                    **timings,
                })
            if config.get("log_private_conversations", False):
                chat_logger.log_turn(
                    device=current["name"],
                    session_id=body.session_id,
                    transcript=transcript,
                    reply=reply,
                    speaker=speaker_info,
                    action=action_info,
                    timings=timings,
                    alone=alone,
                    denoised=body.denoised,
                    daily_chat=body.daily_chat,
                )

            result = {"status": "ready" if response_id else "listening", "response_id": response_id}
            if body.conversation and store.epoch() == epoch and store.session_valid(body.session_id, current["id"]):
                result.update(
                    transcript=transcript,
                    reply=reply if response_id or audio_unavailable else "",
                    speaker=speaker_info,
                    timings=timings,
                )
                if action_info:
                    result["action"] = action_info
                if inline_audio_b64 is not None:
                    result["audio_b64"] = inline_audio_b64
                if audio_unavailable:
                    result["audio_unavailable"] = True
            return result
        except HTTPException:
            if began:
                store.finish_turn(body.event_id, "failed")
            raise
        except Exception as error:
            if began:
                store.finish_turn(body.event_id, "failed")
            log.exception("Voice processing failed")
            raise HTTPException(503, "语音处理暂不可用，请在管理员工作台检查模型与服务器日志") from error
        finally:
            slots.release()

    @app.post("/v1/playback")
    def get_playback(body: PlaybackInput, current=Depends(device)):
        store = coordination.stores[current["community_id"]]
        with state_lock:
            value = playback.get(body.response_id)
            if not value or value["device_id"] != current["id"] or value["session_id"] != body.session_id:
                raise HTTPException(404, "播报不存在或不属于此会话")
            playback.pop(body.response_id, None)
        if value["expires"] < time.time() or value["epoch"] != store.epoch() or not store.session_valid(body.session_id, current["id"]):
            raise HTTPException(410, "播报已经过期或取消")
        return {"response_id": body.response_id, "device_id": current["id"], "session_id": body.session_id, "audio_b64": base64.b64encode(value["audio"]).decode()}

    return app
