"""从已核对的 RAPID 源码构建本地工具；不下载、不复用来历不明的 class。"""

import argparse
import hashlib
import os
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZipFile, ZipInfo

from concuragent.domains.concurrency.backend import jdk
from concuragent.storage.artifacts import digest, publish

REVISION = "2319146d8afa1f44fb849a21cb7c271a1324d596"
INPUT = "4b86e5acad28691a457a134fd1f444800fb1a27b3220756a98b50a8ca5e74001"


def install(source: Path) -> None:
    files = sorted(
        [*source.glob("src/**/*.java"), *source.glob("lib/**/*.jar"), source / "LICENSE"]
    )
    stamp = hashlib.sha256()
    for item in files:
        stamp.update((item.relative_to(source).as_posix() + digest(item.read_bytes())).encode())
    if stamp.hexdigest() != INPUT:
        raise ValueError("RAPID inputs differ from pinned revision")
    dest = Path(".concuragent/rapid")
    with tempfile.TemporaryDirectory() as temp:
        stage = Path(temp)
        jars = [f for f in files if f.suffix == ".jar"]
        sources = [f for f in files if f.suffix == ".java" and "notes" not in f.parts]
        args = stage / "classes.args"
        args.write_text("\n".join('"' + s.as_posix() + '"' for s in sources), encoding="utf8")
        classes = stage / "bin"
        classes.mkdir()
        subprocess.run(
            [
                jdk("javac"),
                "-proc:none",
                "--release",
                "8",
                "-encoding",
                "UTF-8",
                "-cp",
                os.pathsep.join(map(str, jars)),
                "-d",
                str(classes),
                "@" + str(args),
            ],
            check=True,
            timeout=120,
        )
        with ZipFile(stage / "rapid.jar", "w") as out:
            for f in sorted(classes.rglob("*.class")):
                out.writestr(ZipInfo(f.relative_to(classes).as_posix()), f.read_bytes())
            out.writestr(ZipInfo("LICENSE"), (source / "LICENSE").read_bytes())
            out.writestr(ZipInfo("REVISION"), REVISION)
            if "HB.class" not in out.namelist():
                raise ValueError("HB unavailable")
        for jar in jars:
            if jar.parent == source / "lib":
                publish(dest / jar.name, jar.read_bytes())
        publish(dest / "rapid.jar", (stage / "rapid.jar").read_bytes())
    print("focs-lab/rapid", REVISION, digest((dest / "rapid.jar").read_bytes()))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, required=True)
    install(cli.parse_args().source.resolve())
