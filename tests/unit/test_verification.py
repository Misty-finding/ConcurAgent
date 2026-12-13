import json

import pytest

from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import Receipt
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency import backend, build
from concuragent.domains.concurrency.assertions import evaluate, qualify, schedule
from concuragent.domains.concurrency.contracts import Scenario
from concuragent.domains.concurrency.plugin import assess


def test_missing_events_and_wrong_controls_are_not_clean_runs():
    spec = Scenario(driver_hash="v1", toolchain="jdk")

    def make(mode, seed):
        raw = json.dumps(
            dict(
                mode=mode,
                seed=seed,
                initial=0,
                threads=1 if mode == "serial" else 8,
                completed=24,
                hits=24,
                actual=24,
            )
        ).encode()
        return qualify(spec, raw, mode, seed, "a", 1)

    data = [make(*s) for s in schedule(spec)]
    for group, error in [
        (data[:-1], "missing_trials"),
        ([data[0].model_copy(update={"verdict": "violated"}), *data[1:]], "failed_control"),
        ([*data[:-1], data[-1].model_copy(update={"verdict": "invalid"})], "invalid_observation"),
    ]:
        with pytest.raises(RunError, match=error):
            evaluate(spec, group)
    with pytest.raises(RunError, match="invalid_trial_output"):
        qualify(spec, b"{}", "plain", 0, "a", 0)


def test_evidence_must_be_for_same_contract_and_patched_snapshot():
    f = Frame(origin="a", snapshot="b")
    assert assess(f) == "invalid_experiment"
    observation = Receipt(
        turn=1,
        tool="experiment",
        before="a",
        after="a",
        ref="log",
        preview="",
        exit_code=0,
        tests_run=6,
        suite="trusted",
    )
    f.history = [observation]
    assert assess(f) == "not_reproduced"
    f.history = [observation.model_copy(update={"exit_code": 1})]
    assert assess(f) == "retest"
    f.history.append(
        observation.model_copy(
            update={"before": "b", "after": "b", "passed": True, "suite": "different"}
        )
    )
    assert assess(f) == "counter_regression_failed"


def test_docker_pins_identity_and_removes_only_owned_container(tmp_path, monkeypatch):
    calls = []

    def run(args, cwd, timeout=20):
        calls.append(args)
        if "image" in args:
            return b"sha256:" + b"0" * 64
        if "run" in args:
            raise RunError("process_limit")
        return b"owned"

    monkeypatch.setattr(build, "command", run)
    monkeypatch.setattr(backend, "command", run)
    spec = build.profile("docker")
    with pytest.raises(RunError, match="process_limit"):
        backend.java(tmp_path, spec.image, "test", "java", "-version")
    assert "--network=none" in calls[1] and spec.image in calls[1]
    assert calls[2][-1] == "label=concuragent.attempt=test"
    assert calls[-1] == ["docker", "rm", "-f", "owned"]
