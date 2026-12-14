"""One-way, opt-in projection. Run separately from the voice server."""
import argparse
import asyncio
import hashlib
import logging
import os
import sys
from datetime import datetime, time, timezone

from .config import chat_endpoint, home, settings
from .coordination import Coordination
from .life import ZONE, active, date_value, history
from .store import Store


def reference(row):
    try:
        day = date_value(row["happened"])
    except ValueError:
        return datetime.fromtimestamp(row["captured"], ZONE)
    return datetime.combine(day, time.min, ZONE)


def pending(store, rebuild=False):
    today = datetime.now(ZONE).date().isoformat()
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        last = db.execute("SELECT value FROM meta WHERE key='life_index_day'").fetchone()
        if rebuild or not last or last[0] != today:
            db.execute("""INSERT OR REPLACE INTO life_dirty
                SELECT member_id,hex(randomblob(16)) FROM (
                    SELECT DISTINCT m.member_id FROM memories m JOIN life_index_consent c ON c.memory_id=m.id
                    WHERE m.member_id IS NOT NULL)""")
            db.execute("INSERT OR REPLACE INTO meta VALUES('life_index_day',?)", (today,))
        return list(db.execute("SELECT * FROM life_dirty"))


async def project(store, member_id, generation, backend):
    with store.db() as db:
        scope = db.execute("SELECT value FROM meta WHERE key='life_scope'").fetchone()[0]
    group = "life_" + hashlib.sha256((scope + "/" + member_id).encode()).hexdigest()
    rows = [r for r in history(store, member_id) if r["index_consent"] and active(r)]
    rows.sort(key=reference)
    hints = await backend.replace(group, rows)
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("DELETE FROM life_dirty WHERE member_id=? AND generation=?",
                          (member_id, generation)).rowcount:
            return False
        for row in rows:
            db.execute("DELETE FROM life_suggestions WHERE memory_id=?", (row["id"],))
            for name in hints.get(row["id"], []):
                if isinstance(name, str) and 1 < len(name) <= 48 and name in row["text"]:
                    db.execute("INSERT OR IGNORE INTO life_suggestions VALUES(?,?)", (row["id"], name))
    return True


class Projection:
    def __init__(self, pg, graph):
        self.pg, self.graph = pg, graph

    async def replace(self, group, rows):
        from graphiti_core.nodes import EpisodeType
        from graphiti_core.utils.maintenance.graph_data_operations import clear_data

        assert group.startswith("life_") and len(group) == 69
        await clear_data(self.graph.driver, group_ids=[group])
        self.pg.execute("DELETE FROM life_evidence WHERE scope=%s", (group,))
        hints = {}
        for row in rows:
            result = await self.graph.add_episode(
                name=row["id"], episode_body=row["text"], source=EpisodeType.text,
                source_description=row["origin"] + " / " + (row["happened"] or "发生时间未详"),
                reference_time=reference(row).astimezone(timezone.utc), group_id=group)
            hints[row["id"]] = [n.name for n in result.nodes][:5]
            self.pg.execute("""INSERT INTO life_evidence
                (scope,memory_id,revision,episode_id,occurred,category) VALUES(%s,%s,%s,%s,%s,%s)""",
                (group, row["id"], row["version"], result.episode.uuid, row["happened"], row["category"]))
        return hints


async def run(args):
    if not os.environ.get("BUTLER_HOME"):
        os.environ["BUTLER_HOME"] = str(home(create=False) / "shared-test")
    if not (home(create=False) / "community.sqlite3").is_file():
        raise ValueError("missing database")
    os.environ["GRAPHITI_TELEMETRY_ENABLED"] = "false"
    logging.disable(logging.CRITICAL)
    import httpx
    import psycopg
    from openai import AsyncOpenAI
    from graphiti_core import Graphiti
    from graphiti_core.cross_encoder.openai_reranker_client import OpenAIRerankerClient
    from graphiti_core.embedder.openai import OpenAIEmbedder, OpenAIEmbedderConfig
    from graphiti_core.llm_client.config import LLMConfig
    from graphiti_core.llm_client.openai_generic_client import OpenAIGenericClient

    from .memory_docker import credentials
    config = settings()
    env = {"LIFE_AI_URL": config.get("life_llm_url", ""),
           "LIFE_MODEL": config.get("life_llm_model", ""),
           "LIFE_EMBED_MODEL": config.get("life_embedding_model", ""),
           "LIFE_EMBED_DIM": config.get("life_embedding_dim", 0),
           **os.environ, **credentials()}
    if not env["LIFE_MODEL"] or not env["LIFE_EMBED_MODEL"] or int(env["LIFE_EMBED_DIM"]) < 1:
        raise ValueError("missing local model settings")
    endpoint, local = chat_endpoint(env["LIFE_AI_URL"])
    if not local:
        raise ValueError("only loopback endpoints allowed")
    url = endpoint.removesuffix("chat/completions")
    llm = LLMConfig(model=env["LIFE_MODEL"], small_model=env["LIFE_MODEL"], base_url=url, api_key="local")
    emb = OpenAIEmbedderConfig(embedding_model=env["LIFE_EMBED_MODEL"],
                               embedding_dim=int(env["LIFE_EMBED_DIM"]), base_url=url, api_key="local")
    with psycopg.connect(host="127.0.0.1", port=15432, dbname="life", user="life",
                         password=env["LIFE_PG_PASSWORD"], autocommit=True, connect_timeout=4) as pg:
        if not pg.execute("SELECT pg_try_advisory_lock(7910401)").fetchone()[0]:
            raise RuntimeError("worker already active")
        pg.execute("""CREATE TABLE IF NOT EXISTS life_evidence(
            scope text NOT NULL, memory_id text NOT NULL, revision int NOT NULL,
            episode_id text NOT NULL, occurred text NOT NULL, category text NOT NULL,
            PRIMARY KEY(scope,memory_id))""")
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=90) as http:
            client = AsyncOpenAI(api_key="local", base_url=url, http_client=http, max_retries=0)
            graph = Graphiti("bolt://127.0.0.1:57687", "neo4j", env["LIFE_NEO_PASSWORD"],
                             llm_client=OpenAIGenericClient(config=llm, client=client),
                             embedder=OpenAIEmbedder(config=emb, client=client),
                             cross_encoder=OpenAIRerankerClient(config=llm, client=client),
                             store_raw_episode_content=False)
            try:
                await graph.build_indices_and_constraints()
                backend = Projection(pg, graph)
                root = Store()
                while True:
                    count = failures = 0
                    for store in Coordination(root).stores.values():
                        for member, generation in pending(store, args.rebuild):
                            try:
                                if await project(store, member, generation, backend):
                                    count += 1
                                else:
                                    failures += 1
                            except Exception:
                                failures += 1
                    if count or failures or not args.watch:
                        print(f"已同步 {count} 人，待重试 {failures} 人", flush=True)
                    if not args.watch:
                        return int(bool(failures))
                    args.rebuild = False
                    await asyncio.sleep(30)
            finally:
                await graph.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--rebuild", action="store_true")
    try:
        sys.exit(asyncio.run(run(parser.parse_args())))
    except Exception as exc:
        sys.exit(f"同步未启动或中断（{type(exc).__name__}）。请检查依赖、数据目录、本机服务及环境变量。")
