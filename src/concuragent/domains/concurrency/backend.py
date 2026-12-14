"""显式指定 JDK，或固定本地镜像 ID。不会自动下载、挂载原项目或传递模型密钥。"""

import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path

from concuragent.contracts.run import RunError

# 只在当前 worker 线程的长命令期间安装取消与租约检查；清理不受影响。
checkpoint: ContextVar[Callable[[], None] | None] = ContextVar("checkpoint", default=None)


def jdk(name: str) -> str:
    base = os.environ.get("CONCURAGENT_JAVA_HOME") or os.environ.get("JAVA_HOME")
    executable = name + (".exe" if os.name == "nt" else "")
    path = str(Path(base) / "bin" / executable) if base else shutil.which(executable)
    if not path or not Path(path).is_file():
        raise RunError("jdk_missing")
    return path


def command(args: list[str], cwd: Path, timeout: float = 20) -> bytes:
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        in {
            "PATH",
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "HOME",
            "USERPROFILE",
            "DOCKER_CONFIG",
            "LOCALAPPDATA",
            "APPDATA",
            "LANG",
        }
    }
    try:
        with (
            tempfile.TemporaryFile() as output,
            subprocess.Popen(
                args,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
            ) as proc,
        ):
            end = time.monotonic() + timeout
            last = 0.0
            while proc.poll() is None:
                if time.monotonic() - last > 0.25 and (check := checkpoint.get()):
                    try:
                        check()
                    except BaseException:
                        proc.kill()
                        raise
                    last = time.monotonic()
                if time.monotonic() > end or os.fstat(output.fileno()).st_size > 262144:
                    proc.kill()
                    raise RunError("process_limit")
                time.sleep(0.03)
            output.seek(0)
            result = output.read(262145)
            if proc.returncode != 0 or len(result) > 262144:
                raise RunError("process_failed")
            return result
    except OSError:
        raise RunError("tool_unavailable") from None


def java(cwd: Path, image: str, owner: str, name: str, *args: str, build: bool = False) -> bytes:
    """编译期仅挂载暂存目录；运行期只读挂载 JAR。"""
    if not image:
        return command([jdk(name), *args], cwd)
    container = f"ca-{owner}"
    mount = f"type=bind,source={cwd.resolve()},target=/trial" + ("" if build else ",readonly")
    argv = [
        "docker",
        "run",
        "--name",
        container,
        "--pull=never",
        "--rm",
        "--network=none",
        "--label",
        f"concuragent.attempt={owner}",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--user=10001:10001",
        "--tmpfs",
        "/tmp:size=64m",
        "--memory=512m",
        "--cpus=2",
        "--pids-limit=128",
        "--workdir=/trial",
        "--mount",
        mount,
        "--entrypoint",
        name,
        image,
        *args,
    ]
    try:
        return command(argv, cwd, 40)
    except RunError:
        # 只回收归属可核对的容器，不接管同名旧资源。
        listing = command(
            ["docker", "ps", "-aq", "--filter", f"label=concuragent.attempt={owner}"], cwd
        )
        for cid in listing.decode().splitlines():
            command(["docker", "rm", "-f", cid], cwd)
        raise
