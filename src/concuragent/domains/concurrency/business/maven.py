"""固定运行模块和 JDK 镜像，构建进程无网络、无凭据。"""

import re
import shutil
import zipfile
from pathlib import Path

from concuragent.contracts.run import RunError
from concuragent.memory.experience import ProfileMemory
from concuragent.storage.artifacts import digest
from concuragent.workspace.copy import materialize

from ..backend import command
from ..contracts import Contract
from .source import APP, ENTRY, LOCK

ASSETS = Path(__file__).with_name("assets")
BOOT = APP + "java/cn/bugstack/"
DCC = "group-buy-market-infrastructure/src/main/java/cn/bugstack/infrastructure/dcc/DCCService.java"
LIMITS = [
    "--pull=never",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--user=10001:10001",
    "--read-only",
    "--pids-limit=256",
    "--memory=1536m",
    "--cpus=4",
    "-e",
    "LANG=C.UTF-8",
    "-e",
    "HOME=/tmp",
]


def overlay(root: Path) -> None:
    for name in ("Application.java", "Drive.java", "config/RedisClientConfig.java"):
        shutil.copyfile(ASSETS / Path(name).name, root / BOOT / name)
    # DCC 外部注册已禁用，冻结源码中声明的默认配置。
    path = root / DCC
    content, n = re.subn(
        r'@DCCValue\("\w+:([^"\\]+)"\)\s+(private (?:volatile )?String \w+)(?: = ",")?;',
        r'\2 = "\1";',
        path.read_text("utf8"),
    )
    if n != 5:
        raise RunError("dcc_drift")
    path.write_text(content, encoding="utf8", newline="\n")


class Anchor(Contract):
    path: str
    mark: str
    line: int
    source_hash: str
    calls: tuple[str, ...]
    mapped_line: int


def catalog(root: Path, raw: str) -> list[Anchor]:
    out = []
    for line, (mark, path, target) in zip(
        raw.splitlines(),
        [
            ("entry", ENTRY, "if (requestDTO == null) {"),
            ("lock", LOCK, "repository.lockOutTradeNo(discount.getOutTradeNo());"),
        ],
        strict=True,
    ):
        key, number, calls = line.split()
        data = (root / path).read_bytes()
        index = int(number)
        lines = data.decode("utf8").splitlines()
        if key != mark or not 1 <= index <= len(lines) or lines[index - 1].strip() != target:
            raise RunError("probe_drift")
        out.append(
            Anchor(
                path=path,
                mark=mark,
                line=index,
                mapped_line=index + 1,
                source_hash=digest(data),
                calls=tuple(calls.split(",")),
            )
        )
    return out


def instrument(root: Path, anchors: list[Anchor]) -> None:
    for a in anchors:
        p = root / a.path
        data = p.read_bytes()
        if digest(data) != a.source_hash:
            raise RunError("probe_drift")
        lines = data.splitlines(keepends=True)
        probe = f'        System.out.println("CA_MARK {a.mark} " + Thread.currentThread().getId());'
        lines.insert(a.line - 1, probe.encode() + b"\n")
        p.write_bytes(b"".join(lines))


def isolated(image: str, source: Path, out: Path, owner: str, *args: str) -> str:
    cmd = [
        "docker",
        "run",
        "--rm",
        "--network=none",
        "--label",
        f"concuragent.attempt={owner}",
        *LIMITS,
        "--tmpfs",
        "/tmp:exec,size=768m",
        "--mount",
        f"type=bind,source={source.resolve()},target=/project,readonly",
        "--mount",
        f"type=bind,source={out.resolve()},target=/out",
        "-w",
        "/project",
        image,
        *args,
    ]
    try:
        return command(cmd, out, 150).decode("utf8").strip()
    except RunError:
        reap(out, owner)
        raise


def reap(cwd: Path, owner: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{32}", owner):
        raise RunError("invalid_owner")
    containers = command(
        ["docker", "ps", "-aq", "--filter", f"label=concuragent.attempt={owner}"], cwd
    )
    for cid in containers.decode().splitlines():
        command(["docker", "rm", "-f", cid], cwd)


def index(image: str, work: Path, stage: Path, owner: str) -> list[Anchor]:
    shutil.copyfile(ASSETS / "Catalog.java", stage / "Catalog.java")
    raw = isolated(
        image,
        work,
        stage,
        owner,
        "java",
        "-cp",
        "/opt/m2/com/github/javaparser/javaparser-core/3.26.3/javaparser-core-3.26.3.jar",
        "/out/Catalog.java",
        ENTRY,
        LOCK,
    )
    return catalog(work, raw)


class Bundle(Contract):
    key: str
    sha: str
    cached: bool = False


def build(
    image: str,
    root: Path,
    stage: Path,
    owner: str,
    cache: ProfileMemory | None = None,
    contract: str = "",
) -> Bundle:
    stage.mkdir()
    stage.chmod(0o777)
    key = digest(("maven17-v1" + contract + image + materialize(root, maven=True)).encode())
    jar = stage / "app.jar"
    config = stage / "application.properties"
    if cache and (hit := cache.restore(key, jar)):
        shutil.copyfile(ASSETS / "application.properties", config)
        return Bundle(key=key, sha=hit, cached=True)
    isolated(
        image,
        root,
        stage,
        owner,
        "sh",
        "-ec",
        """cp -R /project /tmp/app
cd /tmp/app
mvn -q -o -B -Dmaven.repo.local=/opt/m2 -Dmaven.test.skip=true -Dlombok.version=1.18.30 -pl group-buy-market-app -am package
cp group-buy-market-app/target/group-buy-market-app.jar /out/app.jar""",
    )
    if (
        config.exists()
        or config.is_symlink()
        or jar.is_symlink()
        or jar.stat().st_size > 256 * 1024**2
    ):
        raise RunError("invalid_jar")
    with zipfile.ZipFile(jar) as archive:
        archive.getinfo("BOOT-INF/classes/cn/bugstack/Drive.class")
    shutil.copyfile(ASSETS / "application.properties", stage / "application.properties")
    sha = (
        cache.remember(key, jar, image, "group-buy-market-app")
        if cache
        else digest(jar.read_bytes())
    )
    return Bundle(key=key, sha=sha)
