import io
import json
import subprocess
import tarfile
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

from concuragent.domains.concurrency.build import DEFAULT_IMAGE
from scripts import maven_image

IMAGE = "sha256:" + "a" * 64
DIGEST = "registry.example:5000/tools/maven@sha256:" + "b" * 64
CONTAINER = "c" * 64
VERSIONS = "Apache Maven 3.8.8 (abc)\nJava version: 1.8.0_402, vendor: Example\n"


class Archive(io.BytesIO):
    def close(self) -> None:
        self.contents = self.getvalue()
        super().close()


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    cli = MagicMock()
    monkeypatch.setattr(maven_image, "subprocess", cli)
    cli.PIPE = subprocess.PIPE
    cli.DEVNULL = subprocess.DEVNULL
    cli.Popen.return_value.__enter__.return_value = cli.Popen.return_value
    cli.Popen.return_value.stdin = Archive()
    cli.Popen.return_value.wait.return_value = 0
    cli.run.side_effect = [
        Mock(stdout=f"{IMAGE}\n{json.dumps([DIGEST])}\n" + '{"/root/.m2": {}}\n'),
        Mock(stdout=f"\x1b[1m{VERSIONS}\x1b[0m"),
        Mock(stdout=CONTAINER + "\n"),
        Mock(),
        Mock(),
    ]
    return cli


def test_default_keeps_java17_build(tmp_path: Path, docker: MagicMock) -> None:
    (tmp_path / "app.jar").write_bytes(b"jar")
    maven_image.build(tmp_path)
    docker.run.assert_not_called()
    docker.Popen.assert_called_once_with(
        ["docker", "build", "--network=none", "--pull=false", "-t", "concuragent-maven:17", "-"],
        stdin=subprocess.PIPE,
    )
    with tarfile.open(fileobj=io.BytesIO(docker.Popen.return_value.stdin.contents)) as tar:
        assert tar.getnames() == ["Dockerfile", "repo/app.jar"]
        spec = tar.extractfile("Dockerfile")
        assert spec and spec.read() == f"FROM {DEFAULT_IMAGE}\nCOPY repo /opt/m2\n".encode()


@pytest.mark.parametrize("base", [IMAGE, DIGEST])
def test_java8_packages_only_filtered_cache_by_verified_id(
    tmp_path: Path, docker: MagicMock, base: str, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("a.jar", "a.pom", "a-sources.jar", "a-javadoc.jar", "settings.xml", ".x/a.jar"):
        path = tmp_path / "org" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic")
    maven_image.main(["--repository", str(tmp_path), "--java8-base", base])
    inspect, probe, create, commit, cleanup = docker.run.call_args_list
    assert inspect.args[0][:3] == ["docker", "image", "inspect"]
    assert inspect.args[0][-1] == base
    assert all(call.kwargs["check"] for call in docker.run.call_args_list)
    assert probe.args[0][:2] == ["docker", "run"]
    assert probe.args[0][-3:] == [IMAGE, "-B", "-v"]
    assert {"--rm", "--read-only", "--cap-drop=ALL", "--entrypoint=mvn"} <= set(probe.args[0])
    assert probe.kwargs["timeout"] > 0
    assert create.args[0][:2] == ["docker", "create"]
    assert create.args[0][-1] == IMAGE
    for command in (probe, create):
        assert {"--network=none", "--pull=never"} <= set(command.args[0])
        assert not any(
            arg.startswith(("-v", "--mount", "--volume")) for arg in command.args[0][2:-1]
        )
    docker.Popen.assert_called_once_with(
        ["docker", "cp", "-", f"{CONTAINER}:/"], stdin=subprocess.PIPE
    )
    with tarfile.open(fileobj=io.BytesIO(docker.Popen.return_value.stdin.contents)) as tar:
        assert sorted(tar.getnames()) == ["opt/m2/org/a.jar", "opt/m2/org/a.pom"]
    assert commit.args[0] == ["docker", "commit", CONTAINER, "concuragent-maven:8"]
    assert cleanup.args[0] == ["docker", "rm", "-v", CONTAINER]
    message = capsys.readouterr().out
    assert "3.8.8" in message and "1.8.0_402" in message and "packaging only" in message


@pytest.mark.parametrize(
    "base", ["", "maven:8", "sha256:abc", "a" * 12, IMAGE + "\n", "--help", "x\nRUN id@" + IMAGE]
)
def test_rejects_mutable_or_malformed_base(tmp_path: Path, docker: MagicMock, base: str) -> None:
    with pytest.raises(ValueError):
        maven_image.build(tmp_path, java8_base=base)
    docker.run.assert_not_called()
    docker.Popen.assert_not_called()


@pytest.mark.parametrize(
    ("base", "inspected"),
    [(IMAGE, IMAGE.replace("a" * 64, "d" * 64)), (DIGEST, IMAGE), (DIGEST, "invalid")],
)
def test_inspect_must_confirm_pin(
    tmp_path: Path, docker: MagicMock, base: str, inspected: str
) -> None:
    docker.run.side_effect = [Mock(stdout=f"{inspected}\n[]\nnull\n")]
    with pytest.raises(RuntimeError):
        maven_image.build(tmp_path, java8_base=base)
    assert docker.run.call_count == 1
    docker.Popen.assert_not_called()


@pytest.mark.parametrize(
    "output",
    [
        VERSIONS.replace("1.8.0_402", "17.0.8"),
        VERSIONS.replace("1.8.0_402", "1.80"),
        VERSIONS.replace("1.8.0_402", "80"),
        VERSIONS + "Java version: 17.0.8\n",
        "Java version: 1.8.0_402\n",
        "Apache Maven 3.8.8\n",
    ],
)
def test_probe_must_confirm_maven_on_java8(tmp_path: Path, docker: MagicMock, output: str) -> None:
    docker.run.side_effect = [Mock(stdout=f"{IMAGE}\nnull\nnull\n"), Mock(stdout=output)]
    with pytest.raises(RuntimeError, match="Java 8"):
        maven_image.build(tmp_path, java8_base=IMAGE)
    assert docker.run.call_count == 2
    docker.Popen.assert_not_called()


def test_copy_failure_removes_container_without_commit(tmp_path: Path, docker: MagicMock) -> None:
    docker.Popen.return_value.wait.return_value = 1
    with pytest.raises(RuntimeError, match="failed"):
        maven_image.build(tmp_path, java8_base=IMAGE)
    assert [c.args[0][1] for c in docker.run.call_args_list] == ["image", "run", "create", "rm"]


@pytest.mark.parametrize("volume", ["/opt", "/opt/m2", "/opt/m2/org"])
def test_refuses_cache_volume_omitted_by_commit(
    tmp_path: Path, docker: MagicMock, volume: str
) -> None:
    docker.run.side_effect = [Mock(stdout=f"{IMAGE}\nnull\n{json.dumps({volume: {}})}\n")]
    with pytest.raises(RuntimeError, match="volume"):
        maven_image.build(tmp_path, java8_base=IMAGE)
    assert docker.run.call_count == 1
    docker.Popen.assert_not_called()


@pytest.mark.parametrize("step", ["image", "run", "commit"])
def test_docker_failure_never_falls_back(tmp_path: Path, docker: MagicMock, step: str) -> None:
    failure = subprocess.CalledProcessError(1, ["docker", step])
    responses = list(docker.run.side_effect)
    responses[{"image": 0, "run": 1, "commit": 3}[step]] = failure
    docker.run.side_effect = responses
    with pytest.raises(subprocess.CalledProcessError):
        maven_image.build(tmp_path, java8_base=IMAGE)
    if step == "commit":
        assert docker.run.call_args.args[0] == ["docker", "rm", "-v", CONTAINER]
    else:
        assert docker.run.call_args.args[0][1] == step
        docker.Popen.assert_not_called()
