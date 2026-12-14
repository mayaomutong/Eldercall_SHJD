from __future__ import annotations

import json
import logging
import os
import re
import secrets
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from .client import API, save_device, saved_devices
from .config import home, local_connection, save_settings, settings
from .coordination import DEFAULT_COMMUNITY, Coordination
from .credentials import load_registration, local_device_key, protect, write_registration
from .sample_data import COMMUNITIES, seed
from .store import Store, token_hash


IDENTITIES = "local-test-identities"
LOOPBACK = ("127.0.0.1", "localhost", "::1")
LOGGER = logging.getLogger(__name__)


def activate(command, device_file=None):
    if os.environ.get("BUTLER_HOME") or command == "preview" or (command == "terminal" and device_file):
        return
    base = home()
    target = base / "shared-test"
    if target.is_dir() and not (target / IDENTITIES).is_file():
        raise RuntimeError(f"共享数据目录缺少本机登记文件：{target}")
    if not target.exists():
        if paired_remotely(command):
            return
        initialize(base, target, settings())
    os.environ["BUTLER_HOME"] = str(target)


def paired_remotely(command):
    if command == "terminal":
        return any(urlsplit(device["server_url"]).hostname not in LOOPBACK for device in saved_devices())
    role = {"desktop": "community", "care": "care"}.get(command)
    registration = load_registration(role) if role else None
    return bool(registration and urlsplit(registration["address"]).hostname not in LOOPBACK)


def initialize(base, target, config):
    config = dict(config)
    if config["host"] in LOOPBACK and int(config["port"]) == 8765:
        config["port"] = 8767
    prior = os.environ.get("BUTLER_HOME")
    with TemporaryDirectory(prefix="shared-setup-", dir=base) as temporary:
        stage = Path(temporary) / "data"
        stage.mkdir()
        copy_previous_run(base, stage)
        os.environ["BUTLER_HOME"] = str(stage)
        try:
            save_settings(config)
            root_file = stage / "community.sqlite3"
            existing = root_file.is_file()
            coordination = Coordination(Store(root_file))
            if not existing:
                seed(coordination)
            provision_local_devices(coordination, config)
        finally:
            if prior is None:
                os.environ.pop("BUTLER_HOME", None)
            else:
                os.environ["BUTLER_HOME"] = prior
        try:
            stage.rename(target)
        except OSError:
            if not (target / IDENTITIES).is_file():
                raise


def copy_previous_run(base, stage):
    runs = sorted((base / "pilot-runs").glob("*/community.sqlite3"),
                  key=lambda file: file.stat().st_mtime, reverse=True)
    expected = {row[0] for row in COMMUNITIES}
    for database in runs:
        try:
            with legacy_snapshot(database) as source:
                rows = source.execute("SELECT id,name FROM communities").fetchall()
                if not expected <= {name for _, name in rows}:
                    continue
                paths = [database.name]
                for key, _ in rows:
                    if key != DEFAULT_COMMUNITY:
                        if not re.fullmatch(r"[\w-]+", key):
                            raise ValueError("无效的社区目录")
                        paths.append(f"communities/{key}.sqlite3")
            with TemporaryDirectory(dir=stage.parent) as snapshot:
                snapshot = Path(snapshot)
                for path in paths:
                    copy_database(database.parent / path, snapshot / path)
                for path in snapshot.iterdir():
                    path.rename(stage / path.name)
            return
        except (OSError, ValueError, sqlite3.Error) as error:
            LOGGER.warning("旧试验库 %s 无法迁移：%s", database.parent.name, error)


def read_only(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)


@contextmanager
def legacy_snapshot(path):
    wal = Path(f"{path}-wal")
    if wal.exists():
        with closing(read_only(path)) as source:
            yield source
        return

    # A closed WAL database can be read without creating sidecars in its old directory.
    before = path.stat()
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as source:
        yield source
    after = path.stat()
    if wal.exists() or (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
        raise OSError("旧试验库在迁移时有写入")


def copy_database(origin, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with legacy_snapshot(origin) as source, closing(sqlite3.connect(destination)) as snapshot:
        source.backup(snapshot)
        if snapshot.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("旧试验库未通过完整性检查")


def provision_local_devices(coordination, config):
    endpoint, certificate = local_connection(config)
    ca = API(endpoint, ca_file=certificate).public_certificate()
    root = coordination.root.path
    identities = {"community": [], "care": []}
    for community in sorted(coordination.communities(), key=lambda row: (row["id"] != DEFAULT_COMMUNITY, row["name"])):
        community_id, name = community["id"], community["name"]
        token = (local_device_key("community", root) if community_id == DEFAULT_COMMUNITY else
                 coordination.issue("community", community_id, name + "社区工作台")["token"])
        identities["community"].append([name, token])
        for carer in coordination.carers(community_id):
            if carer["revoked"]:
                continue
            token = (local_device_key("care", root) if carer["id"] == "local-care" else
                     coordination.reissue_carer(community_id, carer["id"])["token"])
            identities["care"].append([f"{name} · {carer['name']}", token])
        store = coordination.stores[community_id]
        devices = []
        with store.db() as db:
            for row in db.execute("SELECT id,name,location FROM devices WHERE revoked=0").fetchall():
                token = secrets.token_urlsafe(32)
                db.execute("UPDATE devices SET token_hash=? WHERE id=?", (token_hash(token), row["id"]))
                devices.append({"device_id": row["id"], "name": row["name"], "location": row["location"],
                                "token": token, "community_name": name, "local_test_device": True})
        for device in devices:
            save_device(device, endpoint, ca)

    data = json.dumps(identities, ensure_ascii=False).encode()
    write_registration(home() / IDENTITIES, protect(data, True) if os.name == "nt" else data)


def is_shared_workspace():
    return (home(create=False) / IDENTITIES).is_file()


def local_identities(role):
    if role == "operations" or not is_shared_workspace():
        return []
    root = home(create=False)
    data = (root / IDENTITIES).read_bytes()
    if os.name == "nt":
        data = protect(data, False)
    with closing(read_only(root / "community.sqlite3")) as db:
        active = {row[0] for row in db.execute("SELECT digest FROM role_access WHERE role=? AND revoked=0", (role,))}
    return [(label, token) for label, token in json.loads(data)[role] if token_hash(token) in active]
