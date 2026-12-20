"""Versioned artifact envelopes for a paired intake job."""

import base64
import binascii
import io
import struct
from pathlib import Path
from typing import Annotated

from pydantic import Field

from concuragent.contracts.intake import Identifier, Version
from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest, get

from ..contracts import Capture, Contract
from ..jvm.analysis import identity
from ..study.catalog import Json
from .contracts import ModuleSpec, RunId, Scope, Sha
from .plan import load
from .receipts import AttemptReceipt, Cleanup, Mode


class Toolchain(Contract):
    schema_version: Version
    image: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    agent: Sha
    engine: Sha

    def capture(self, module: ModuleSpec) -> Capture:
        return Capture(
            target="threads",
            image=self.image,
            agent=self.agent,
            fixture=module.source_sha,
            engine=self.engine,
        )


class JobProfile(Contract):
    schema_version: Version
    scope: Scope
    plan_ref: Sha


class Build(Contract):
    schema_version: Version
    module_ref: Sha
    toolchain_ref: Sha
    source_ref: Sha
    class_ref: Sha
    class_sha: Sha


class RawAttempt(Contract):
    schema_version: Version
    job: JobProfile
    job_id: RunId
    attempt_id: RunId
    entry_id: Identifier
    case_key: Identifier
    mode: Mode
    build_ref: Sha
    stdout_ref: Sha | None
    trace_refs: dict[str, Sha]


class Engine(Contract):
    projection_ref: Sha
    map_ref: Sha
    stdout_ref: Sha | None
    reason: str
    cleanup: Cleanup


class Pair(Contract):
    schema_version: Version
    job: JobProfile
    job_id: RunId
    receipts: Annotated[tuple[AttemptReceipt, ...], Field(min_length=2, max_length=2)]
    engine: Engine | None


def attempt_id(profile: JobProfile, job_id: str, mode: Mode) -> str:
    return identity(profile.scope.run_id, job_id, profile.plan_ref + ":" + mode)


def _class_metadata(data: bytes) -> tuple[str, dict[str, int]]:
    """Read the Java 17 constant pool and field table from sealed class bytes."""
    stream = io.BytesIO(data)

    def read(length: int) -> bytes:
        raw = stream.read(length)
        if len(raw) != length:
            raise ValueError("short class file")
        return raw

    def u1() -> int:
        return int.from_bytes(read(1), "big")

    def u2() -> int:
        return int.from_bytes(read(2), "big")

    if read(4) != b"\xca\xfe\xba\xbe" or read(4) != b"\x00\x00\x00\x3d":
        raise ValueError("expected a Java 17 class file")
    pool: dict[int, str | int] = {}
    widths = {
        3: 4,
        4: 4,
        5: 8,
        6: 8,
        8: 2,
        9: 4,
        10: 4,
        11: 4,
        12: 4,
        15: 3,
        16: 2,
        17: 4,
        18: 4,
        19: 2,
        20: 2,
    }
    end = u2()
    i = 1
    while i < end:
        tag = u1()
        if tag == 1:
            # Field, descriptor and owner names in this profile are ASCII. Other
            # constant-pool strings may use Java's modified UTF-8 encoding.
            pool[i] = read(u2()).decode("utf-8", errors="replace")
        elif tag == 7:
            pool[i] = u2()
        else:
            read(widths[tag])
            if tag in (5, 6):
                i += 1
        i += 1

    def text(index: int) -> str:
        value = pool[index]
        if not isinstance(value, str):
            raise ValueError("invalid constant reference")
        return value

    u2()
    owner_index = pool[u2()]
    if not isinstance(owner_index, int):
        raise ValueError("invalid class entry")
    owner = text(owner_index)
    u2()
    if u2() != 0:
        raise ValueError("unsupported interfaces")
    fields = {}
    for _ in range(u2()):
        flags, name, descriptor = u2(), text(u2()), text(u2())
        fields[name + ":" + descriptor] = flags
        for _ in range(u2()):
            u2()
            read(struct.unpack(">I", read(4))[0])
    return owner, fields


def checked_build(
    objects: Path,
    ref: str,
    module: ModuleSpec,
    module_ref: str,
    scope: Scope,
    field: str,
) -> tuple[Build, str, dict[str, int]]:
    build = load(objects, ref, Build)
    if (build.module_ref, build.toolchain_ref, build.source_ref) != (
        module_ref,
        scope.toolchain_ref,
        module.source_sha,
    ):
        raise RunError("build_mismatch")
    source = get(objects, build.source_ref)
    try:
        code = base64.b64decode(get(objects, build.class_ref), validate=True)
        owner, fields = _class_metadata(code)
    except (ValueError, KeyError, binascii.Error) as exc:
        raise RunError("invalid_class") from exc
    if digest(code) != build.class_sha or owner != module.main_class.replace(".", "/"):
        raise RunError("class_mismatch")
    if field not in fields or fields[field] & (0x0008 | 0x0040):
        raise RunError("field_mismatch")
    return build, source, fields


def artifact_refs(raw: RawAttempt) -> Json:
    return {"stdout": raw.stdout_ref, **raw.trace_refs}
