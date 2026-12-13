import json
from pathlib import Path

import pytest

from concuragent.context.compact import build
from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.frame import Frame
from concuragent.contracts.run import RunError
from concuragent.memory.facts import project_id, recall, remember
from concuragent.storage.db import database


async def test_scoped_memory_and_invalidation(tmp_path: Path) -> None:
    file = tmp_path / "x.py"
    file.write_bytes(b"initial")
    async with database(tmp_path / "state") as db:
        await remember(db, tmp_path, "x.py", "note token=private")
        notes = await recall(db, project_id(tmp_path), tmp_path)
        assert "private" not in notes[0] and "note" in notes[0]
        assert not await recall(db, "other", tmp_path)
        file.write_bytes(b"new")
        assert not await recall(db, project_id(tmp_path), tmp_path)


def test_compact_omits_prior_but_preserves_goal(tmp_path: Path) -> None:
    spec = AgentSpec(prompt="check source", model="demo", goal="repair")
    frame = Frame(snapshot="s", origin="s", prior=["x" * 20000], notes=["prior guess"])
    packet = build(spec, frame, tmp_path, 6000)
    assert b"check source" in packet and b"prior guess" not in packet
    with pytest.raises(RunError, match="token_limit"):
        build(spec, frame, tmp_path, 10)
    frame.role = "review"
    packet = build(spec, frame, tmp_path, 6000)
    assert [t["name"] for t in json.loads(packet)["tools"]] == ["read"]
    assert b"prior guess" not in packet
