"""在原作业下验证受信直接线程夹具；每次独立进程、独立目录。"""

import base64
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest, publish, put

from ..backend import command, jdk
from ..contracts import Capture
from ..study.catalog import Json, encode
from . import analysis, tools, trace
from .trace import require


def seal(out: Path, objects: Path, *, preserve_invalid: bool = False) -> dict[str, str]:
    refs = {}
    for name in trace.FILES:
        p = out / name
        if p.is_file() and not p.is_symlink() and p.stat().st_size <= 4 * 1024**2:
            raw = p.read_bytes()
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                if not preserve_invalid:
                    raise
                text = "invalid-utf8/base64:" + base64.b64encode(raw).decode("ascii")
            refs[name] = put(objects, text)
    return refs


def experiment(job: Path, config: Capture, contract: str, check: Callable[[], None]) -> str:
    folder = job.parent.parent
    run = folder.name
    objects = folder / "objects"
    marker = job / "threads.started"
    saved = job / "threads.json"
    done = job / "threads.done"
    if marker.exists():
        if (
            not saved.exists()
            or marker.read_text("ascii") != contract
            or not done.is_file()
            or done.read_text("ascii") != contract
        ):
            raise RunError("unknown_attempt")
        ref = saved.read_text("ascii")
        analysis.inspect(objects, ref, config, run, job.name, contract)
        return ref
    if saved.exists() or done.exists():
        raise RunError("unknown_attempt")
    source = tools.SOURCE.read_bytes()
    require(put(objects, source.decode()) == config.fixture, "source_changed")
    publish(marker, contract.encode())
    trials: list[Json] = []
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        (base / "ThreadCase.java").write_bytes(source)
        command(
            [
                jdk("javac"),
                "-proc:none",
                "-encoding",
                "UTF-8",
                "--release",
                "17",
                "-g",
                "-d",
                tmp,
                "ThreadCase.java",
            ],
            base,
        )
        code = (base / "sample/ThreadCase.class").read_bytes()
        for case in tools.CASES:
            check()
            d = base / case
            attempt = analysis.identity(run, job.name, case)
            (d / "sample").mkdir(parents=True)
            (d / "sample/ThreadCase.class").write_bytes(code)
            args = ["-cp", "/in", "sample.ThreadCase", case]
            before = time.monotonic()
            control = tools.isolated(d, config.image, attempt, args)
            overhead = time.monotonic()
            out = tools.install(d, config, attempt, "sample/ThreadCase", case)
            actual = tools.isolated(
                d,
                config.image,
                attempt,
                ["-javaagent:/in/agent.jar=/in/agent.properties", *args],
                capture=True,
            )
            after = time.monotonic()
            require(control.strip() in ("1", "2") and actual.strip() in ("1", "2"))
            trial: Json = dict(
                case=case,
                attempt=attempt,
                control=int(control),
                actual=int(actual),
                off_ms=int((overhead - before) * 1000),
                on_ms=int((after - overhead) * 1000),
                files=seal(out, objects),
                engines={},
            )
            check()
            result = analysis.evaluate(objects, config, trial, source.decode(), digest(code), d)
            trial["review_ref"] = put(objects, encode(result))
            publish(job / "trace" / case / "trial.json", encode(trial).encode())
            trials.append(trial)
    batch = dict(
        schema_version=1,
        run_id=run,
        job_id=job.name,
        contract_hash=contract,
        config=config.model_dump(),
        class_sha=digest(code),
        trials=trials,
    )
    ref = put(objects, encode(batch))
    publish(saved, ref.encode())
    publish(done, contract.encode())
    return ref
