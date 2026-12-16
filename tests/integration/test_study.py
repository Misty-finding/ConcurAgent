import json

import pytest

from concuragent.contracts.plan import Study
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.business import source
from concuragent.domains.concurrency.study import catalog
from concuragent.memory.facts import project_id, recall, remember
from concuragent.storage.artifacts import digest, put
from concuragent.storage.db import database
from concuragent.workspace.copy import materialize

RUN = "a" * 32


@pytest.fixture
def market(tmp_path):
    work = tmp_path / "work"
    for path, body in [
        (source.ENTRY, "if (k==null) return; service.lockMarketPayOrder(k);"),
        (source.LOCK, "repository.lockOutTradeNo(k); repository.lockMarketPayOrder(k);"),
        (source.REPO, "dao.updateAddLockCount(k);"),
    ]:
        p = work / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(
            (
                "class "
                + p.stem
                + " { Object dao; void lockMarketPayOrder(String k) { /* 🐚 */ "
                + body
                + " } }\r\n"
            ).encode()
        )
    xml = work / source.XML
    xml.parent.mkdir(parents=True)
    xml.write_text(
        '<mapper><update id="updateAddLockCount">update x set lock_count=1</update></mapper>'
    )
    return tmp_path, materialize(work)


def test_restart_semantics_and_scope(market):
    folder, snapshot = market
    manifest = catalog.index(folder, RUN, snapshot)
    assert manifest == catalog.index(folder, RUN, snapshot)
    page = catalog.lookup(folder, RUN, json.loads(json.dumps(manifest)), "site_id")
    sites = page["rows"]
    assert len(sites) == len(set(s["site_id"] for s in sites)) >= 6
    lock = next(s for s in sites if s["purpose"] == "lock")
    data = (folder / "work" / source.LOCK).read_bytes()
    assert data[lock["start"] : lock["end"]] == b"repository.lockOutTradeNo(k);"
    assert lock["range"][1] == data.decode().index("repository") + 1
    assert lock["source_sha256"] == digest(data)
    assert page["structure"]["edges"][-1]["to"] == "updateAddLockCount"
    assert catalog.lookup(folder, RUN, manifest, "site_id", 2)["rows"] == sites[1:]
    for forged in [dict(manifest, run_id="b" * 32), dict(manifest, snapshot="0" * 64)]:
        with pytest.raises(RunError):
            catalog.lookup(folder, RUN, forged, "")
    with pytest.raises(RunError):
        catalog.freeze(folder, "../bad", "x")
    (folder / "study/probe-catalog.jsonl").write_bytes(b"")
    with pytest.raises(RunError):
        catalog.lookup(folder, RUN, manifest, "")


def test_overloaded_or_stale(market):
    folder, snapshot = market
    p = folder / "work" / source.LOCK
    p.write_bytes(p.read_bytes().rstrip()[:-1] + b"void lockMarketPayOrder() {} }")
    with pytest.raises(RunError, match="stale_workspace"):
        catalog.index(folder, RUN, snapshot)
    with pytest.raises(RunError, match="ambiguous_entry"):
        catalog.index(folder, RUN, materialize(folder / "work"))


def test_scoped_queries(market):
    folder, snapshot = market
    manifest = catalog.index(folder, folder.name, snapshot)
    ref = put(folder / "objects", catalog.encode(manifest))
    for view in ("sites", "symbol", "mapper", "memory", "hypothesis", "synchronization"):
        page = json.loads(catalog.query(folder, ref, snapshot, Study(view=view)))
        assert page["total"] and len(page["rows"]) <= 5
    with pytest.raises(RunError, match="study_drift"):
        catalog.query(folder, ref, "x", Study(view="sites"))


async def test_conflicts_are_not_silently_replaced(tmp_path):
    (tmp_path / "x.py").write_text("x=3")
    async with database(tmp_path / "db") as db:
        for note in ("one", "other"):
            await remember(db, tmp_path, "x.py", note)
        assert not await recall(db, project_id(tmp_path), tmp_path)
        assert len(await db.execute_fetchall("select * from fact_versions")) == 2
