import pytest
from fastapi.testclient import TestClient

from community_butler import life
from community_butler.coordination import Coordination
from community_butler.dialogue import Dialogue
from community_butler.life_ui import parse_sheet
from community_butler.server import create_app
from community_butler.store import Store


@pytest.fixture
def setup(tmp_path):
    store = Store(tmp_path / "trial.db")
    coord = Coordination(store)
    other = coord.add_community("乙")["id"]
    house = store.create_device("屋", "楼")["device_id"]
    a, b = [store.create_member("同名", household_id=house) for _ in range(2)]
    tokens = [coord.issue(role, cid, role)["token"] for role, cid in
              (("community", "default"), ("community", other), ("care", "default"), ("operations", "default"))]
    client = TestClient(create_app(store, object(), config={"llm_url": ""}))
    auth = [{"Authorization": "Bearer " + token} for token in tokens]
    client.headers.update(auth[0])
    return store, client, auth, a, b


def test_life_scopes_and_correction(setup):
    store, client, auth, a, b = setup
    row = dict(member_id=a["id"], text="以前在嘉定教书", place="嘉定", person="小王", visibility="staff")
    endpoint = "/admin/life/" + a["id"]
    url = "/admin/life/import"
    payload = {"rows": [row, row]}
    assert client.post(url, json=payload).json()["count"] == 1
    assert store.memories() == []
    payload["preview"] = False
    for header in auth[2:]:
        assert client.post(url, json=payload, headers=header).status_code == 403
        assert client.get(endpoint, headers=header).status_code == 403
    assert client.get(endpoint, headers=auth[1]).status_code == 404
    assert client.post(url, json=payload, headers=auth[1]).status_code == 409
    for invalid in (dict(row, member_id="missing"), dict(row, until_date="2026-02-30")):
        assert client.post(url, json={"rows": [row, invalid], "preview": False}).status_code == 409
        assert not store.memories()
    assert client.post(url, json=payload).json()["skipped"] == 1
    assert client.post(url, json=payload).json()["count"] == 0
    entry, = client.get(endpoint, params={"q": "小王"}).json()["rows"]
    assert entry["links"] == {"人物": "小王", "地点": "嘉定"}
    assert not life.personal_recall(store, a["id"], "职业")
    mid = entry["id"]
    path = "/admin/life/" + mid
    row["visibility"] = "self"
    update = dict(row=row, version=1, confirmed=True)
    assert client.put(path, json=dict(update, row=dict(row, member_id=b["id"]))).status_code == 409
    assert client.put(path, json=update).status_code == 200
    assert client.put(path, json=update).status_code == 409
    dialog = Dialogue(store, {"llm_url": ""})
    for person, alone, expected in [(a, True, True), (a, False, False), (b, True, False), (None, True, False)]:
        assert ("嘉定" in dialog.answer(person, "我以前做什么工作？", alone)) == expected
    for version, change in enumerate(({"visibility": "staff"}, {"until_date": "2000-01-01"}), 2):
        assert client.put(path, json=dict(update, version=version, row=dict(row, **change))).status_code == 200
        assert not life.personal_recall(store, a["id"], "工作")
    delete = "/admin/memories/" + mid
    assert client.delete(delete + "?version=1").status_code == 409
    assert client.delete(delete + "?version=4").status_code == 200
    with store.db() as db:
        for table in ("life_revisions", "life_details", "life_links"):
            assert not db.execute(f"SELECT * FROM {table}").fetchall()


def test_batch_500_and_retry(setup):
    store, client, _, a, b = setup
    sheet = "居民编号\t内容\t来源\n" + "\n".join(
        f"{(a,b)[i%2]['id']}\t经历{i}\t档案资料" for i in range(500))
    rows = parse_sheet(sheet, a["id"])
    result = client.post("/admin/life/import", json=dict(rows=rows, preview=False)).json()
    assert result["count"] == 500
    assert len(life.history(store, b["id"])) == 250
    assert not life.personal_recall(store, a["id"], "经历")
    assert len(parse_sheet("早起\n喜欢散步", "a")) == 2
    assert parse_sheet('\ufeff居民编号,内容\nx,"甲,乙"', "a", True)[0]["text"] == "甲,乙"
    with pytest.raises(ValueError):
        parse_sheet("居民编号,内容\n,文字", "a", True)


def test_life_suggestions_never_remote(monkeypatch):
    import httpx
    def blocked(*a, **kw):
        pytest.fail("unexpected outbound request")
    monkeypatch.setattr(httpx, "Client", blocked)
    assert life.suggest_fields("爱听评弹", {"life_local_ai": True, "llm_url": "https://example.org"}) == {
        "category": "偏好", "method": "本机规则"}


def test_intake_from_empty_roster_and_projection(tmp_path):
    import asyncio
    from community_butler.life_sync import pending, project

    store = Store(tmp_path / "trial.db")
    rows = parse_sheet("建档编号,居民称呼,内容\nJD01,张阿姨,喜欢评弹\nJD01,张阿姨,去过嘉定\nJD02,张阿姨,", None, True)
    batch = life.Batch(rows=rows)
    assert store.import_life("tester", batch)["new_members"] == 2
    assert not store.members()
    batch.preview = False
    batch.confirmed = True
    with pytest.raises(ValueError):
        store.import_life("tester", batch)
    batch.confirmed = False
    assert store.import_life("tester", batch)["new_members"] == 2
    assert store.import_life("tester", batch)["count"] == 0
    assert len(store.members()) == 2
    batch.rows[0].resident_name = "错误称呼"
    with pytest.raises(ValueError):
        store.import_life("tester", batch)

    class Backend:
        async def replace(self, group, rows):
            assert group.startswith("life_")
            self.rows = rows
            return {row["id"]: ["评弹", "虚构"] for row in rows}

    first = store.members()[0]["id"]
    record = next(r for r in life.history(store, first) if r["text"] == "喜欢评弹")
    store.revise_life("tester", record["id"], life.Revision(
        row=life.Entry(member_id=first, text=record["text"], index_consent=True), version=1, confirmed=True))
    backend = Backend()
    member, version = pending(store)[0]
    assert asyncio.run(project(store, member, version, backend))
    row, = backend.rows
    assert row["text"] == "喜欢评弹"
    assert any(r["suggestions"] == ["评弹"] for r in life.history(store, member))
    store.delete_memory(row["id"], row["version"])
    assert not asyncio.run(project(store, member, version, backend))
    assert not backend.rows
    assert asyncio.run(project(store, *pending(store)[0], backend))
    assert not pending(store)


def test_local_model_constraints(monkeypatch):
    import httpx
    original = httpx.Client
    def respond(request):
        if request.url.path.endswith("embeddings"):
            return httpx.Response(200, json={"data": [{"index": i, "embedding": v}
                                   for i, v in enumerate([[1, 0], [1, 0], [0, 1]])]})
        return httpx.Response(200, json={"choices": [{"message": {"content":
            '{"category":"经历","person":"张三","place":"嘉定","visibility":"self"}'}}]})
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs))
    url = "http://127.0.0.1:8000/v1"
    assert life.suggest_fields("在嘉定工作", dict(life_local_ai=True, llm_url=url)) == {
        "category": "经历", "place": "嘉定", "method": "本机模型建议"}
    assert life.semantic_scores([dict(id="a", text="1"), dict(id="b", text="2")], "test",
                                dict(life_embedding_url=url, life_embedding_model="test")) == {"a": 0.45}


def test_worker_queue_and_local_settings(tmp_path, monkeypatch):
    from community_butler.life_worker import LifeWorker
    from community_butler.life_sync import pending, reference
    from community_butler.config import settings
    from datetime import timezone
    monkeypatch.setenv("BUTLER_HOME", str(tmp_path))
    assert not settings().get("life_graph_sync")
    worker = LifeWorker(tmp_path)
    store = Store()
    pending(store)
    assert not worker.pending()
    a = store.create_member("测试居民")
    store.import_life("tester", life.Batch(preview=False, rows=[
        {"member_id": a["id"], "text": "曾经教书", "happened": "2001-01-01"}]))
    assert worker.pending()
    row, = life.history(store, a["id"])
    assert reference(row).astimezone(timezone.utc).isoformat() == "2000-12-31T16:00:00+00:00"
