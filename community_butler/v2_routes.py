"""V2 REST routes: Knowledge Base RAG, Health Tags, Calendar & Proactive Reminders,
Voice Presets / Authorized Family Voice Cloning, and Guardian PIN enforcement."""
from __future__ import annotations

import base64
import binascii
import calendar as _cal
from datetime import datetime
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from .dialogue import constrain
from .rag import ARTICLE_CATEGORIES, CommunityRAG
from .speech import read_wav, wav_bytes
from .store import uid
from .voice_cloning import PRESET_BY_REF, VOICE_PRESETS, save_family_voice_sample, synthesize_with_profile

TagGroup = Literal["condition", "allergy", "mobility", "medication", "habit"]
ScheduleKind = Literal["medication", "health", "activity", "safety"]
ScheduleScope = Literal["member", "household", "community"]


class ArticleInput(BaseModel):
    category: str = Field(min_length=1, max_length=30)
    title: str = Field(min_length=1, max_length=120)
    summary: str = Field(default="", max_length=300)
    content: str = Field(min_length=1, max_length=4000)
    source_org: str = Field(default="社区服务中心", max_length=80)
    event_time: str = Field(default="", max_length=80)
    event_location: str = Field(default="", max_length=120)
    participation: str = Field(default="", max_length=160)
    valid_until: float | None = None
    broadcast_enabled: bool = False
    status: Literal["published", "archived"] = "published"


class TagInput(BaseModel):
    tag_group: TagGroup
    label: str = Field(min_length=1, max_length=40)
    confirmed: bool = True


class HouseholdTagInput(TagInput):
    member_id: str = Field(min_length=1, max_length=64)
    guardian_pin: str = Field(min_length=4, max_length=16)


class ScheduleInput(BaseModel):
    scope: ScheduleScope = "member"
    member_id: str | None = None
    device_id: str | None = None
    kind: ScheduleKind = "medication"
    title: str = Field(min_length=1, max_length=80)
    spoken_text: str = Field(default="", max_length=200)
    time_of_day: str = Field(pattern=r"^\d{2}:\d{2}$")
    date_rule: str = Field(default="daily", max_length=40)
    dosage_note: str = Field(default="", max_length=200)
    voice_profile_id: str | None = None
    locked: bool = True


class HouseholdScheduleInput(ScheduleInput):
    guardian_pin: str = Field(min_length=4, max_length=16)


class GuardianPinInput(BaseModel):
    guardian_pin: str = Field(min_length=4, max_length=16)


class ReminderResponseInput(BaseModel):
    action: Literal["ack", "snooze"]
    note: str = Field(default="", max_length=160)
    snooze_minutes: int = Field(default=10, ge=1, le=60)


class VoiceSelectInput(BaseModel):
    profile_id: str | None = None
    preset_ref: str | None = None


class VoicePreviewInput(BaseModel):
    profile_id: str | None = None
    preset_ref: str | None = None
    text: str = Field(default="你好，我是你的社区陪伴助手，很高兴为你服务。", max_length=80)


class FamilyVoiceEnrollInput(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    relation: str = Field(default="家属", max_length=20)
    member_id: str | None = None
    device_id: str | None = None
    audio_b64: str = Field(min_length=1, max_length=900000)
    consent_confirmed: bool = False
    provider: Literal["cosyvoice_local", "cloud_clone", "preset"] = "cosyvoice_local"
    pitch: float = Field(default=1.0, ge=0.72, le=1.30)
    speed: float = Field(default=0.92, ge=0.75, le=1.20)
    guardian_pin: str | None = None


def install_v2_routes(app, coordination, engine, config, admin, staff_or_care, device):
    def verify_guardian_pin(pin: str | None):
        expected = str(config.get("guardian_pin") or "1234")
        if (pin or "").strip() != expected:
            raise HTTPException(403, "监护人验证口令不正确（为保护老人安全，需家属或社区人员操作）")

    # =========================================================================
    # 1. Community Information & Public Safety RAG Knowledge Base
    # =========================================================================
    @app.get("/coordination/knowledge")
    def list_knowledge(category: str | None = None, include_archived: bool = False, actor=Depends(staff_or_care)):
        store = coordination.stores[actor["community"]]
        return {
            "categories": {k: {"name": v[0], "color": v[1]} for k, v in ARTICLE_CATEGORIES.items()},
            "articles": store.knowledge_articles(category=category or None, include_archived=include_archived),
        }

    @app.post("/admin/knowledge")
    def create_knowledge(body: ArticleInput, store=Depends(admin)):
        if body.category not in ARTICLE_CATEGORIES:
            raise HTTPException(422, "不支持的知识库分类")
        return store.create_article(**body.model_dump())

    @app.put("/admin/knowledge/{article_id}")
    def update_knowledge(article_id: str, body: ArticleInput, store=Depends(admin)):
        if body.category not in ARTICLE_CATEGORIES:
            raise HTTPException(422, "不支持的知识库分类")
        try:
            return store.update_article(article_id, **body.model_dump())
        except ValueError as err:
            raise HTTPException(404, str(err)) from err

    @app.delete("/admin/knowledge/{article_id}")
    def delete_knowledge(article_id: str, store=Depends(admin)):
        store.delete_article(article_id)
        return {"ok": True}

    @app.post("/admin/knowledge/{article_id}/to-schedule")
    def promote_article_to_schedule(article_id: str, time_of_day: str = "09:00", date_rule: str = "daily", store=Depends(admin)):
        articles = [a for a in store.knowledge_articles(include_archived=True) if a["id"] == article_id]
        if not articles:
            raise HTTPException(404, "知识条目不存在")
        art = articles[0]
        kind = "safety" if art["category"].startswith("safety_") else "activity"
        spoken = constrain(art.get("summary") or art["title"])
        return store.create_schedule(
            scope="community", kind=kind, title=art["title"][:80], spoken_text=spoken,
            time_of_day=time_of_day, date_rule=date_rule,
            dosage_note=f"来源：{art.get('source_org', '社区')} {art.get('event_location', '')}".strip(),
            locked=False, confirmed_by="社区发布",
        )

    @app.get("/v1/knowledge/search")
    def household_knowledge_search(q: str, current=Depends(device)):
        store = coordination.stores[current["community_id"]]
        rag = CommunityRAG(store)
        answer, meta = rag.answer(q)
        return {"answer": answer, "citation": meta, "hits": rag.search(q, top_k=3)}

    # =========================================================================
    # 2. Health Tags (3-terminal writable: Community, Care, Household w/ Guardian PIN)
    # =========================================================================
    @app.get("/coordination/members/{member_id}/tags")
    def get_member_tags(member_id: str, actor=Depends(staff_or_care)):
        store = coordination.stores[actor["community"]]
        return store.member_tags(member_id)

    @app.post("/coordination/members/{member_id}/tags")
    def create_member_tag(member_id: str, body: TagInput, actor=Depends(staff_or_care)):
        store = coordination.stores[actor["community"]]
        try:
            return store.add_member_tag(
                member_id, body.tag_group, body.label.strip(),
                added_by=actor["name"], confirmed=body.confirmed,
            )
        except ValueError as err:
            raise HTTPException(404, str(err)) from err

    @app.delete("/coordination/tags/{tag_id}")
    def remove_member_tag(tag_id: str, actor=Depends(staff_or_care)):
        store = coordination.stores[actor["community"]]
        store.delete_member_tag(tag_id)
        return {"ok": True}

    @app.get("/v1/household/residents")
    def household_residents(current=Depends(device)):
        store = coordination.stores[current["community_id"]]
        return store.household_residents(current["id"])

    @app.post("/v1/household/tags")
    def household_add_tag(body: HouseholdTagInput, current=Depends(device)):
        verify_guardian_pin(body.guardian_pin)
        store = coordination.stores[current["community_id"]]
        if body.member_id not in store.household_member_ids(current["id"]):
            raise HTTPException(403, "只能为本户已绑定居民添加健康标签")
        return store.add_member_tag(
            body.member_id, body.tag_group, body.label.strip(),
            added_by="家属（家庭端确认）", confirmed=body.confirmed,
        )

    @app.delete("/v1/household/tags/{tag_id}")
    def household_delete_tag(tag_id: str, guardian_pin: str, current=Depends(device)):
        verify_guardian_pin(guardian_pin)
        store = coordination.stores[current["community_id"]]
        store.delete_member_tag(tag_id)
        return {"ok": True}

    # =========================================================================
    # 3. Schedules, 3-Terminal Calendar & Proactive Reminders
    # =========================================================================
    @app.get("/coordination/schedules")
    def list_schedules(date: str | None = None, month: str | None = None, actor=Depends(staff_or_care)):
        store = coordination.stores[actor["community"]]
        today_str = date or datetime.now().strftime("%Y-%m-%d")
        day_items = store.schedules_for_date(today_str)
        missed = store.missed_reminders(today_str)
        month_dots = {}
        if month:
            try:
                year, mon = map(int, month.split("-"))
                _, days_in_month = _cal.monthrange(year, mon)
                all_scheds = store.schedules(active_only=True)
                for day in range(1, days_in_month + 1):
                    ds = f"{year:04d}-{mon:02d}-{day:02d}"
                    wk = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[datetime(year, mon, day).weekday()]
                    kinds = sorted({s["kind"] for s in all_scheds if store._matches_date(s["date_rule"], ds, wk)})
                    if kinds:
                        month_dots[ds] = kinds
            except ValueError:
                pass
        return {
            "date": today_str,
            "items": day_items,
            "all": store.schedules(active_only=True),
            "missed": missed,
            "month_dots": month_dots,
        }

    @app.post("/coordination/schedules")
    def create_schedule(body: ScheduleInput, actor=Depends(staff_or_care)):
        store = coordination.stores[actor["community"]]
        spoken = (body.spoken_text or "").strip() or f"温馨提醒：{body.title}。{body.dosage_note}".strip()
        locked = True if body.kind == "medication" else body.locked
        return store.create_schedule(
            scope=body.scope, member_id=body.member_id, device_id=body.device_id,
            kind=body.kind, title=body.title.strip(), spoken_text=constrain(spoken),
            time_of_day=body.time_of_day, date_rule=body.date_rule.strip() or "daily",
            dosage_note=body.dosage_note.strip(), voice_profile_id=body.voice_profile_id,
            locked=locked, confirmed_by=actor["name"],
        )

    @app.put("/coordination/schedules/{schedule_id}")
    def update_schedule(schedule_id: str, body: ScheduleInput, actor=Depends(staff_or_care)):
        store = coordination.stores[actor["community"]]
        spoken = (body.spoken_text or "").strip() or f"温馨提醒：{body.title}。{body.dosage_note}".strip()
        try:
            return store.update_schedule(
                schedule_id,
                scope=body.scope, member_id=body.member_id, device_id=body.device_id,
                kind=body.kind, title=body.title.strip(), spoken_text=constrain(spoken),
                time_of_day=body.time_of_day, date_rule=body.date_rule.strip() or "daily",
                dosage_note=body.dosage_note.strip(), voice_profile_id=body.voice_profile_id,
                locked=True if body.kind == "medication" else body.locked,
            )
        except ValueError as err:
            raise HTTPException(404, str(err)) from err

    @app.delete("/coordination/schedules/{schedule_id}")
    def delete_schedule(schedule_id: str, actor=Depends(staff_or_care)):
        store = coordination.stores[actor["community"]]
        store.delete_schedule(schedule_id)
        return {"ok": True}

    @app.post("/coordination/reminders/{log_id}/ack")
    def staff_ack_reminder(log_id: str, actor=Depends(staff_or_care)):
        store = coordination.stores[actor["community"]]
        try:
            return store.respond_reminder(log_id, "ack", note=f"由{actor['name']}核实完成")
        except ValueError as err:
            raise HTTPException(404, str(err)) from err

    @app.get("/v1/schedules/today")
    def household_today_schedules(date: str | None = None, current=Depends(device)):
        store = coordination.stores[current["community_id"]]
        date_str = date or datetime.now().strftime("%Y-%m-%d")
        return {
            "date": date_str,
            "items": store.schedules_for_date(date_str, device_id=current["id"]),
        }

    @app.post("/v1/household/schedules")
    def household_create_schedule(body: HouseholdScheduleInput, current=Depends(device)):
        verify_guardian_pin(body.guardian_pin)
        store = coordination.stores[current["community_id"]]
        spoken = (body.spoken_text or "").strip() or f"温馨提醒：{body.title}。{body.dosage_note}".strip()
        return store.create_schedule(
            scope="household" if not body.member_id else "member",
            member_id=body.member_id,
            device_id=current["id"],
            kind=body.kind,
            title=body.title.strip(),
            spoken_text=constrain(spoken),
            time_of_day=body.time_of_day,
            date_rule=body.date_rule.strip() or "daily",
            dosage_note=body.dosage_note.strip(),
            voice_profile_id=body.voice_profile_id,
            locked=True,  # Always locked against elderly voice deletion!
            confirmed_by="家属（家庭端确认）",
        )

    @app.delete("/v1/household/schedules/{schedule_id}")
    def household_delete_schedule(schedule_id: str, guardian_pin: str, current=Depends(device)):
        verify_guardian_pin(guardian_pin)
        store = coordination.stores[current["community_id"]]
        store.delete_schedule(schedule_id)
        return {"ok": True}

    @app.get("/v1/reminders/due")
    def household_due_reminders(session_id: str, current=Depends(device)):
        store = coordination.stores[current["community_id"]]
        if not store.session_valid(session_id, current["id"]):
            raise HTTPException(409, "会话已结束")
        due = store.due_reminders(current["id"])
        enriched = []
        for item in due:
            profile = store.active_voice_profile(current["id"], item.get("voice_profile_id"))
            audio_b64 = ""
            try:
                audio = synthesize_with_profile(engine, constrain(item["spoken_text"]), profile, config)
                audio_b64 = base64.b64encode(audio).decode("ascii")
            except Exception:
                audio_b64 = ""
            enriched.append({
                "log_id": item["log_id"],
                "schedule_id": item["id"],
                "kind": item["kind"],
                "title": item["title"],
                "spoken_text": item["spoken_text"],
                "dosage_note": item.get("dosage_note", ""),
                "time_of_day": item["time_of_day"],
                "locked": bool(item.get("locked", 1)),
                "voice_name": (profile or {}).get("name", "温柔女声 · 小刘"),
                "audio_b64": audio_b64,
            })
        return {"reminders": enriched}

    @app.post("/v1/reminders/{log_id}/respond")
    def household_respond_reminder(log_id: str, body: ReminderResponseInput, current=Depends(device)):
        store = coordination.stores[current["community_id"]]
        try:
            return store.respond_reminder(log_id, body.action, note=body.note, snooze_minutes=body.snooze_minutes)
        except ValueError as err:
            raise HTTPException(404, str(err)) from err

    # =========================================================================
    # 4. Personalized Voice Presets & Authorized Family Voice Cloning
    # =========================================================================
    @app.get("/v1/voices")
    def household_voices(current=Depends(device)):
        store = coordination.stores[current["community_id"]]
        active = store.active_voice_profile(current["id"])
        return {
            "presets": [p.to_dict() for p in VOICE_PRESETS],
            "profiles": store.voice_profiles(device_id=current["id"]),
            "active": active,
            "clone_configured": bool(config.get("voice_clone_url")),
        }

    @app.get("/coordination/voices")
    def staff_voices(actor=Depends(staff_or_care)):
        store = coordination.stores[actor["community"]]
        return {
            "presets": [p.to_dict() for p in VOICE_PRESETS],
            "profiles": store.voice_profiles(),
            "clone_configured": bool(config.get("voice_clone_url")),
        }

    @app.post("/v1/voices/select")
    def household_select_voice(body: VoiceSelectInput, current=Depends(device)):
        store = coordination.stores[current["community_id"]]
        if body.profile_id:
            try:
                return store.set_active_voice_profile(current["id"], profile_id=body.profile_id)
            except ValueError as err:
                raise HTTPException(404, str(err)) from err
        preset = PRESET_BY_REF.get(body.preset_ref or "")
        if not preset:
            raise HTTPException(422, "未知的预设人声")
        return store.set_active_voice_profile(
            current["id"], preset_ref=preset.ref, preset_name=preset.name,
            pitch=preset.pitch, speed=preset.speed,
        )

    @app.post("/v1/voices/preview")
    def household_preview_voice(body: VoicePreviewInput, current=Depends(device)):
        store = coordination.stores[current["community_id"]]
        profile = None
        if body.profile_id:
            profile = store.active_voice_profile(current["id"], body.profile_id)
        elif body.preset_ref and body.preset_ref in PRESET_BY_REF:
            p = PRESET_BY_REF[body.preset_ref]
            profile = {"provider": "preset", "speaker_ref": p.ref, "pitch": p.pitch, "speed": p.speed, "name": p.name}
        audio = synthesize_with_profile(engine, constrain(body.text), profile, config)
        return {"audio_b64": base64.b64encode(audio).decode("ascii")}

    def _enroll_family_voice(store, body: FamilyVoiceEnrollInput, device_id: str | None):
        if not body.consent_confirmed:
            raise HTTPException(422, "声音克隆必须勾选并取得声音本人的明确授权确认")
        try:
            raw_bytes = base64.b64decode(body.audio_b64, validate=True)
            samples = read_wav(raw_bytes)
        except (binascii.Error, ValueError) as err:
            raise HTTPException(422, str(err)) from err
        if len(samples) < 16000 * 3:
            raise HTTPException(422, "授权声音样本至少需要 3 秒清晰语音")
        sample_id = uid()
        sample_path = save_family_voice_sample(wav_bytes(samples), sample_id)
        return store.create_voice_profile(
            name=body.name.strip(),
            relation=body.relation.strip() or "家属",
            provider=body.provider,
            speaker_ref=f"family:{sample_id}",
            member_id=body.member_id,
            device_id=device_id,
            pitch=body.pitch,
            speed=body.speed,
            consent_confirmed=True,
            sample_path=sample_path,
            active=bool(device_id),
        )

    @app.post("/v1/voices/enroll-family")
    def household_enroll_family_voice(body: FamilyVoiceEnrollInput, current=Depends(device)):
        verify_guardian_pin(body.guardian_pin)
        store = coordination.stores[current["community_id"]]
        return _enroll_family_voice(store, body, current["id"])

    @app.post("/coordination/voices/enroll-family")
    def staff_enroll_family_voice(body: FamilyVoiceEnrollInput, actor=Depends(staff_or_care)):
        store = coordination.stores[actor["community"]]
        return _enroll_family_voice(store, body, body.device_id)

    @app.delete("/coordination/voices/{profile_id}")
    def staff_delete_voice(profile_id: str, actor=Depends(staff_or_care)):
        store = coordination.stores[actor["community"]]
        store.delete_voice_profile(profile_id)
        return {"ok": True}
