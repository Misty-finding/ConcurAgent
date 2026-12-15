from pathlib import Path

import pytest

from concuragent.contracts.agent import AgentSpec
from concuragent.domains.concurrency.demo import provider
from concuragent.reports.experiment import markdown, report
from concuragent.reports.session import query
from concuragent.runtime.session import execute
from concuragent.runtime.start import start_agent
from concuragent.workspace.copy import materialize

ROOT = Path(__file__).parents[2] / "examples/counter"


@pytest.mark.jvm
async def test_end_to_end(tmp_path):
    before = materialize(ROOT)
    spec = AgentSpec(
        prompt="test and fix",
        model="demo",
        endpoint="https://offline.invalid",
        counter="local",
        goal="repair",
        review=True,
    )
    key = await start_agent(
        tmp_path, ROOT, spec, tokens=40000, turns=8, allow_edit=True, allow_test=True
    )
    await execute(tmp_path, key, provider=provider())
    result = await query(tmp_path, key)
    assert result["status"] == "completed", result
    assert result["verification"] == "verified" and result["review"].startswith("PASS")
    assert materialize(ROOT) == before != result["revision"]
    assert [r["tool"] for r in result["receipts"]] == ["read", "experiment", "edit", "experiment"]
    first, last = result["receipts"][1::2]
    assert first["exit_code"] == 1 and last["exit_code"] == 0
    assert first["suite"] == last["suite"] and first["job_id"] != last["job_id"]
    assert len(result["calls"]) == 6
    legacy = await report(tmp_path, key)
    assert "findings" not in legacy and "schema_version" not in legacy
    assert [e["outcome"] for e in legacy["experiments"]] == ["violated", "passed"]
    assert "+    public synchronized" in legacy["patch"] and "controlled" in markdown(legacy)
