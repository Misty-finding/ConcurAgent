"""固定运行模块和 JDK 镜像，构建进程无网络、无凭据。"""

import re
import shutil
import zipfile
from io import BytesIO
from pathlib import Path

from concuragent.contracts.run import RunError
from concuragent.contracts.tools import ReadError
from concuragent.memory.experience import ProfileMemory
from concuragent.policy.paths import resolve_source
from concuragent.storage.artifacts import digest
from concuragent.workspace.copy import materialize

from ..backend import command
from ..contracts import Contract
from .oracle import Mode
from .source import APP, ENTRY, LOCK, REPO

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


TARGETS = (
    ("entry", ENTRY, "if (requestDTO == null) {"),
    ("lock", LOCK, "repository.lockOutTradeNo(discount.getOutTradeNo());"),
)


class Method(Contract):
    owner: str
    method: str
    start: int
    end: int
    sites: tuple[str, ...]
    fields: tuple[str, ...]


class Anchor(Contract):
    path: str
    mark: str
    line: int
    source_hash: str
    calls: tuple[str, ...]
    mapped_line: int
    methods: tuple[Method, ...] = ()


def _method(row: str, mark: str, path: str, name: str, size: int) -> tuple[int, Method]:
    role, number, owner, method, start, end, sites, fields = row.split("\t")
    item = Method(
        owner=owner,
        method=method,
        start=int(start),
        end=int(end),
        sites=tuple(sites.split(",")),
        fields=() if fields == "-" else tuple(fields.split(",")),
    )
    index = int(number)
    if (
        (role, owner, method) != (mark, Path(path).stem, name)
        or not 1 <= item.start <= item.end <= size
        or (index != 0 if role == "candidate" else not item.start <= index <= item.end)
        or any(not re.fullmatch(r"[\w$]+@[1-9]\d*", s) for s in (*item.fields, *item.sites))
    ):
        raise RunError("invalid_catalog")
    return index, item


def _target(data: bytes, index: int, target: str) -> None:
    lines = data.splitlines()
    if not 1 <= index <= len(lines) or lines[index - 1].strip() != target.encode():
        raise RunError("probe_drift")


def catalog(root: Path, raw: str) -> list[Anchor]:
    rows = raw.splitlines()
    repo = (root / REPO).read_bytes()
    candidates = tuple(
        _method(row, "candidate", REPO, name, len(repo.splitlines()))[1]
        for row, name in zip(
            rows[2:],
            ("lockOutTradeNo", "queryMarketPayOrderEntityByOutTradeNo", "lockMarketPayOrder"),
            strict=True,
        )
    )
    out = []
    for row, (mark, path, target) in zip(rows[:2], TARGETS, strict=True):
        data = (root / path).read_bytes()
        index, method = _method(row, mark, path, "lockMarketPayOrder", len(data.splitlines()))
        _target(data, index, target)
        out.append(
            Anchor(
                path=path,
                mark=mark,
                line=index,
                mapped_line=index + 1,
                source_hash=digest(data),
                calls=tuple(sorted({site.split("@")[0] for site in method.sites})),
                methods=(method, *candidates) if mark == "lock" else (method,),
            )
        )
    return out


def instrument(root: Path, anchors: list[Anchor]) -> None:
    # 必须先核对整个目录，再修改任一文件；不拼接外部输入作为 Java 语句。
    if [(a.mark, a.path) for a in anchors] != [(k, p) for k, p, _ in TARGETS]:
        raise RunError("probe_drift")
    patches = []
    for a, (mark, path, target) in zip(anchors, TARGETS, strict=True):
        try:
            p = resolve_source(root, path)
        except ReadError as exc:
            raise RunError("probe_drift") from exc
        data = p.read_bytes()
        if digest(data) != a.source_hash or a.mapped_line != a.line + 1:
            raise RunError("probe_drift")
        _target(data, a.line, target)
        lines = data.splitlines(keepends=True)
        probe = f'        System.out.println("CA_MARK {mark} " + Thread.currentThread().getId());'
        lines.insert(a.line - 1, probe.encode() + b"\n")
        patches.append((p, b"".join(lines)))
    for path_to_write, patched in patches:
        path_to_write.write_bytes(patched)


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
        REPO,
    )
    return catalog(work, raw)


class Bundle(Contract):
    key: str
    sha: str
    cached: bool = False


def _member(archive: zipfile.ZipFile, name: str, limit: int = 1024**2) -> bytes:
    if archive.namelist().count(name) != 1 or archive.getinfo(name).file_size > limit:
        raise RunError("invalid_jar")
    return archive.read(name)


def verify_jar(path: Path, mode: Mode) -> None:
    """启动前检查 Spring Boot 包和两个模块的编译产物；缓存命中也不能跳过。"""
    magic = bytes.fromhex("cafebabe")
    with zipfile.ZipFile(path) as app:
        manifest = _member(app, "META-INF/MANIFEST.MF")
        if b"Start-Class: cn.bugstack.Application" not in manifest.splitlines():
            raise RunError("invalid_jar")
        for name in ("Application", "Drive"):
            if not _member(app, f"BOOT-INF/classes/cn/bugstack/{name}.class").startswith(magic):
                raise RunError("invalid_jar")
        for mark, source, _ in TARGETS:
            module, relative = source.split("/src/main/java/")
            jars = [
                p
                for p in app.namelist()
                if p.startswith(f"BOOT-INF/lib/{module}-") and p.endswith(".jar")
            ]
            if len(jars) != 1:
                raise RunError("invalid_jar")
            with zipfile.ZipFile(BytesIO(_member(app, jars[0], 16 * 1024**2))) as dependency:
                code = _member(dependency, relative.removesuffix(".java") + ".class")
            # 只验证 MARK 常量是否与构建模式匹配；路径实际命中必须另查运行日志。
            if not code.startswith(magic) or (f"CA_MARK {mark} ".encode() in code) != (
                mode == "parallel"
            ):
                raise RunError("jar_probe_mismatch")


def build(
    image: str,
    root: Path,
    stage: Path,
    owner: str,
    cache: ProfileMemory | None = None,
    contract: str = "",
    mode: Mode = "serial",
) -> Bundle:
    stage.mkdir()
    stage.chmod(0o777)
    recipe = ("maven17-v2", mode, contract, image, materialize(root, maven=True))
    key = digest("\0".join(recipe).encode())
    jar = stage / "app.jar"
    config = stage / "application.properties"
    if cache and (hit := cache.restore(key, jar)):
        verify_jar(jar, mode)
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
    verify_jar(jar, mode)
    shutil.copyfile(ASSETS / "application.properties", stage / "application.properties")
    sha = (
        cache.remember(key, jar, image, "group-buy-market-app")
        if cache
        else digest(jar.read_bytes())
    )
    return Bundle(key=key, sha=sha)
