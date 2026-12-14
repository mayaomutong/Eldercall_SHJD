"""User-session Docker startup. Never opens the resident database."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

from .credentials import protect

ROOT = Path(__file__).resolve().parents[1]
KEYS = ("LIFE_PG_PASSWORD", "LIFE_NEO_PASSWORD")
COMPOSE = ["docker", "compose", "-p", "eldercall-memory", "-f", str(ROOT / "compose.memory.yaml")]


def credentials(create=False):
    values = {key: os.environ.get(key, "") for key in KEYS}
    if all(values.values()):
        return values
    if any(values.values()):
        raise ValueError("请同时提供两个数据库密码，或同时留空。")
    path = Path.home() / "CommunityButlerData" / "eldercall-memory.dpapi"
    if not path.exists():
        if not create:
            raise ValueError("请先运行记忆数据库自检。")
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps({key: secrets.token_hex(24) for key in KEYS}).encode()
        encrypted = protect(raw, True)
        with path.open("xb") as stream:
            stream.write(encrypted)
    return json.loads(protect(path.read_bytes(), False))


def probe(service, env):
    marker = "probe" + secrets.token_hex(16)
    if service == "postgres":
        command = ['sh', '-ec', 'export PGPASSWORD="$POSTGRES_PASSWORD"; '
                   'exec psql -h 127.0.0.1 -U life -d life -X -Atq -v ON_ERROR_STOP=1']
        statement = ("BEGIN; CREATE TEMP TABLE life_probe(id text); "
                     f"INSERT INTO life_probe VALUES ('{marker}'); "
                     "DELETE FROM life_probe RETURNING id; ROLLBACK;")
    else:
        command = ['sh', '-ec', 'export NEO4J_PASSWORD="${NEO4J_AUTH#*/}"; '
                   'exec cypher-shell -a bolt://localhost:7687 -u neo4j --format plain']
        statement = (f"CREATE (p:EldercallProbe {{id:'{marker}'}}) "
                     "WITH p, p.id AS proof DELETE p RETURN proof;")
    result = subprocess.run(COMPOSE + ["exec", "-T", service, *command], input=statement + "\n",
                            env=env, text=True, encoding="utf8", errors="replace",
                            capture_output=True, timeout=25)
    return result.returncode == 0 and marker in result.stdout


def main():
    print("正在检查 Docker 服务端…", flush=True)
    status = subprocess.run(["docker", "version", "--format", "{{.Server.Version}}"], timeout=25)
    if status.returncode:
        print("当前窗口无法访问引擎，未启动容器。请在打开 Docker Desktop 的 Windows 账户下执行。")
        return 1
    env = {**os.environ, **credentials(create=True)}
    print("正在启动本机 PostgreSQL (15432) 和 Neo4j (57687)，优先复用已有镜像与数据卷。", flush=True)
    if subprocess.run(COMPOSE + ["up", "-d"], env=env).returncode:
        return 1
    for service in ("postgres", "neo4j"):
        deadline = time.monotonic() + 150
        while True:
            try:
                if probe(service, env):
                    print(f"{service} 容器内认证、写入、读取和删除已通过。", flush=True)
                    break
            except subprocess.TimeoutExpired:
                pass
            if time.monotonic() >= deadline:
                print(f"{service} 自检超时，请在 Docker Desktop 检查 eldercall-memory 服务状态和凭据。")
                return 1
            time.sleep(3)
    print("两库自检完成。未读取居民档案，尚未启动 Graphiti 或模型同步。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        sys.exit(f"自检中断（{type(error).__name__}），请检查 Docker、用户凭据和项目依赖。")
