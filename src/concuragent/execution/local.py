"""受信本地项目的固定测试命令；目录副本不等于系统沙箱。"""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import psutil

from concuragent.contracts.run import RunError
from concuragent.workspace.copy import materialize

MAX_OUTPUT = 2 * 1024 * 1024


def _stop(proc: subprocess.Popen[bytes]) -> None:
    try:
        descendants = psutil.Process(proc.pid).children(recursive=True)
    except psutil.NoSuchProcess:
        descendants = []
    for child in reversed(descendants):
        try:
            child.kill()
        except psutil.NoSuchProcess:
            pass
    proc.kill()
    proc.wait()


def run_tests(work: Path, revision: str, timeout: float = 30) -> tuple[int, int, str, str]:
    """每次从同一提测快照生成临时目录，测试中的写入不回到待修改副本。"""
    runner = Path(__file__).with_name("unittest_runner.py").resolve()
    with TemporaryDirectory(prefix="concuragent-") as temporary:
        folder = Path(temporary)
        source = folder / "subject"
        if materialize(work, source) != revision:
            raise RunError("stale_workspace")
        summary = folder / "result.json"
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PATH") if k in os.environ}
        env.update(TEMP=temporary, TMP=temporary, TMPDIR=temporary)
        args = [sys.executable, "-I", "-B", "-X", "utf8", str(runner), str(summary)]
        with (folder / "output.log").open("w+b") as stream:
            with subprocess.Popen(
                args,
                cwd=source,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=subprocess.STDOUT,
            ) as proc:
                try:
                    code = proc.wait(timeout)
                except subprocess.TimeoutExpired as exc:
                    _stop(proc)
                    raise RunError("test_timeout") from exc
            stream.seek(0)
            raw = stream.read(MAX_OUTPUT + 1)
        if len(raw) > MAX_OUTPUT:
            raise RunError("test_output_limit")
        if not summary.is_file():
            raise RunError("missing_test_receipt")
        data = json.loads(summary.read_text(encoding="utf-8"))
        if code != data["code"]:
            raise RunError("test_receipt_mismatch")
        return code, int(data["count"]), raw.decode("utf-8", errors="replace"), str(data["suite"])
