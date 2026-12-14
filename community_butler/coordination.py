from __future__ import annotations

import re
import secrets
import time

from . import COMMUNITY
from .intents import assistance_requested
from .store import Store, token_hash, uid


DEFAULT_COMMUNITY = "default"
LOCAL_ROLES = {"community": "本机社区端", "care": "本机护理端", "operations": "本机后端"}
ONLINE_SECONDS = 15


class Coordination:
    def __init__(self, store):
        self.root = store
        self.stores = {DEFAULT_COMMUNITY: store}
        with store.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS communities(id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE);
                CREATE TABLE IF NOT EXISTS role_access(
                    id TEXT PRIMARY KEY, community TEXT NOT NULL, role TEXT NOT NULL,
                    name TEXT NOT NULL, digest TEXT NOT NULL UNIQUE, last_seen REAL, revoked INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS care_profiles(
                    role_id TEXT PRIMARY KEY REFERENCES role_access(id) ON DELETE CASCADE,
                    shift TEXT NOT NULL, service_focus TEXT NOT NULL);
            """)
            db.execute("BEGIN IMMEDIATE")
            if "device" not in {row[1] for row in db.execute("PRAGMA table_info(role_access)")}:
                db.execute("ALTER TABLE role_access ADD COLUMN device INTEGER NOT NULL DEFAULT 0")
            db.execute("INSERT OR IGNORE INTO communities VALUES(?,?)", (DEFAULT_COMMUNITY, COMMUNITY))
            for role, name in LOCAL_ROLES.items():
                key = f"device:{role}"
                if db.execute("SELECT 1 FROM meta WHERE key=?", (key,)).fetchone():
                    continue
                token = secrets.token_urlsafe(32)
                db.execute("INSERT INTO meta VALUES(?,?)", (key, token))
                db.execute("INSERT INTO role_access(id,community,role,name,digest,device) VALUES(?,?,?,?,?,1)",
                           (f"local-{role}", DEFAULT_COMMUNITY, role, name, token_hash(token)))
        for row in self.communities():
            if row["id"] != DEFAULT_COMMUNITY:
                self.stores[row["id"]] = Store(store.path.parent / "communities" / f"{row['id']}.sqlite3")

    def communities(self):
        with self.root.db() as db:
            return [dict(row) for row in db.execute("SELECT * FROM communities ORDER BY name")]

    def community_name(self, community):
        with self.root.db() as db:
            return db.execute("SELECT name FROM communities WHERE id=?", (community,)).fetchone()[0]

    def add_community(self, name):
        key = uid()
        with self.root.lock:
            with self.root.db() as db:
                db.execute("INSERT INTO communities VALUES(?,?)", (key, name))
                store = Store(self.root.path.parent / "communities" / f"{key}.sqlite3")
            self.stores[key] = store
        return {"id": key, "name": name}

    def issue(self, role, community, name):
        token = secrets.token_urlsafe(32)
        key = uid()
        with self.root.db() as db:
            db.execute("INSERT INTO role_access(id,community,role,name,digest,device) VALUES(?,?,?,?,?,1)",
                       (key, community, role, name, token_hash(token)))
        return {"id": key, "name": name, "token": token}

    def session(self, token):
        with self.root.db() as db:
            row = db.execute("UPDATE role_access SET last_seen=? WHERE digest=? AND device=1 AND revoked=0 "
                             "RETURNING id AS actor,role,community,name", (time.time(), token_hash(token))).fetchone()
            return dict(row) if row else None

    def community_devices(self, community):
        with self.root.db() as db:
            return [dict(row) for row in db.execute(
                "SELECT id,name FROM role_access WHERE community=? AND role='community' "
                "AND device=1 AND revoked=0 AND id!='local-community' ORDER BY name,id", (community,))]

    def revoke_community_device(self, community, device_id):
        with self.root.db() as db:
            return bool(db.execute("UPDATE role_access SET revoked=1 WHERE id=? AND community=? AND role='community' "
                                   "AND id!='local-community' AND revoked=0", (device_id, community)).rowcount)

    def reissue_carer(self, community, carer):
        token = secrets.token_urlsafe(32)
        with self.root.db() as db:
            row = db.execute("UPDATE role_access SET digest=?,device=1,last_seen=NULL "
                             "WHERE id=? AND community=? AND role='care' AND revoked=0 AND id!='local-care' "
                             "RETURNING name", (token_hash(token), carer, community)).fetchone()
            return {"id": carer, "name": row["name"], "token": token} if row else None

    def carers(self, community):
        with self.root.db() as db:
            rows = db.execute("SELECT a.id,a.name,a.last_seen,a.revoked,a.device,p.shift,p.service_focus "
                              "FROM role_access a LEFT JOIN care_profiles p ON p.role_id=a.id "
                              "WHERE a.role='care' AND a.community=? ORDER BY a.name", (community,))
            return [dict(row, online=bool(row["device"] and not row["revoked"] and row["last_seen"]
                                         and row["last_seen"] > time.time()-ONLINE_SECONDS))
                    for row in rows]

    def revoke_carer(self, community, carer):
        with self.root.db() as db:
            db.execute("UPDATE role_access SET revoked=1 WHERE id=? AND community=? AND role='care'", (carer, community))
        with self.stores[community].db() as db:
            db.execute("UPDATE care_cases SET assignee=NULL, assignee_name=NULL, state='waiting', updated=? "
                       "WHERE assignee=? AND state='claimed'", (time.time(), carer))

    def device(self, token):
        with self.root.lock:
            stores = list(self.stores.items())
        for community, store in stores:
            device = store.authenticate_device(token)
            if device:
                return dict(device, community_id=community)
        return None

    def summary(self, community):
        store = self.stores[community]
        with store.db() as db:
            row = db.execute("""
                SELECT COUNT(*) AS families,
                    COUNT(CASE WHEN last_seen>? THEN 1 END) AS families_online
                    FROM devices WHERE revoked=0
            """, (time.time()-ONLINE_SECONDS,)).fetchone()
            waiting = db.execute("SELECT COUNT(*) FROM care_cases WHERE state='waiting'").fetchone()[0]
            active = db.execute("SELECT COUNT(*) FROM care_cases WHERE state='claimed'").fetchone()[0]
        carers = self.carers(community)
        return {**dict(row), "carers_online": sum(row["online"] for row in carers),
                "carers": sum(not row["revoked"] for row in carers),
                "waiting": waiting, "active": active}


__all__ = ["Coordination", "DEFAULT_COMMUNITY", "LOCAL_ROLES", "ONLINE_SECONDS", "assistance_requested"]

