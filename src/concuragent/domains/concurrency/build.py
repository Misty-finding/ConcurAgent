"""冻结构建身份，按内容校验缓存。只编译指定源码和包内受信驱动。"""

import re
import shutil
from pathlib import Path
from typing import Literal
from uuid import uuid4

from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest, publish

from .backend import command, java, jdk
from .contracts import Scenario

DRIVERS = Path(__file__).with_name("java")
DEFAULT_IMAGE = "concurflow-cct:java17-live"


def profile(backend: Literal["docker", "local"], image: str = DEFAULT_IMAGE) -> Scenario:
    fingerprint = digest(b"".join(p.read_bytes() for p in sorted(DRIVERS.glob("*.java"))))
    if backend == "docker":
        raw = command(["docker", "image", "inspect", image, "--format", "{{.Id}}"], DRIVERS)
        identity = raw.decode().strip()
        if not re.fullmatch("sha256:[0-9a-f]{64}", identity):
            raise RunError("invalid_image")
        return Scenario(
            backend=backend, image=identity, toolchain=identity, driver_hash=fingerprint
        )
    versions = [
        command([jdk(name), "-version"], DRIVERS).decode(errors="replace").splitlines()[0]
        for name in ("java", "javac")
    ]
    return Scenario(backend=backend, driver_hash=fingerprint, toolchain="; ".join(versions))


def build(spec: Scenario, work: Path, stage: Path, cache: Path) -> tuple[str, bool]:
    source = (work / spec.source).read_bytes()
    key = digest(b"javac-release17-v1" + spec.model_dump_json().encode() + source)
    jar = stage / "counter.jar"
    index = cache / key
    if index.is_file():
        saved = index.read_text(encoding="ascii")
        if re.fullmatch("[a-f0-9]{64}", saved):
            blob = cache / (saved + ".jar")
            if blob.is_file() and digest(blob.read_bytes()) == saved:
                shutil.copyfile(blob, jar)
                return saved, True
    (stage / spec.source).write_bytes(source)
    drivers = ["CounterProbe.java", "CounterTrial.java"]
    for file in drivers:
        shutil.copyfile(DRIVERS / file, stage / file)
    classes = stage / "classes"
    classes.mkdir()
    # 临时目录由此作业独占，Linux 宿主和容器的 uid 可以不同。
    if spec.image:
        classes.chmod(0o777)
        stage.chmod(0o777)
    try:
        java(
            stage,
            spec.image,
            uuid4().hex,
            "javac",
            "-proc:none",
            "-encoding",
            "UTF-8",
            "--release",
            "17",
            "-d",
            "classes",
            spec.source,
            *drivers,
            build=True,
        )
        java(
            stage,
            spec.image,
            uuid4().hex,
            "jar",
            "--create",
            "--file",
            "counter.jar",
            "--main-class",
            "sample.CounterTrial",
            "-C",
            "classes",
            ".",
            build=True,
        )
    except RunError as exc:
        raise RunError("build_failed") from exc
    data = jar.read_bytes()
    sha = digest(data)
    publish(cache / (sha + ".jar"), data)
    publish(index, sha.encode())
    return sha, False
