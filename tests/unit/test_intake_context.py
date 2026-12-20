import json
from pathlib import Path

import pytest

from concuragent.context.compact import build
from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import Receipt
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.intake import registry, views
from concuragent.domains.concurrency.intake.contracts import ModuleSpec
from concuragent.storage.artifacts import put

REPO = Path(__file__).resolve().parents[2]


def test_only_current_sources_and_entries_in_short_context(tmp_path):
    folder = tmp_path / ("1" * 32)
    ref = registry.REGISTRY["scorebook"][2]
    module, scope = registry.prepare(REPO, folder, ref, True)
    spec = AgentSpec(
        intake=ref,
        prompt="Look for shared instance writes",
        model="fixed",
        max_output=64,
        intake_plan_only=True,
    )
    frame = Frame(
        origin=module.snapshot,
        snapshot=module.snapshot,
        intake_scope=scope,
        files=[module.source],
        notes=["leaked answer"],
        prior=["leaked truth"],
    )
    obj = folder / "objects"
    source = views.current_source(folder, module).splitlines()
    for i, (start, end) in enumerate([(1, 13), (26, 31)], 1):
        raw = "\n".join(source[start - 1 : end])
        frame.history.append(
            Receipt(
                turn=i,
                tool="read",
                before=module.snapshot,
                after=module.snapshot,
                path=module.source,
                start=start,
                end=end,
                ref=put(obj, raw),
                preview=raw[:300],
            )
        )
    frame.last_call = '{"tool":"read","path":"ScoreBook.java","start":26,"end":31}'
    frame.last_call_id = "native_2"
    packet = json.loads(build(spec, frame, folder, 8000))
    state = json.loads(packet["input"][0]["content"][0]["text"])
    assert [e["entry_id"] for e in state["intake"]["entries"]] == ["e1", "e2", "e3", "e4"]
    assert [w["start"] for w in state["intake"]["windows"]] == [1, 26]
    assert packet["input"][-1]["call_id"] == "native_2"
    for unavailable in (
        "leaked answer",
        "leaked truth",
        "CounterService",
        "case_key",
        "toolchain_ref",
        "expected",
        "plan_ref",
        "lock_market_pay_order",
    ):
        assert unavailable not in json.dumps(packet)
    with pytest.raises(RunError, match="token_limit"):
        build(spec, frame, folder, 512)


def test_unmapped_entries_have_explicit_gap():
    module = ModuleSpec.model_validate_json(
        (REPO / "tests/fixtures/intake/scorebook.json").read_bytes()
    )
    assert {e["missing"] for e in views.entry_view(module, {})} == {"source_missing"}
    assert {
        e["missing"] for e in views.entry_view(module, {module.source: "class ScoreBook {}"})
    } == {"unmapped_entry_branch"}
