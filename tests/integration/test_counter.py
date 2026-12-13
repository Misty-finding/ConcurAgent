"""固定驱动与真实 JVM 对照。"""

from pathlib import Path

import pytest

from concuragent.domains.concurrency.build import profile
from concuragent.domains.concurrency.experiments import experiment
from concuragent.storage.artifacts import digest
from concuragent.workspace.copy import materialize

ROOT = Path(__file__).resolve().parents[2] / "examples/counter"


@pytest.mark.parametrize(
    "backend",
    [
        pytest.param("local", marks=pytest.mark.jvm),
        pytest.param("docker", marks=pytest.mark.docker),
    ],
)
def test_counter_pair(tmp_path, backend):
    spec = profile(backend)
    identity = digest(spec.model_dump_json().encode())
    source = tmp_path / "work"
    materialize(ROOT, source)
    for name in ("buggy", "fixed"):
        if name == "fixed":
            file = source / "CounterService.java"
            file.write_text(
                file.read_text().replace("void increment", "synchronized void increment")
            )
        folder = tmp_path / name
        folder.mkdir()
        result = experiment(
            source, folder, spec, materialize(source), identity, print, lambda: False
        )
        assert result.outcome == ("violated" if name == "buggy" else "passed"), result
        print(name, result.jar_hash, [(t.mode, t.seed, t.actual) for t in result.trials])
        assert result.cleanup and all(t.completed == 24 for t in result.trials)
        recovered = experiment(
            source, folder, spec, materialize(source), identity, print, lambda: False
        )
        assert recovered.cache_hit and recovered.trials == result.trials


@pytest.mark.jvm
def test_invalid_inputs_and_unconfirmed_attempts(tmp_path):
    spec = profile("local")
    sha = digest(spec.model_dump_json().encode())
    source = tmp_path / "work"
    snapshot = materialize(ROOT, source)

    def run(name, identity=sha, cancel=False):
        job = tmp_path / name
        job.mkdir(exist_ok=True)
        return experiment(source, job, spec, materialize(source), identity, print, lambda: cancel)

    assert run("cancel", cancel=True).outcome == "cancelled"
    assert run("wrong", "bad").reason == "contract_changed"
    stale = tmp_path / "stale"
    stale.mkdir()
    (stale / "serial-0.started").touch()
    assert run("stale").outcome == "unknown"
    file = source / "CounterService.java"
    file.write_text("invalid")
    assert run("broken").reason == "build_failed"
    assert materialize(ROOT) == snapshot
