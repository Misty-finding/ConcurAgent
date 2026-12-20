"""本机固定的受信资产。运行时只把工具和本槽数据挂入禁网容器。"""

import shutil
from pathlib import Path
from typing import Literal

from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest

from ..backend import checkpoint, command
from ..business import maven
from ..contracts import Capture

AGENT = Path("infra/java/jmm-agent/target/jmm-agent.jar")
ENGINE = Path(".concuragent/rapid")
SOURCE = Path(__file__).with_name("ThreadCase.java")
NAMES = (
    "rapid.jar",
    "commons-cli-1.3.1.jar",
    "commons-io-2.13.0.jar",
    "parserv.jar",
    "rvparse.jar",
    "lz4-1.3-SNAPSHOT.jar",
)
CASES = ("plain", "monitor", "distinct", "publication", "region", "gap", "limited")


def engine(folder: Path) -> str:
    if not all((folder / n).is_file() for n in NAMES):
        return ""
    return digest("".join(n + digest((folder / n).read_bytes()) for n in NAMES).encode())


def freeze(target: Literal["threads", "service"], image: str) -> Capture:
    if not AGENT.is_file():
        raise RunError("agent_missing")
    return Capture(
        target=target,
        image=image,
        agent=digest(AGENT.read_bytes()),
        fixture=digest(SOURCE.read_bytes()) if target == "threads" else "spring-limited-v1",
        engine=engine(ENGINE) if target == "threads" else "",
    )


def install(stage: Path, capture: Capture, attempt: str, includes: str, case: str) -> Path:
    limit = 1 if case == "limited" else capture.max_events
    region = "sample.ThreadCase#update" if case == "region" else ""
    return install_profile(stage, capture, attempt, includes, limit, region)


def install_profile(
    stage: Path, capture: Capture, attempt: str, includes: str, limit: int, region: str = ""
) -> Path:
    jar = stage / "agent.jar"
    shutil.copyfile(AGENT, jar)
    if digest(jar.read_bytes()) != capture.agent:
        raise RunError("agent_changed")
    (stage / "agent.properties").write_bytes(
        f"attempt={attempt}\nincludes={includes}\nmax_events={limit}\nregions={region}\n".encode()
    )
    out = stage / "trace"
    out.mkdir()
    out.chmod(0o777)
    return out


def isolated(stage: Path, image: str, owner: str, args: list[str], *, capture: bool = False) -> str:
    options = []
    if capture:
        options = [
            "--mount",
            f"type=bind,source={(stage/'trace').resolve()},target=/trace",
            "-e",
            "CCT_OUTPUT_DIR=/trace",
        ]
    try:
        return command(
            [
                "docker",
                "run",
                "--rm",
                "--pull=never",
                "--network=none",
                "--read-only",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--user=10001:10001",
                "--memory=256m",
                "--pids-limit=64",
                "--cpus=2",
                "--tmpfs",
                "/tmp:size=32m",
                "--label",
                f"concuragent.attempt={owner}",
                "--mount",
                f"type=bind,source={stage.resolve()},target=/in,readonly",
                *options,
                "--entrypoint",
                "java",
                image,
                "-Xmx96m",
                *args,
            ],
            stage,
            30,
        ).decode()
    except RunError:
        token = checkpoint.set(None)
        try:
            maven.reap(stage, owner)
        finally:
            checkpoint.reset(token)
        raise


def analyze(
    stage: Path, config: Capture, attempt: str, projection: str, algorithm: str = "HB"
) -> str:
    if algorithm not in ("HB", "Aerodrome", "SHB") or not config.engine:
        raise RunError("engine_missing")
    stage.mkdir()
    for name in NAMES:
        shutil.copyfile(ENGINE / name, stage / name)
    if engine(stage) != config.engine:
        raise RunError("engine_changed")
    (stage / "input.std").write_bytes(projection.encode())
    return isolated(
        stage,
        config.image,
        attempt,
        ["-cp", "/in/*", algorithm, "-f", "std", "-p", "/in/input.std", "-v", "1"],
    )
