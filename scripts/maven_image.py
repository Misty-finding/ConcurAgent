"""只导入本地 Maven 构件；不复制 settings、仓库凭据、源码或项目目录。"""

import argparse
import io
import subprocess
import tarfile
from collections.abc import Iterator
from pathlib import Path

from concuragent.domains.concurrency.build import DEFAULT_IMAGE


def artifacts(root: Path) -> Iterator[Path]:
    for p in root.iterdir():
        if p.is_symlink() or p.is_junction() or p.name.startswith("."):
            continue
        if p.is_dir():
            yield from artifacts(p)
        elif p.suffix in {".jar", ".pom"} and not p.name.endswith(("-javadoc.jar", "-sources.jar")):
            yield p


def build(repo: Path) -> None:
    base = f"FROM {DEFAULT_IMAGE}\nCOPY repo /opt/m2\n".encode()
    args = ["docker", "build", "--network=none", "--pull=false", "-t", "concuragent-maven:17", "-"]
    with subprocess.Popen(args, stdin=subprocess.PIPE) as proc:
        assert proc.stdin
        with proc.stdin, tarfile.open(fileobj=proc.stdin, mode="w|") as archive:
            spec = tarfile.TarInfo("Dockerfile")
            spec.size = len(base)
            archive.addfile(spec, io.BytesIO(base))
            for path in artifacts(repo):
                archive.add(path, "repo/" + path.relative_to(repo).as_posix(), recursive=False)
        if proc.wait():
            raise RuntimeError("Maven image build failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", type=Path, default=Path.home() / ".m2/repository")
    build(parser.parse_args().repository.resolve(strict=True))
