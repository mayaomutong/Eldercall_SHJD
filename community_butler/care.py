from __future__ import annotations

import time
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from .store import uid
from .schema import inspect_tables
from .call_priority import PRIORITY_ORDER


Priority = Literal["normal", "important", "urgent"]


class Care:
    def __init__(self, store):
        self.store = store

    def open(self, device, session_id, transcript, event_id, priority="normal"):
        now = time.time()
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self.store._session_valid(db, session_id, device):
                return False
            previous = db.execute("""SELECT c.device_id FROM care_messages m JOIN care_cases c ON c.id=m.case_id
                WHERE m.event_id=?""", (event_id,)).fetchone()
            if previous:
                return previous["device_id"] == device
            current = db.execute("SELECT id,priority FROM care_cases WHERE device_id=? AND state!='closed'", (device,)).fetchone()
            case = current["id"] if current else uid()
            if not current:
                db.execute("INSERT INTO care_cases(id,device_id,state,created,updated,priority) VALUES(?,?,'waiting',?,?,?)",
                           (case, device, now, now, priority))
            elif PRIORITY_ORDER[priority] > PRIORITY_ORDER[current["priority"]]:
                db.execute("UPDATE care_cases SET priority=? WHERE id=?", (priority, case))
            self.add_message(db, case, "family", "家庭端", transcript, now, event_id)
        return True

    @staticmethod
    def add_message(db, case, role, name, text, now, event_id=None):
        db.execute("INSERT OR IGNORE INTO care_messages(case_id,role,name,text,created,event_id) VALUES(?,?,?,?,?,?)",
                   (case, role, name, text, now, event_id))
        db.execute("UPDATE care_cases SET updated=? WHERE id=?", (now, case))

    def say_as_family(self, device, session_id, transcript, event_id, *, auto_open=False):
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self.store._session_valid(db, session_id, device):
                return False
            case = db.execute("SELECT id FROM care_cases WHERE device_id=? AND state!='closed'", (device,)).fetchone()
            if not case:
                if not auto_open:
                    return False
                now = time.time()
                case_id = uid()
                db.execute("INSERT INTO care_cases(id,device_id,state,created,updated,priority) VALUES(?,?,'waiting',?,?,?)",
                           (case_id, device, now, now, "normal"))
                self.add_message(db, case_id, "family", "家庭端", transcript, now, event_id)
                return True
            self.add_message(db, case["id"], "family", "家庭端", transcript, time.time(), event_id)
        return True

    def cancel_by_family(self, device, session_id, event_id):
        """Allow a senior to cancel an unclaimed call or notify an assigned carer."""
        now = time.time()
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self.store._session_valid(db, session_id, device):
                return None
            case = db.execute("SELECT id,state FROM care_cases WHERE device_id=? AND state!='closed'", (device,)).fetchone()
            if not case:
                return "none"
            if case["state"] == "waiting":
                self.add_message(db, case["id"], "family", "家庭端", "家庭端已取消本次呼叫。", now, event_id)
                db.execute("UPDATE care_cases SET state='closed', updated=? WHERE id=?", (now, case["id"]))
                return "closed"
            self.add_message(db, case["id"], "family", "家庭端", "家庭端表示目前没事了，可暂缓或取消上门。", now, event_id)
            return "notified"

    def snapshot(self, actor):
        with self.store.db() as db:
            base = "SELECT c.*,d.name,d.location FROM care_cases c JOIN devices d ON d.id=c.device_id WHERE "
            params = (actor["actor"],) if actor["role"] == "care" else ()
            scope = " AND (c.state='waiting' OR c.assignee=?)" if params else ""
            active = db.execute(base + "c.state!='closed'" + scope +
                                " ORDER BY CASE c.state WHEN 'waiting' THEN 0 ELSE 1 END, c.created", params).fetchall()
            history = db.execute(base + "c.state='closed'" + scope + " ORDER BY c.updated DESC LIMIT 100", params).fetchall()
            data = [dict(row) for row in (*active, *history)]
            for case in data:
                case["messages"] = [dict(row) for row in reversed(db.execute(
                    "SELECT id,role,name,text,created FROM care_messages WHERE case_id=? ORDER BY id DESC LIMIT 40",
                    (case["id"],)).fetchall())]
                if case["state"] != "closed" and (actor["role"] == "community" or
                                                   case["assignee"] == actor["actor"]):
                    case["residents"] = self.store.household_residents(case["device_id"])
        return data

    def action(self, actor, case_id, action, text, priority=None):
        now = time.time()
        role = actor["role"]
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM care_cases WHERE id=?", (case_id,)).fetchone()
            if not row or (role == "care" and row["state"] != "waiting" and row["assignee"] != actor["actor"]):
                raise HTTPException(404, "找不到这条呼叫")
            if row["state"] == "closed":
                raise HTTPException(409, "这条呼叫已经结束")
            if action == "claim":
                if role != "care" or row["state"] != "waiting":
                    raise HTTPException(409, "此呼叫已被接单或当前账号无法接单")
                db.execute("UPDATE care_cases SET state='claimed',assignee=?,assignee_name=? WHERE id=?",
                           (actor["actor"], actor["name"], case_id))
                text = f"护理人员{actor['name']}已接单。"
            elif role == "care" and row["assignee"] != actor["actor"]:
                raise HTTPException(409, "请先接单")
            elif action == "priority":
                if priority is None:
                    raise HTTPException(422, "请选择优先级")
                db.execute("UPDATE care_cases SET priority=? WHERE id=?", (priority, case_id))
                self.store.audit(db, "care.priority", case_id)
                return {"ok": True}
            elif action == "close":
                db.execute("UPDATE care_cases SET state='closed' WHERE id=?", (case_id,))
                text = "这次社区联系已结束。"
            elif not text:
                raise HTTPException(422, "请输入要发送的内容")
            self.add_message(db, case_id, role, actor["name"], text, now)
        return {"ok": True}

    def family_updates(self, device, since):
        with self.store.db() as db:
            rows = db.execute("""
                SELECT m.id,m.name,m.text,m.created FROM care_messages m
                JOIN care_cases c ON c.id=m.case_id
                WHERE c.device_id=? AND m.role!='family' AND m.id>? AND m.created>? ORDER BY m.id LIMIT 20
            """, (device, since, time.time()-120))
            active_case = db.execute(
                "SELECT id,state,priority,assignee_name,created FROM care_cases WHERE device_id=? AND state!='closed'",
                (device,),
            ).fetchone()
            return {
                "messages": [dict(row) for row in rows],
                "active": active_case is not None,
                "state": active_case["state"] if active_case else None,
                "priority": active_case["priority"] if active_case else None,
                "assignee_name": active_case["assignee_name"] if active_case else None,
                "created": active_case["created"] if active_case else None,
            }

    def outgoing_message(self, device, message_id):
        with self.store.db() as db:
            return db.execute("""
                SELECT m.text FROM care_messages m JOIN care_cases c ON c.id=m.case_id
                WHERE c.device_id=? AND m.id=? AND m.role!='family' AND m.created>?
            """, (device, message_id, time.time()-120)).fetchone()

    def family_history(self, device, *, active_only=False):
        with self.store.db() as db:
            db.execute("BEGIN")
            active = db.execute(
                "SELECT id,state FROM care_cases WHERE device_id=? AND state!='closed'", (device,)
            ).fetchone()
            rows = db.execute("""SELECT m.id,m.role,m.name,m.text,m.created,c.state,c.id AS case_id
                FROM care_messages m JOIN care_cases c ON c.id=m.case_id
                WHERE c.device_id=? AND (?=0 OR c.state!='closed') ORDER BY m.id DESC LIMIT 100""",
                              (device, int(active_only))).fetchall()
            return {"active": bool(active), "state": active["state"] if active else None,
                    "messages": [dict(row) for row in reversed(rows)]}


class NameInput(BaseModel):
    name: str = Field(min_length=1, max_length=30)


class AccessInput(NameInput):
    community: str = Field(min_length=1, max_length=40)


class CareAction(BaseModel):
    action: Literal["claim", "message", "close", "priority"]
    text: str = Field(default="", max_length=70)
    priority: Priority | None = None


def install_care_routes(app, coordination, staff_or_care, operator):
    @app.get("/operations/communities")
    def communities(_=Depends(operator)):
        return [dict(row, **coordination.summary(row["id"])) for row in coordination.communities()]

    @app.get("/operations/data-model/{community}")
    def data_model(community: str, _=Depends(operator)):
        if community not in coordination.stores:
            raise HTTPException(404, "找不到该社区")
        return {"community": coordination.community_name(community),
                "tables": inspect_tables(coordination.root, coordination.stores[community])}

    @app.post("/operations/communities")
    def create_community(body: NameInput, _=Depends(operator)):
        import sqlite3
        if not body.name.strip():
            raise HTTPException(422, "请填写社区名称")
        try:
            return coordination.add_community(body.name.strip())
        except sqlite3.IntegrityError as error:
            raise HTTPException(409, "社区名称已经存在") from error

    @app.post("/operations/community-access")
    def community_access(body: AccessInput, _=Depends(operator)):
        if body.community not in coordination.stores or not body.name.strip():
            raise HTTPException(422, "请选择社区并填写账号名称")
        return coordination.issue("community", body.community, body.name.strip())

    @app.get("/operations/communities/{community}/devices")
    def community_devices(community: str, _=Depends(operator)):
        return coordination.community_devices(community)

    @app.delete("/operations/communities/{community}/devices/{device_id}")
    def revoke_community_device(community: str, device_id: str, _=Depends(operator)):
        if not coordination.revoke_community_device(community, device_id):
            raise HTTPException(404, "找不到可撤销的社区端设备")
        return {"ok": True}

    @app.get("/coordination/overview")
    def overview(actor=Depends(staff_or_care)):
        community = actor["community"]
        store = coordination.stores[community]
        return {"name": actor["name"], "role": actor["role"], "community_name": coordination.community_name(community),
                "observed_at": time.time(),
                "cases": Care(store).snapshot(actor),
                "summary": coordination.summary(community),
                "activity": store.activity_buckets(12),
                "missed_reminders": store.missed_reminders(),
                "carers": coordination.carers(community) if actor["role"] != "care" else [],
                "families": store.devices() if actor["role"] != "care" else []}

    @app.post("/coordination/carers")
    def add_carer(body: NameInput, actor=Depends(staff_or_care)):
        if actor["role"] == "care":
            raise HTTPException(403, "需要社区端账号")
        if not body.name.strip():
            raise HTTPException(422, "请填写护理人员姓名")
        return coordination.issue("care", actor["community"], body.name.strip())

    @app.delete("/coordination/carers/{carer}")
    def revoke_carer(carer: str, actor=Depends(staff_or_care)):
        if actor["role"] == "care":
            raise HTTPException(403, "需要社区端账号")
        coordination.revoke_carer(actor["community"], carer)
        return {"ok": True}

    @app.post("/coordination/carers/{carer}/device")
    def reissue_carer(carer: str, actor=Depends(staff_or_care)):
        if actor["role"] != "community":
            raise HTTPException(403, "需要社区端权限")
        result = coordination.reissue_carer(actor["community"], carer)
        if result is None:
            raise HTTPException(404, "找不到可更新授权的护理人员")
        return result

    @app.post("/coordination/cases/{case}/action")
    def action(case: str, body: CareAction, actor=Depends(staff_or_care)):
        return Care(coordination.stores[actor["community"]]).action(actor, case, body.action, body.text.strip(), body.priority)

