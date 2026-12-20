"""在受管内网运行已构建的样例；HTTP 驱动只访问容器自己的回环地址。"""

import time
from collections.abc import Callable
from pathlib import Path

from concuragent.contracts.run import RunError
from concuragent.infra import lab
from concuragent.storage.artifacts import digest

from ..backend import command
from . import fixtures, maven
from .oracle import EMPTY, Mode, Observation, observe, state

READY = "CA_READY scheduling=0 consumers=0"


def launch(
    image: str,
    stage: Path,
    env_file: Path,
    owner: str,
    *,
    matrix: bool = False,
    seed: int | None = None,
    trace: Path | None = None,
) -> None:
    capture = (
        [
            "--mount",
            f"type=bind,source={trace.resolve()},target=/trace",
            "-e",
            "CCT_OUTPUT_DIR=/trace",
        ]
        if trace
        else []
    )
    agent = "-javaagent:/trial/agent.jar=/trial/agent.properties " if trace else ""
    command(
        [
            "docker",
            "run",
            "-d",
            "--name",
            f"ca-app-{owner}",
            "--label",
            f"concuragent.attempt={owner}",
            "--network",
            "concuragent-lab_default",
            *maven.LIMITS,
            *capture,
            "--tmpfs",
            "/tmp:size=384m",
            "--log-opt",
            "max-size=256k",
            "--log-opt",
            "max-file=2",
            *(
                ["-e", f"CA_ATTEMPT={owner}", "-e", f"CCT_SEED={seed if seed is not None else '-'}"]
                if matrix
                else []
            ),
            "--env-file",
            str(env_file),
            "--mount",
            f"type=bind,source={stage.resolve()},target=/trial,readonly",
            "-w",
            "/trial",
            "--entrypoint",
            "sh",
            image,
            "-ec",
            "cp /trial/app.jar /tmp/app.jar && exec java -Xmx384m " + agent + "-jar /tmp/app.jar "
            "--spring.config.location=file:/trial/application.properties",
        ],
        stage,
    )


def logs(stage: Path, owner: str) -> str:
    return command(["docker", "logs", f"ca-app-{owner}"], stage).decode("utf8", errors="replace")


def ready(stage: Path, owner: str, check: Callable[[], None]) -> None:
    until = time.monotonic() + 70
    name = f"ca-app-{owner}"
    while time.monotonic() < until:
        check()
        running = command(["docker", "inspect", "--format", "{{.State.Running}}", name], stage)
        if running.strip() != b"true":
            raise RunError("app_exited")
        if READY in logs(stage, owner).splitlines():
            return
        time.sleep(0.4)
    raise RunError("app_readiness_timeout")


def cleanup(run: str, job: Path, owner: str) -> None:
    maven.reap(job, owner)
    path = fixtures.LEASES / (fixtures.scope(run, owner) + ".env")
    if path.is_file():
        fixtures.allocate(run, owner, drop=True)


def drive(
    work: Path,
    stage: Path,
    run: str,
    owner: str,
    image: str,
    bundle: maven.Bundle,
    mode: Mode,
    phase: Callable[[str], None],
    dirty: bool = False,
) -> Observation:
    env_file = fixtures.allocate(run, owner)
    phase("")
    name = fixtures.scope(run, owner)
    if dirty:
        fixtures.initialize(work, name, dirty=True)
    else:
        fixtures.initialize(work, name)
    if digest((stage / "app.jar").read_bytes()) != bundle.sha:
        raise RunError("jar_changed")
    phase("")
    launch(image, stage, env_file, owner)
    try:
        ready(stage, owner, lambda: phase(""))
    except RunError as exc:
        if str(exc) == "app_exited":
            raise RunError(diagnose(logs(stage, owner)) or "app_exited") from exc
        raise
    if lab.redis("GET", name + ":ready") != '"ok"':
        raise RunError("redis_binding_missing")
    initial = state(fixtures.query(name, fixtures.OBSERVE))
    if initial != EMPTY:
        # 已启动但没有发送请求。保留实测初态和构建凭证，不虚构终态。
        return Observation(
            mode=mode,
            initial=initial,
            actual=None,
            responses=[],
            marks=[],
            elapsed_ms=0,
            replica="unavailable",
            background_verified=True,
            diagnostic="dirty_initial_state",
        )
    phase("E06" if mode == "serial" else "E09")
    phase("E10")
    begin = time.monotonic()
    raw = command(
        [
            "docker",
            "exec",
            f"ca-app-{owner}",
            "java",
            "-Xmx128m",
            "-Dloader.main=cn.bugstack.Drive",
            "-cp",
            "/tmp/app.jar",
            "org.springframework.boot.loader.PropertiesLauncher",
            mode,
        ],
        stage,
        45,
    )
    elapsed = int((time.monotonic() - begin) * 1000)
    phase("E11")
    log = logs(stage, owner)
    stock, reservation = fixtures.reservation(name)
    result = observe(
        mode,
        raw.decode("utf8").strip(),
        log,
        fixtures.query(name, fixtures.OBSERVE),
        elapsed,
        fixtures.replica(),
    )
    return result.model_copy(
        update=dict(
            initial=initial,
            stock=stock,
            reservation=reservation,
            background_verified=True,
            diagnostic=diagnose(log),
        )
    )


def diagnose(log: str) -> str:
    """只传播受控类别，不回填 SQL、应用日志或连接串。"""
    for pattern, category in [
        ("NOPERM", "redis_acl"),
        ("RedisException", "redis_error"),
        ("SQLException", "database_error"),
        ("BadSqlGrammar", "schema_error"),
        ("Access denied", "binding_error"),
        (" ERROR ", "application_error"),
    ]:
        if pattern in log:
            return category
    return ""
