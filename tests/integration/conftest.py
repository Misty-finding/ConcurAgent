"""Synthetic collector and compiler outputs; no Java, containers, or model service."""

import json
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.intake import registry, runner
from concuragent.domains.concurrency.intake.evidence import Toolchain
from concuragent.storage.artifacts import digest

CHAIN = Toolchain(schema_version=1, image="sha256:" + "d" * 64, agent="a" * 64, engine="e" * 64)
REPO = Path(__file__).resolve().parents[2]


def _class_blob(owner: str, name: str) -> bytes:
    # Class header and field table. Intentional stub: only the Python protocol is exercised.
    def utf(s: str) -> bytes:
        return b"\x01" + struct.pack(">H", len(s)) + s.encode("ascii")

    return (
        bytes.fromhex("CAFEBABE0000003D0005")
        + utf(owner)
        + b"\x07\x00\x01"
        + utf(name)
        + utf("I")
        + struct.pack(">9H", 1, 2, 0, 0, 1, 0, 3, 4, 0)
    )


@dataclass
class LocalTools:
    mode: str = "plain"
    calls: list[str] = field(default_factory=list)
    source: str = ""
    code: bytes = b""

    def compile(self, stage, source, module, chain, owner):
        self.calls.append("javac")
        self.source = source.decode()
        self.code = _class_blob(
            module.main_class.replace(".", "/"),
            "value" if module.source == "ThreadCase.java" else "points",
        )
        return self.code

    def install(self, stage, config, attempt, includes, limit):
        out = stage / "trace"
        out.mkdir()
        return out

    def run(self, stage, image, attempt, args, *, capture: bool):
        self.calls.append("capture" if capture else "control")
        if not capture:
            return ""
        if self.mode == "capture_interrupted":
            raise RunError("process_limit")
        main = args[-2]
        names = main.split(".")
        name = "value" if names[-1] == "ThreadCase" else "points"
        update = "increment" if name == "value" else "recordPoint"
        lines = self.source.splitlines()
        locs: dict[str, str] = {}
        num: dict[int, int] = {}
        observed: list[dict[str, Any]] = []

        def line(fragment: str) -> int:
            return next(i for i, s in enumerate(lines, 1) if fragment in s)

        def add(event, tid, obj, method, source_line, target=0, variable=""):
            index = len(observed) + 1
            num[tid] = num.get(tid, 0) + 1
            row = dict(
                event=event,
                thread_id=tid,
                object_id=obj,
                sequence=index,
                thread_sequence=num[tid],
                location=index,
                target_thread=target,
                variable=variable,
            )
            observed.append(row)
            locs[str(index)] = f"{main}#{method}@{names[-1]}.java:{source_line}"

        forks = [i for i, s in enumerate(lines, 1) if re.search(r"^\s*\w+\.start\(\)", s)]
        var = f"{main}.{name}:I"
        serial = args[-1] == "c17"
        guarded = args[-1] in ("monitor", "c63") and self.mode != "missing_monitor"
        guard = "guarded" if name == "value" else "recordTogether"
        if not serial:
            add("FORK", 1, 10, "main", forks[-2], 2)
            add("FORK", 1, 11, "main", forks[-1], 3)
        for tid in ([1, 1] if serial else [2, 3]):
            obj = tid if args[-1] == "c81" else 1
            if guarded:
                add("ACQUIRE", tid, obj, guard, line("synchronized (this)"))
            add(
                "READ",
                tid,
                obj,
                update,
                line("int previous = value" if name == "value" else "int prior = points"),
                variable=var,
            )
            add(
                "WRITE",
                tid,
                obj,
                update,
                line("value = previous" if name == "value" else "points = prior"),
                variable=var,
            )
            if guarded:
                add("RELEASE", tid, obj, guard, line("synchronized (this)"))
        if not serial:
            add("JOIN", 1, 10, "joinWrapper", line("worker.join()"), 2, "thread")
            add("JOIN", 1, 11, "joinWrapper", line("worker.join()"), 3, "thread")
        if self.mode == "unsupported_event":
            observed[-1]["event"] = "ATOMIC_READ"
        raw = "".join(json.dumps(event) + "\n" for event in observed)
        header = dict(
            attempt=attempt,
            schema_version=1,
            pid=100,
            model="jvm_scoped_v1",
            complete=self.mode != "truncated",
            gaps=[],
            dropped=0,
            max_events=4096,
            events=len(observed),
            bytes=len(raw.encode()),
        )
        transform = [
            dict(
                before=digest(self.code),
                after="f" * 64,
                loader=2,
                **{"class": main.replace(".", "/") if self.mode != "class" else "Wrong"},
            )
        ]
        out = stage / "trace"
        for filename, value in [
            ("jvm-collector.json", json.dumps(header)),
            ("transform.json", json.dumps(transform)),
            ("jvm-locations.json", json.dumps(locs)),
            ("jvm-events.jsonl", raw),
        ]:
            if filename != "jvm-events.jsonl" or self.mode != "missing":
                (out / filename).write_bytes(
                    b"\xff\xfe"
                    if filename == "jvm-events.jsonl" and self.mode == "encoding"
                    else value.encode()
                )
        return "2"

    def analyze(self, stage, capture, attempt, projection, algorithm="HB"):
        self.calls.append(algorithm)
        if self.mode == "engine_missing":
            raise RunError("engine_unavailable")
        if self.mode == "engine_invalid":
            return "interrupted analysis"
        lines = projection.splitlines()
        races = (
            [
                f"Race detected at event {i} : {s}"
                for i, s in enumerate(lines, 1)
                if "|w(V1)" in s and s.startswith("T3|")
            ]
            if "|acq(" not in projection and self.mode != "engine_disagrees"
            else []
        )
        return "\n".join(
            [
                *races,
                "Analysis complete",
                f"Number of 'racy' events found = {len(races)}",
                f"Number of 'racy' lines found = {len(races)}",
                "Time for analysis = 1 milliseconds",
            ]
        )


@pytest.fixture
def local_tools(monkeypatch):
    tools = LocalTools()
    monkeypatch.setattr(registry, "current_toolchain", lambda: CHAIN)
    monkeypatch.setattr(runner, "compile_sample", tools.compile)
    monkeypatch.setattr(runner.tools, "install_profile", tools.install)
    monkeypatch.setattr(runner.tools, "isolated", tools.run)
    monkeypatch.setattr(runner.tools, "analyze", tools.analyze)
    monkeypatch.setattr(
        runner,
        "cleanup_stage",
        lambda stage, owner: (
            "failed"
            if (
                tools.mode == "cleanup"
                or (tools.mode == "engine_cleanup" and stage.name.startswith("concur-intake-"))
            )
            else "done"
        ),
    )
    return tools


@pytest.fixture
def repo():
    return REPO
