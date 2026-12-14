from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .config import home
from .memory import family_name_statement
from . import life


def uid() -> str:
    return str(uuid.uuid4())


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Store:
    def __init__(self, path: Path | None = None):
        self.path = path or home() / "community.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        with self.db() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > 1:
                raise RuntimeError("数据库版本比程序新，请更新程序，不能降级覆盖数据。")
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT OR IGNORE INTO meta VALUES('epoch','0');
                CREATE TABLE IF NOT EXISTS members(
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, profile TEXT NOT NULL DEFAULT '',
                    version INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS voices(
                    id TEXT PRIMARY KEY, member_id TEXT REFERENCES members(id) ON DELETE CASCADE,
                    vector TEXT NOT NULL, model TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS devices(
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, location TEXT NOT NULL,
                    token_hash TEXT UNIQUE NOT NULL, revoked INTEGER NOT NULL DEFAULT 0,
                    created REAL NOT NULL, last_seen REAL);
                CREATE TABLE IF NOT EXISTS household_members(
                    member_id TEXT PRIMARY KEY REFERENCES members(id) ON DELETE CASCADE,
                    device_id TEXT NOT NULL REFERENCES devices(id) ON DELETE CASCADE);
                CREATE INDEX IF NOT EXISTS household_members_device ON household_members(device_id);
                CREATE TABLE IF NOT EXISTS sessions(
                    id TEXT PRIMARY KEY, device_id TEXT REFERENCES devices(id),
                    active INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL, last_seen REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS turns(
                    id TEXT PRIMARY KEY, device_id TEXT NOT NULL, session_id TEXT NOT NULL,
                    status TEXT NOT NULL, created REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS turns_by_device ON turns(device_id,status);
                CREATE TABLE IF NOT EXISTS memories(
                    id TEXT PRIMARY KEY, member_id TEXT REFERENCES members(id) ON DELETE CASCADE,
                    text TEXT NOT NULL, source TEXT NOT NULL, device_id TEXT,
                    location TEXT, captured REAL NOT NULL, created REAL NOT NULL,
                    kind TEXT NOT NULL, score REAL NOT NULL DEFAULT 0,
                    version INTEGER NOT NULL DEFAULT 1, confirmed INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS memories_member ON memories(member_id,created DESC);
                CREATE INDEX IF NOT EXISTS memories_graph ON memories(member_id,captured DESC,id);
                CREATE TABLE IF NOT EXISTS cooldowns(
                    member_id TEXT REFERENCES members(id) ON DELETE CASCADE,
                    kind TEXT NOT NULL, until REAL NOT NULL, PRIMARY KEY(member_id,kind));
                CREATE TABLE IF NOT EXISTS audit(
                    id TEXT PRIMARY KEY, action TEXT NOT NULL, object_id TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS care_cases(
                    id TEXT PRIMARY KEY, device_id TEXT NOT NULL REFERENCES devices(id),
                    state TEXT NOT NULL, assignee TEXT, assignee_name TEXT, created REAL NOT NULL, updated REAL NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS care_open_per_device ON care_cases(device_id) WHERE state!='closed';
                CREATE TABLE IF NOT EXISTS care_messages(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT NOT NULL REFERENCES care_cases(id),
                    role TEXT NOT NULL, name TEXT NOT NULL, text TEXT NOT NULL, created REAL NOT NULL, event_id TEXT UNIQUE);
                CREATE INDEX IF NOT EXISTS care_messages_case ON care_messages(case_id,id);
                CREATE TABLE IF NOT EXISTS voice_profiles(
                    id TEXT PRIMARY KEY, member_id TEXT REFERENCES members(id) ON DELETE CASCADE,
                    device_id TEXT REFERENCES devices(id) ON DELETE CASCADE,
                    name TEXT NOT NULL, relation TEXT NOT NULL DEFAULT '预设',
                    provider TEXT NOT NULL DEFAULT 'preset', speaker_ref TEXT NOT NULL,
                    pitch REAL NOT NULL DEFAULT 1.0, speed REAL NOT NULL DEFAULT 0.92,
                    consent_confirmed INTEGER NOT NULL DEFAULT 0, consent_at REAL,
                    sample_path TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 0,
                    created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS knowledge_articles(
                    id TEXT PRIMARY KEY, category TEXT NOT NULL, title TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '', content TEXT NOT NULL,
                    source_org TEXT NOT NULL DEFAULT '社区服务中心',
                    event_time TEXT NOT NULL DEFAULT '', event_location TEXT NOT NULL DEFAULT '',
                    participation TEXT NOT NULL DEFAULT '', valid_until REAL,
                    broadcast_enabled INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'published',
                    created REAL NOT NULL, updated REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS knowledge_cat ON knowledge_articles(status,category,updated DESC);
                CREATE TABLE IF NOT EXISTS member_tags(
                    id TEXT PRIMARY KEY, member_id TEXT NOT NULL REFERENCES members(id) ON DELETE CASCADE,
                    tag_group TEXT NOT NULL, label TEXT NOT NULL,
                    confirmed INTEGER NOT NULL DEFAULT 1, added_by TEXT NOT NULL DEFAULT 'community',
                    created REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS member_tags_member ON member_tags(member_id,tag_group);
                CREATE TABLE IF NOT EXISTS schedules(
                    id TEXT PRIMARY KEY, scope TEXT NOT NULL DEFAULT 'member',
                    member_id TEXT REFERENCES members(id) ON DELETE CASCADE,
                    device_id TEXT REFERENCES devices(id) ON DELETE CASCADE,
                    kind TEXT NOT NULL, title TEXT NOT NULL, spoken_text TEXT NOT NULL,
                    time_of_day TEXT NOT NULL, date_rule TEXT NOT NULL DEFAULT 'daily',
                    dosage_note TEXT NOT NULL DEFAULT '', voice_profile_id TEXT,
                    locked INTEGER NOT NULL DEFAULT 1, confirmed_by TEXT NOT NULL DEFAULT 'community',
                    active INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL, updated REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS schedules_active ON schedules(active,scope,time_of_day);
                CREATE TABLE IF NOT EXISTS schedule_logs(
                    id TEXT PRIMARY KEY, schedule_id TEXT NOT NULL REFERENCES schedules(id) ON DELETE CASCADE,
                    device_id TEXT NOT NULL, trigger_date TEXT NOT NULL,
                    status TEXT NOT NULL, delivered_at REAL, ack_at REAL,
                    snooze_until REAL, note TEXT NOT NULL DEFAULT '', created REAL NOT NULL,
                    UNIQUE(schedule_id, device_id, trigger_date));
                CREATE INDEX IF NOT EXISTS schedule_logs_date ON schedule_logs(trigger_date,status);
                PRAGMA user_version=1;
            """)
            db.executescript(life.SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            if "priority" not in {row["name"] for row in db.execute("PRAGMA table_info(care_cases)")}:
                db.execute("ALTER TABLE care_cases ADD COLUMN priority TEXT NOT NULL DEFAULT 'normal'")

    @contextmanager
    def db(self):
        with self.lock:
            db = sqlite3.connect(self.path, timeout=15)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            try:
                yield db
                db.commit()
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()

    def audit(self, db, action, object_id):
        db.execute("INSERT INTO audit VALUES(?,?,?,?)", (uid(), action, object_id, time.time()))

    def bump(self, db, *, reject_older_audio=True):
        db.execute("UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='epoch'")
        if reject_older_audio:
            db.execute("INSERT INTO meta VALUES('not_before',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(time.time()),))

    def not_before(self):
        with self.db() as db:
            row = db.execute("SELECT value FROM meta WHERE key='not_before'").fetchone()
            return float(row[0]) if row else 0.0

    def epoch(self):
        with self.db() as db:
            return int(db.execute("SELECT value FROM meta WHERE key='epoch'").fetchone()[0])

    def members(self):
        with self.db() as db:
            return [dict(r) for r in db.execute("""
                SELECT m.*,h.device_id AS household_id,
                    (SELECT COUNT(*) FROM voices v WHERE v.member_id=m.id) AS voice_count
                FROM members m LEFT JOIN household_members h ON h.member_id=m.id ORDER BY m.created
            """)]

    def member(self, member_id):
        with self.db() as db:
            row = db.execute("SELECT m.*,h.device_id AS household_id FROM members m "
                             "LEFT JOIN household_members h ON h.member_id=m.id WHERE m.id=?", (member_id,)).fetchone()
            return dict(row) if row else None

    def create_member(self, name, profile="", *, household_id=None):
        member_id = uid()
        with self.db() as db:
            db.execute("INSERT INTO members(id,name,profile,created) VALUES(?,?,?,?)", (member_id, name, profile, time.time()))
            self.set_household(db, member_id, household_id)
            self.bump(db)
            self.audit(db, "member.create", member_id)
        return self.member(member_id)

    def update_member(self, member_id, name, profile, version, *, household_id=...):
        with self.db() as db:
            cursor = db.execute("UPDATE members SET name=?,profile=?,version=version+1 WHERE id=? AND version=?", (name, profile, member_id, version))
            if not cursor.rowcount:
                raise ValueError("档案已被修改或删除，请刷新后重试")
            if household_id is not ...:
                self.set_household(db, member_id, household_id)
            self.bump(db)
            self.audit(db, "member.update", member_id)
        return self.member(member_id)

    @staticmethod
    def set_household(db, member_id, household_id):
        if household_id is None:
            db.execute("DELETE FROM household_members WHERE member_id=?", (member_id,))
        else:
            allowed = db.execute(
                "SELECT 1 FROM devices WHERE id=? AND (revoked=0 OR id=(SELECT device_id "
                "FROM household_members WHERE member_id=?))", (household_id, member_id)).fetchone()
            if not allowed:
                raise ValueError("该家庭端不存在或已撤销")
            db.execute("INSERT INTO household_members(member_id,device_id) VALUES(?,?) "
                       "ON CONFLICT(member_id) DO UPDATE SET device_id=excluded.device_id", (member_id, household_id))

    def memory_graph(self, member_id=None, *, unassigned=False, offset=0, limit=8):
        with self.db() as db:
            condition = "member_id IS NULL" if unassigned else "member_id=?"
            params = () if unassigned else (member_id,)
            total = db.execute("SELECT COUNT(*) FROM memories WHERE " + condition, params).fetchone()[0]
            rows = db.execute(
                "SELECT id,member_id,text,source,location,captured,kind,confirmed,version "
                f"FROM memories WHERE {condition} ORDER BY captured DESC,id LIMIT ? OFFSET ?", (*params, limit, offset))
            return {"total": total, "records": [dict(row) for row in rows]}

    def delete_member(self, member_id):
        with self.db() as db:
            db.execute("DELETE FROM members WHERE id=?", (member_id,))
            self.bump(db)
            self.audit(db, "member.delete", member_id)

    def add_voice(self, member_id, vector, model):
        with self.db() as db:
            if not db.execute("SELECT 1 FROM members WHERE id=?", (member_id,)).fetchone():
                raise ValueError("成员已删除")
            db.execute("INSERT INTO voices VALUES(?,?,?,?,?)", (uid(), member_id, json.dumps(vector), model, time.time()))
            self.bump(db)
            self.audit(db, "voice.enroll", member_id)

    def clear_voices(self, member_id):
        with self.db() as db:
            db.execute("DELETE FROM voices WHERE member_id=?", (member_id,))
            self.bump(db)
            self.audit(db, "voice.clear", member_id)

    def voices(self):
        with self.db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM voices")]

    def household_member_ids(self, device_id):
        with self.db() as db:
            rows = db.execute("SELECT member_id FROM household_members WHERE device_id=?", (device_id,)).fetchall()
            return {row["member_id"] for row in rows}

    def household_residents(self, device_id):
        with self.db() as db:
            members = [dict(r) for r in db.execute("""
                SELECT m.id, m.name, m.profile,
                    (SELECT COUNT(*) FROM voices v WHERE v.member_id=m.id) AS voice_count
                FROM members m
                JOIN household_members h ON h.member_id=m.id
                WHERE h.device_id=?
                ORDER BY m.created
            """, (device_id,))]
            for member in members:
                # A household token does not identify which resident is speaking.
                member["recent_memories"] = []
                member["profile"] = ""
                member["tags"] = [dict(r) for r in db.execute("""
                    SELECT id, tag_group, label, confirmed, added_by FROM member_tags
                    WHERE member_id=? ORDER BY created DESC
                """, (member["id"],))]
            return members

    def activity_buckets(self, hours=12, now=None):
        """Return hourly call and voice interaction counts for dashboard charts."""
        now = now if now is not None else time.time()
        current_hour = int(now // 3600) * 3600
        start = current_hour - (hours - 1) * 3600
        buckets = {start + i * 3600: {"hour": start + i * 3600, "turns": 0, "calls": 0} for i in range(hours)}
        with self.db() as db:
            for row in db.execute("SELECT created FROM turns WHERE status='done' AND created>=?", (start,)):
                key = int(row["created"] // 3600) * 3600
                if key in buckets:
                    buckets[key]["turns"] += 1
            for row in db.execute("SELECT created FROM care_cases WHERE created>=?", (start,)):
                key = int(row["created"] // 3600) * 3600
                if key in buckets:
                    buckets[key]["calls"] += 1
        return list(buckets.values())

    def revise_life(self, actor, mid, body):
        return life.revise(self, actor, mid, body)

    def import_life(self, actor, batch):
        return life.import_rows(self, actor, batch)

    def memories(self, member_id=None):
        with self.db() as db:
            sql = "SELECT x.*,m.name FROM memories x LEFT JOIN members m ON m.id=x.member_id"
            args = ()
            if member_id:
                sql += " WHERE x.member_id=?"
                args = (member_id,)
            return [dict(r) for r in db.execute(sql + " ORDER BY x.created DESC LIMIT 200", args)]

    def family_names(self, member_id, relation):
        with self.db() as db:
            return self._family_names(db, member_id, relation)

    def _family_names(self, db, member_id, relation):
        rows = db.execute(
            """SELECT * FROM memories WHERE member_id=? AND
               ((source='voice' AND kind=?) OR
                (source='admin' AND kind!='life' AND confirmed=1 AND text LIKE ?))
               ORDER BY captured DESC""",
            (member_id, f"family_name:{relation}", f"%{relation}%"),
        )
        records = []
        for row in rows:
            fact = family_name_statement(row["text"])
            if fact and fact.relation == relation:
                records.append((dict(row), fact.name))
        return records

    def remember_family_name(self, member_id, fact, *, device_id, location, session_id, captured, score, epoch):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            state = dict(db.execute("SELECT key,value FROM meta WHERE key IN ('epoch','not_before')"))
            if int(state["epoch"]) != epoch or captured < float(state.get("not_before", 0)):
                return epoch
            if not self._session_valid(db, session_id, device_id):
                return epoch
            records = self._family_names(db, member_id, fact.relation)
            voice_rows = [(row, name) for row, name in records if row["source"] == "voice"]
            if voice_rows and captured < voice_rows[0][0]["captured"]:
                return epoch
            existing_names = {name for _, name in records}
            replace = []
            if fact.correction:
                if fact.old_name is None and len(existing_names) > 1:
                    return epoch
                replace = [row for row, name in voice_rows if name == fact.old_name or fact.old_name is None]
                if fact.old_name and fact.old_name not in existing_names:
                    return epoch
            duplicate = fact.name in existing_names
            if duplicate:
                replace = [row for row in replace if row["text"] != fact.text]
                if not replace:
                    return epoch
                db.executemany("DELETE FROM memories WHERE id=?", ((row["id"],) for row in replace))
            elif replace:
                row, *others = replace
                db.execute(
                    """UPDATE memories SET text=?,device_id=?,location=?,captured=?,score=?,version=version+1
                       WHERE id=?""",
                    (fact.text, device_id, location, captured, score, row["id"]),
                )
                db.executemany("DELETE FROM memories WHERE id=?", ((item["id"],) for item in others))
            else:
                db.execute(
                    """INSERT INTO memories(id,member_id,text,source,device_id,location,captured,created,kind,score)
                       VALUES(?,?,?,'voice',?,?,?,?,?,?)""",
                    (uid(), member_id, fact.text, device_id, location, captured, time.time(), fact.kind, score),
                )
            if records:
                # A new or corrected name can change the answer to an earlier recall.
                self.bump(db, reject_older_audio=False)
                return epoch + 1
            return epoch

    def add_memory(self, text, member_id, source="admin", device_id=None, location=None, captured=None, score=1.0, confirmed=True, kind="fact", expected_epoch=None):
        memory_id = uid()
        with self.db() as db:
            if expected_epoch is not None and int(db.execute("SELECT value FROM meta WHERE key='epoch'").fetchone()[0]) != expected_epoch:
                return None
            if member_id and not db.execute("SELECT 1 FROM members WHERE id=?", (member_id,)).fetchone():
                return None
            db.execute("INSERT INTO memories(id,member_id,text,source,device_id,location,captured,created,kind,score,confirmed) VALUES(?,?,?,?,?,?,?,?,?,?,?)", (memory_id, member_id, text, source, device_id, location, captured or time.time(), time.time(), kind, score, int(confirmed)))
            if source == "admin":
                self.bump(db)
                self.audit(db, "memory.create", memory_id)
        return memory_id

    def update_memory(self, memory_id, text, member_id, version, confirmed):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            detail = db.execute("""SELECT d.*,m.text,m.member_id FROM life_details d
                JOIN memories m ON m.id=d.memory_id WHERE m.id=?""", (memory_id,)).fetchone()
            if detail:
                if detail["member_id"] != member_id:
                    raise ValueError("生活史不能转给另一位居民，请撤回后重新录入")
                raise ValueError("请在个人生活史中修订内容和关联信息")
            if member_id and not db.execute("SELECT 1 FROM members WHERE id=?", (member_id,)).fetchone():
                raise ValueError("成员不存在")
            result = db.execute("UPDATE memories SET text=?,member_id=?,confirmed=?,source='admin',version=version+1 WHERE id=? AND version=?", (text, member_id, int(confirmed), memory_id, version))
            if not result.rowcount:
                raise ValueError("记忆已被修改或删除，请刷新")
            self.bump(db)
            self.audit(db, "memory.update", memory_id)

    def delete_memory(self, memory_id, version=None):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT version,kind FROM memories WHERE id=?", (memory_id,)).fetchone()
            if row and (version is not None or row["kind"] == "life") and version != row["version"]:
                raise ValueError("记录已变化，请刷新后删除")
            db.execute("DELETE FROM memories WHERE id=?", (memory_id,))
            self.bump(db)
            self.audit(db, "memory.delete", memory_id)

    def create_device(self, name, location):
        device_id, token = uid(), secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute("INSERT INTO devices(id,name,location,token_hash,created) VALUES(?,?,?,?,?)", (device_id,name,location,token_hash(token),time.time()))
            self.audit(db, "device.create", device_id)
        return {"device_id": device_id, "token": token, "name": name, "location": location}

    def devices(self):
        with self.db() as db:
            return [dict(r) for r in db.execute("""SELECT id,name,location,revoked,created,last_seen,
                (SELECT COUNT(*) FROM turns WHERE turns.device_id=devices.id AND turns.status='done') AS interactions
                FROM devices ORDER BY created""")]

    def authenticate_device(self, token):
        with self.db() as db:
            row = db.execute("SELECT id,name,location FROM devices WHERE token_hash=? AND revoked=0", (token_hash(token),)).fetchone()
            if row:
                db.execute("UPDATE devices SET last_seen=? WHERE id=?", (time.time(), row["id"]))
            return dict(row) if row else None

    def revoke_device(self, device_id):
        with self.db() as db:
            db.execute("UPDATE devices SET revoked=1 WHERE id=?", (device_id,))
            db.execute("UPDATE sessions SET active=0 WHERE device_id=?", (device_id,))
            self.bump(db)
            self.audit(db, "device.revoke", device_id)

    def create_session(self, device_id):
        session_id = uid()
        with self.db() as db:
            db.execute("UPDATE sessions SET active=0 WHERE device_id=?", (device_id,))
            db.execute("INSERT INTO sessions VALUES(?,?,1,?,?)", (session_id, device_id, time.time(),time.time()))
        return session_id

    def contact_session(self, device_id):
        """Share the household's active session with the on-screen contact controls."""
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id FROM sessions WHERE device_id=? AND active=1", (device_id,)).fetchone()
            if row:
                return row["id"]
            session_id, now = uid(), time.time()
            db.execute("INSERT INTO sessions VALUES(?,?,1,?,?)", (session_id, device_id, now, now))
            return session_id

    def session_valid(self, session_id, device_id):
        with self.db() as db:
            return self._session_valid(db, session_id, device_id)

    def _session_valid(self, db, session_id, device_id):
        row = db.execute("SELECT s.active,d.revoked FROM sessions s JOIN devices d ON d.id=s.device_id WHERE s.id=? AND s.device_id=?", (session_id,device_id)).fetchone()
        return bool(row and row[0] and not row[1])

    def close_session(self, session_id, device_id):
        with self.db() as db:
            db.execute("UPDATE sessions SET active=0 WHERE id=? AND device_id=?", (session_id, device_id))

    def begin_turn(self, event_id, session_id, device_id):
        with self.db() as db:
            row = db.execute("SELECT * FROM turns WHERE id=?", (event_id,)).fetchone()
            if row:
                if row["device_id"] != device_id or row["session_id"] != session_id:
                    raise ValueError("事件编号已被另一会话使用")
                return False
            db.execute("INSERT INTO turns VALUES(?,?,?,?,?)", (event_id,device_id,session_id,"processing",time.time()))
            return True

    def finish_turn(self, event_id, status="done"):
        with self.db() as db:
            db.execute("UPDATE turns SET status=? WHERE id=?", (status,event_id))

    def claim(self, member_id, kind, seconds, now=None):
        now = now if now is not None else time.time()
        with self.db() as db:
            row = db.execute("SELECT until FROM cooldowns WHERE member_id=? AND kind=?", (member_id,kind)).fetchone()
            if row and row[0] > now:
                return False
            db.execute("INSERT INTO cooldowns VALUES(?,?,?) ON CONFLICT(member_id,kind) DO UPDATE SET until=excluded.until", (member_id,kind,now+seconds))
            return True

    def silence(self, member_id, seconds=1800):
        with self.db() as db:
            for kind in ("greeting", "departure"):
                db.execute("INSERT INTO cooldowns VALUES(?,?,?) ON CONFLICT(member_id,kind) DO UPDATE SET until=excluded.until", (member_id,kind,time.time()+seconds))

    def reset_departure(self, member_id):
        with self.db() as db:
            db.execute("DELETE FROM cooldowns WHERE member_id=? AND kind='departure'", (member_id,))

    def backup(self, destination: Path):
        if destination.resolve() == self.path.resolve():
            raise ValueError("备份文件不能覆盖正在使用的数据库")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as source:
            with sqlite3.connect(destination) as target:
                source.backup(target)

    # --- V2: Member Health Tags ---
    def member_tags(self, member_id: str | None = None):
        with self.db() as db:
            if member_id:
                return [dict(r) for r in db.execute(
                    "SELECT * FROM member_tags WHERE member_id=? ORDER BY created DESC", (member_id,)
                )]
            return [dict(r) for r in db.execute("SELECT * FROM member_tags ORDER BY created DESC")]

    def add_member_tag(self, member_id: str, tag_group: str, label: str, *, added_by: str = "community", confirmed: bool = True):
        tag_id = uid()
        now = time.time()
        with self.db() as db:
            if not db.execute("SELECT 1 FROM members WHERE id=?", (member_id,)).fetchone():
                raise ValueError("居民不存在")
            dup = db.execute(
                "SELECT id FROM member_tags WHERE member_id=? AND tag_group=? AND label=?",
                (member_id, tag_group, label),
            ).fetchone()
            if dup:
                return dict(db.execute("SELECT * FROM member_tags WHERE id=?", (dup["id"],)).fetchone())
            db.execute(
                "INSERT INTO member_tags(id,member_id,tag_group,label,confirmed,added_by,created) VALUES(?,?,?,?,?,?,?)",
                (tag_id, member_id, tag_group, label, int(confirmed), added_by, now),
            )
            self.audit(db, "member_tag.create", tag_id)
            return dict(db.execute("SELECT * FROM member_tags WHERE id=?", (tag_id,)).fetchone())

    def delete_member_tag(self, tag_id: str):
        with self.db() as db:
            db.execute("DELETE FROM member_tags WHERE id=?", (tag_id,))
            self.audit(db, "member_tag.delete", tag_id)

    # --- V2: Community Information & Public Safety Knowledge Base ---
    def knowledge_articles(self, *, category: str | None = None, include_archived: bool = False):
        with self.db() as db:
            clauses, params = [], []
            if not include_archived:
                clauses.append("status='published'")
            if category:
                clauses.append("category=?")
                params.append(category)
            where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
            return [dict(r) for r in db.execute(
                f"SELECT * FROM knowledge_articles{where} ORDER BY updated DESC, created DESC", params
            )]

    def create_article(
        self,
        *,
        category: str,
        title: str,
        content: str,
        summary: str = "",
        source_org: str = "社区服务中心",
        event_time: str = "",
        event_location: str = "",
        participation: str = "",
        valid_until: float | None = None,
        broadcast_enabled: bool = False,
        status: str = "published",
    ):
        art_id = uid()
        now = time.time()
        with self.db() as db:
            db.execute("""
                INSERT INTO knowledge_articles(
                    id,category,title,summary,content,source_org,event_time,event_location,
                    participation,valid_until,broadcast_enabled,status,created,updated
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                art_id, category, title, summary, content, source_org, event_time, event_location,
                participation, valid_until, int(broadcast_enabled), status, now, now,
            ))
            self.audit(db, "knowledge.create", art_id)
            return dict(db.execute("SELECT * FROM knowledge_articles WHERE id=?", (art_id,)).fetchone())

    def update_article(self, article_id: str, **fields):
        allowed = {
            "category", "title", "summary", "content", "source_org",
            "event_time", "event_location", "participation", "valid_until",
            "broadcast_enabled", "status",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            raise ValueError("没有需要更新的字段")
        if "broadcast_enabled" in updates:
            updates["broadcast_enabled"] = int(bool(updates["broadcast_enabled"]))
        updates["updated"] = time.time()
        cols = ", ".join(f"{k}=?" for k in updates)
        with self.db() as db:
            cur = db.execute(f"UPDATE knowledge_articles SET {cols} WHERE id=?", (*updates.values(), article_id))
            if not cur.rowcount:
                raise ValueError("知识条目不存在")
            self.audit(db, "knowledge.update", article_id)
            return dict(db.execute("SELECT * FROM knowledge_articles WHERE id=?", (article_id,)).fetchone())

    def delete_article(self, article_id: str):
        with self.db() as db:
            db.execute("DELETE FROM knowledge_articles WHERE id=?", (article_id,))
            self.audit(db, "knowledge.delete", article_id)

    # --- V2: Schedules, Calendar & Proactive Reminders ---
    def schedules(self, *, device_id: str | None = None, member_id: str | None = None, active_only: bool = True):
        with self.db() as db:
            clauses, params = [], []
            if active_only:
                clauses.append("s.active=1")
            if member_id:
                clauses.append("(s.member_id=? OR s.scope='community')")
                params.append(member_id)
            elif device_id:
                clauses.append(
                    "(s.device_id=? OR s.scope='community' OR s.member_id IN (SELECT member_id FROM household_members WHERE device_id=?))"
                )
                params.extend([device_id, device_id])
            where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
            return [dict(r) for r in db.execute(f"""
                SELECT s.*, m.name AS member_name, d.name AS device_name, vp.name AS voice_name
                FROM schedules s
                LEFT JOIN members m ON m.id=s.member_id
                LEFT JOIN devices d ON d.id=s.device_id
                LEFT JOIN voice_profiles vp ON vp.id=s.voice_profile_id
                {where}
                ORDER BY s.time_of_day, s.created
            """, params)]

    def create_schedule(
        self,
        *,
        kind: str,
        title: str,
        spoken_text: str,
        time_of_day: str,
        scope: str = "member",
        member_id: str | None = None,
        device_id: str | None = None,
        date_rule: str = "daily",
        dosage_note: str = "",
        voice_profile_id: str | None = None,
        locked: bool = True,
        confirmed_by: str = "community",
    ):
        sid = uid()
        now = time.time()
        with self.db() as db:
            if member_id and not device_id:
                row = db.execute("SELECT device_id FROM household_members WHERE member_id=?", (member_id,)).fetchone()
                if row:
                    device_id = row["device_id"]
            db.execute("""
                INSERT INTO schedules(
                    id,scope,member_id,device_id,kind,title,spoken_text,time_of_day,
                    date_rule,dosage_note,voice_profile_id,locked,confirmed_by,active,created,updated
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)
            """, (
                sid, scope, member_id, device_id, kind, title, spoken_text, time_of_day,
                date_rule, dosage_note, voice_profile_id, int(locked), confirmed_by, now, now,
            ))
            self.audit(db, "schedule.create", sid)
            return dict(db.execute("SELECT * FROM schedules WHERE id=?", (sid,)).fetchone())

    def update_schedule(self, schedule_id: str, **fields):
        allowed = {
            "scope", "member_id", "device_id", "kind", "title", "spoken_text",
            "time_of_day", "date_rule", "dosage_note", "voice_profile_id", "locked", "active",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            raise ValueError("没有需要更新的字段")
        for flag in ("locked", "active"):
            if flag in updates:
                updates[flag] = int(bool(updates[flag]))
        updates["updated"] = time.time()
        cols = ", ".join(f"{k}=?" for k in updates)
        with self.db() as db:
            cur = db.execute(f"UPDATE schedules SET {cols} WHERE id=?", (*updates.values(), schedule_id))
            if not cur.rowcount:
                raise ValueError("日程不存在")
            self.audit(db, "schedule.update", schedule_id)
            return dict(db.execute("SELECT * FROM schedules WHERE id=?", (schedule_id,)).fetchone())

    def delete_schedule(self, schedule_id: str):
        with self.db() as db:
            db.execute("DELETE FROM schedules WHERE id=?", (schedule_id,))
            self.audit(db, "schedule.delete", schedule_id)

    @staticmethod
    def _matches_date(date_rule: str, date_str: str, weekday_code: str) -> bool:
        rule = (date_rule or "daily").strip().lower()
        if rule in ("daily", "*"):
            return True
        if rule == date_str:
            return True
        tokens = {tok.strip() for tok in rule.split(",") if tok.strip()}
        return weekday_code in tokens or date_str in tokens

    def schedules_for_date(self, date_str: str, *, device_id: str | None = None):
        from datetime import date as _date
        d = _date.fromisoformat(date_str)
        weekday_code = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[d.weekday()]
        items = self.schedules(device_id=device_id, active_only=True)
        matched = [row for row in items if self._matches_date(row["date_rule"], date_str, weekday_code)]
        with self.db() as db:
            logs_rows = db.execute("SELECT * FROM schedule_logs WHERE trigger_date=?", (date_str,)).fetchall()
            by_key = {}
            for lr in logs_rows:
                row_d = dict(lr)
                by_key.setdefault(row_d["schedule_id"], []).append(row_d)
        for item in matched:
            logs = by_key.get(item["id"], [])
            if device_id:
                logs = [l for l in logs if l["device_id"] == device_id]
            item["log"] = logs[0] if logs else None
            item["today_status"] = logs[0]["status"] if logs else "pending"
        return matched

    def due_reminders(self, device_id: str, now: float | None = None):
        """Return proactive reminders currently due for a household device and mark them delivered."""
        from datetime import datetime
        now = now if now is not None else time.time()
        dt = datetime.fromtimestamp(now)
        date_str = dt.strftime("%Y-%m-%d")
        weekday_code = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[dt.weekday()]
        now_minutes = dt.hour * 60 + dt.minute

        items = self.schedules(device_id=device_id, active_only=True)
        due = []
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            for item in items:
                if not self._matches_date(item["date_rule"], date_str, weekday_code):
                    continue
                try:
                    hh, mm = map(int, item["time_of_day"].split(":"))
                    sched_min = hh * 60 + mm
                except (ValueError, AttributeError):
                    continue
                # Fire if within [sched_min, sched_min + 25 min] window.
                if not (0 <= now_minutes - sched_min <= 25):
                    continue
                existing = db.execute(
                    "SELECT * FROM schedule_logs WHERE schedule_id=? AND device_id=? AND trigger_date=?",
                    (item["id"], device_id, date_str),
                ).fetchone()
                if existing:
                    if existing["status"] == "snoozed" and existing["snooze_until"] and existing["snooze_until"] <= now:
                        db.execute(
                            "UPDATE schedule_logs SET status='delivered', delivered_at=?, snooze_until=NULL WHERE id=?",
                            (now, existing["id"]),
                        )
                        due.append({**item, "log_id": existing["id"]})
                    elif existing["status"] == "delivered" and existing["delivered_at"] and now - existing["delivered_at"] > 20 * 60:
                        db.execute("UPDATE schedule_logs SET status='missed' WHERE id=?", (existing["id"],))
                    continue
                log_id = uid()
                db.execute("""
                    INSERT INTO schedule_logs(id,schedule_id,device_id,trigger_date,status,delivered_at,created)
                    VALUES(?,?,?,?,'delivered',?,?)
                """, (log_id, item["id"], device_id, date_str, now, now))
                due.append({**item, "log_id": log_id})
        return due

    def latest_delivered_reminder(self, device_id: str, now: float | None = None):
        now = now if now is not None else time.time()
        with self.db() as db:
            row = db.execute("""
                SELECT l.*, s.title, s.kind FROM schedule_logs l
                JOIN schedules s ON s.id=l.schedule_id
                WHERE l.device_id=? AND l.status IN ('delivered', 'missed', 'snoozed') AND l.delivered_at>?
                ORDER BY l.delivered_at DESC LIMIT 1
            """, (device_id, now - 3600)).fetchone()
            return dict(row) if row else None

    def respond_reminder(self, log_id: str, action: str, *, note: str = "", snooze_minutes: int = 10):
        now = time.time()
        with self.db() as db:
            row = db.execute("SELECT * FROM schedule_logs WHERE id=?", (log_id,)).fetchone()
            if not row:
                raise ValueError("找不到该提醒记录")
            if action == "ack":
                db.execute(
                    "UPDATE schedule_logs SET status='acknowledged', ack_at=?, note=? WHERE id=?",
                    (now, note[:200], log_id),
                )
            elif action == "snooze":
                db.execute(
                    "UPDATE schedule_logs SET status='snoozed', snooze_until=?, note=? WHERE id=?",
                    (now + max(1, snooze_minutes) * 60, note[:200], log_id),
                )
            else:
                raise ValueError("不支持的提醒响应操作")
            return dict(db.execute("SELECT * FROM schedule_logs WHERE id=?", (log_id,)).fetchone())

    def missed_reminders(self, date_str: str | None = None):
        from datetime import datetime
        date_str = date_str or datetime.now().strftime("%Y-%m-%d")
        now = time.time()
        with self.db() as db:
            # Automatically flag delivered reminders older than 20 minutes as missed.
            db.execute(
                "UPDATE schedule_logs SET status='missed' WHERE trigger_date=? AND status='delivered' AND delivered_at<?",
                (date_str, now - 20 * 60),
            )
            return [dict(r) for r in db.execute("""
                SELECT l.*, s.title, s.kind, s.time_of_day, s.dosage_note,
                       m.name AS member_name, d.name AS device_name, d.location
                FROM schedule_logs l
                JOIN schedules s ON s.id=l.schedule_id
                LEFT JOIN members m ON m.id=s.member_id
                LEFT JOIN devices d ON d.id=l.device_id
                WHERE l.trigger_date=? AND l.status='missed'
                ORDER BY s.time_of_day
            """, (date_str,))]

    # --- V2: Personalized Voice Profiles (Presets + Authorized Family Clones) ---
    def voice_profiles(self, *, device_id: str | None = None, member_id: str | None = None):
        with self.db() as db:
            clauses, params = [], []
            if device_id:
                clauses.append("(device_id=? OR device_id IS NULL)")
                params.append(device_id)
            if member_id:
                clauses.append("(member_id=? OR member_id IS NULL)")
                params.append(member_id)
            where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
            return [dict(r) for r in db.execute(
                f"SELECT * FROM voice_profiles{where} ORDER BY active DESC, created DESC", params
            )]

    def create_voice_profile(
        self,
        *,
        name: str,
        relation: str = "预设",
        provider: str = "preset",
        speaker_ref: str = "preset:xiaoliu_warm",
        member_id: str | None = None,
        device_id: str | None = None,
        pitch: float = 1.0,
        speed: float = 0.92,
        consent_confirmed: bool = False,
        sample_path: str = "",
        active: bool = False,
    ):
        if provider != "preset" and not consent_confirmed:
            raise ValueError("声音克隆必须先取得声音本人的明确授权确认")
        vid = uid()
        now = time.time()
        with self.db() as db:
            if active and device_id:
                db.execute("UPDATE voice_profiles SET active=0 WHERE device_id=?", (device_id,))
            db.execute("""
                INSERT INTO voice_profiles(
                    id,member_id,device_id,name,relation,provider,speaker_ref,
                    pitch,speed,consent_confirmed,consent_at,sample_path,active,created
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                vid, member_id, device_id, name, relation, provider, speaker_ref,
                pitch, speed, int(consent_confirmed), now if consent_confirmed else None,
                sample_path, int(active), now,
            ))
            self.audit(db, "voice_profile.create", vid)
            return dict(db.execute("SELECT * FROM voice_profiles WHERE id=?", (vid,)).fetchone())

    def set_active_voice_profile(self, device_id: str, profile_id: str | None = None, *, preset_ref: str | None = None, preset_name: str = "", pitch: float = 1.0, speed: float = 0.92):
        now = time.time()
        with self.db() as db:
            db.execute("UPDATE voice_profiles SET active=0 WHERE device_id=?", (device_id,))
            if profile_id:
                cur = db.execute("UPDATE voice_profiles SET active=1 WHERE id=?", (profile_id,))
                if not cur.rowcount:
                    raise ValueError("音色配置不存在")
                return dict(db.execute("SELECT * FROM voice_profiles WHERE id=?", (profile_id,)).fetchone())
            if preset_ref:
                existing = db.execute(
                    "SELECT id FROM voice_profiles WHERE device_id=? AND provider='preset' AND speaker_ref=?",
                    (device_id, preset_ref),
                ).fetchone()
                if existing:
                    db.execute("UPDATE voice_profiles SET active=1, pitch=?, speed=? WHERE id=?",
                               (pitch, speed, existing["id"]))
                    return dict(db.execute("SELECT * FROM voice_profiles WHERE id=?", (existing["id"],)).fetchone())
                vid = uid()
                db.execute("""
                    INSERT INTO voice_profiles(
                        id,device_id,name,relation,provider,speaker_ref,pitch,speed,
                        consent_confirmed,active,created
                    ) VALUES(?,?,?,'系统预设','preset',?,?,?,1,1,?)
                """, (vid, device_id, preset_name or preset_ref, preset_ref, pitch, speed, now))
                return dict(db.execute("SELECT * FROM voice_profiles WHERE id=?", (vid,)).fetchone())
        return None

    def active_voice_profile(self, device_id: str, profile_id: str | None = None):
        with self.db() as db:
            if profile_id:
                row = db.execute("SELECT * FROM voice_profiles WHERE id=?", (profile_id,)).fetchone()
                if row:
                    return dict(row)
            row = db.execute(
                "SELECT * FROM voice_profiles WHERE device_id=? AND active=1 ORDER BY created DESC LIMIT 1",
                (device_id,),
            ).fetchone()
            return dict(row) if row else None

    def delete_voice_profile(self, profile_id: str):
        with self.db() as db:
            db.execute("DELETE FROM voice_profiles WHERE id=?", (profile_id,))
            self.audit(db, "voice_profile.delete", profile_id)
