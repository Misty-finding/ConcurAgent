"""只导入本地 Maven 构件；不复制 settings、仓库凭据、源码或项目目录。"""

import argparse
import io
import json
import re
import subprocess
import tarfile
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

from concuragent.domains.concurrency.build import DEFAULT_IMAGE

IMAGE_ID = r"sha256:[0-9a-f]{64}"
JAVA8_IMAGE = "concuragent-maven:8"


def artifacts(root: Path) -> Iterator[Path]:
    for p in root.iterdir():
        if p.is_symlink() or p.is_junction() or p.name.startswith("."):
            continue
        if p.is_dir():
            yield from artifacts(p)
        elif p.suffix in {".jar", ".pom"} and not p.name.endswith(("-javadoc.jar", "-sources.jar")):
            yield p


def _stream(repo: Path, args: list[str], prefix: str, dockerfile: bytes | None = None) -> None:
    with subprocess.Popen(args, stdin=subprocess.PIPE) as proc:
        assert proc.stdin
        with proc.stdin, tarfile.open(fileobj=proc.stdin, mode="w|") as archive:
            if dockerfile is not None:
                spec = tarfile.TarInfo("Dockerfile")
                spec.size = len(dockerfile)
                archive.addfile(spec, io.BytesIO(dockerfile))
            for path in artifacts(repo):
                archive.add(path, prefix + path.relative_to(repo).as_posix(), recursive=False)
        if proc.wait():
            raise RuntimeError("Maven image build failed")


def _docker(*args: str) -> str:
    return subprocess.run(
        ["docker", *args],
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    ).stdout.strip()


def _local_id(base: str) -> str:
    repository = r"(?:[a-z0-9.-]+:[0-9]+/)?[a-z0-9][a-z0-9._/-]*"
    if not re.fullmatch(rf"(?:{repository}@)?{IMAGE_ID}", base):
        raise ValueError("Expected a full local sha256: image ID or repository@sha256: digest")
    # A repository digest identifies a manifest, not the image configuration ID.
    fmt = "{{.Id}}\n{{json .RepoDigests}}\n{{json .Config.Volumes}}"
    identity, digests, volumes = _docker("image", "inspect", "--format", fmt, base).splitlines()
    pins = json.loads(digests) or []
    if (
        not re.fullmatch(IMAGE_ID, identity)
        or not isinstance(pins, list)
        or (base != identity and base not in pins)
    ):
        raise RuntimeError("Local image does not match the supplied pin")
    # docker commit omits mounted volumes, including those declared by the base.
    cache = PurePosixPath("/opt/m2")
    for volume in json.loads(volumes) or {}:
        if cache.is_relative_to(volume) or PurePosixPath(volume).is_relative_to(cache):
            raise RuntimeError("Base volume overlaps /opt/m2")
    return identity


def _package_java8(repo: Path, base: str) -> None:
    identity = _local_id(base)
    offline = ["--pull=never", "--network=none"]
    versions = _docker(
        "run",
        "--rm",
        *offline,
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=10001:10001",
        "--pids-limit=128",
        "--memory=512m",
        "--tmpfs=/tmp:size=64m",
        "--workdir=/tmp",
        "--entrypoint=mvn",
        identity,
        "-B",
        "-v",
    )
    versions = re.sub(r"\x1b\[[0-9;]*m", "", versions)
    maven = re.findall(r"(?m)^Apache Maven (\d+\.\d+\.\d+)(?=\s|$)", versions)
    java = re.findall(r"(?m)^Java version: ([^,\s]+)", versions)
    if (
        len(maven) != 1
        or len(java) != 1
        or not re.fullmatch(r"(?:1\.)?8(?:\.\d+)*(?:_\d+)?", java[0])
    ):
        raise RuntimeError("Expected Apache Maven running on Java 8")

    # BuildKit can resolve FROM via a registry even with --pull=false. Copy into a
    # fresh, never-started container instead; both operations use the inspected ID.
    container = _docker("create", *offline, identity)
    if not re.fullmatch(r"[0-9a-f]{64}", container):
        raise RuntimeError("Invalid Docker container ID")
    try:
        _stream(repo, ["docker", "cp", "-", f"{container}:/"], "opt/m2/")
        _docker("commit", container, JAVA8_IMAGE)
    finally:
        _docker("rm", "-v", container)
    print(f"{JAVA8_IMAGE}: Maven {maven[0]}, Java {java[0]} (packaging only; no runtime evidence)")


def build(repo: Path, *, java8_base: str | None = None) -> None:
    if java8_base is not None:
        _package_java8(repo, java8_base)
        return
    base = f"FROM {DEFAULT_IMAGE}\nCOPY repo /opt/m2\n".encode()
    args = ["docker", "build", "--network=none", "--pull=false", "-t", "concuragent-maven:17", "-"]
    _stream(repo, args, "repo/", base)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", type=Path, default=Path.home() / ".m2/repository")
    parser.add_argument(
        "--java8-base",
        help="Package concuragent-maven:8 from a trusted local sha256: ID or name@sha256: digest "
        "(packaging only; no runtime evidence). Default: existing Java 17 build.",
    )
    args = parser.parse_args(argv)
    build(args.repository.resolve(strict=True), java8_base=args.java8_base)


if __name__ == "__main__":
    main()
