import json
import sys
from pathlib import Path

import pytest

from concuragent.app.main import main
from concuragent.config.profile import profile
from concuragent.contracts.agent import Reply
from concuragent.contracts.run import RunError
from concuragent.model.responses import Responses


def test_foreground_controls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = Path(__file__).parents[2] / "examples/repair"
    monkeypatch.setenv("CONCURAGENT_BASE_URL", "http://localhost:3333/v1")
    monkeypatch.setenv("CONCURAGENT_MODEL", "test")
    calls = []
    replies = [
        Reply(name="read", arguments='{"path":"calc.py"}', input_tokens=10, output_tokens=5),
        Reply(text="see calc.py"),
        Reply(name="test", arguments="{}"),
        Reply(name="test", arguments="{}"),
        Reply(name="test", arguments="{}"),
        Reply(name="read", arguments='{"path":"calc.py"}'),
        Reply(name="edit", arguments='{"path":"calc.py","old":"return -1","new":"return 0"}'),
        Reply(text="done"),
    ]

    async def send(self, spec, payload, identity, emit):
        calls.append(payload)
        emit("preview")
        return replies.pop(0)

    monkeypatch.setattr(Responses, "send", send)

    def cli(*words, code=0):
        monkeypatch.setattr(
            sys, "argv", ["concuragent", *words, "--state-dir", str(tmp_path), "--json"]
        )
        assert main() == code
        return json.loads(capsys.readouterr().out)

    def ask(prompt, key, *extra, code=0):
        return cli(
            "ask",
            prompt,
            "--root",
            str(root),
            "--tokens",
            "90000",
            "--turns",
            "10",
            "--client-key",
            key,
            "--session",
            "work",
            *extra,
            code=code,
        )

    cli("remember", "--root", str(root), "calc.py", "local hint")
    data = ask("inspect", "one")
    assert data["status"] == "completed"
    assert b"local hint" in calls[0]
    assert ask("inspect", "one") == data
    assert ask("other", "one", code=1)["error"] == "client_key_conflict"
    cli("reconcile", data["calls"][1]["request_id"], "25")
    assert cli("status", data["run_id"])["budget"]["used"] == 40
    data = ask("fix", "two", "--repair")
    assert b"see calc.py" in calls[-1]
    assert data["status"] == "waiting"
    assert (
        cli("deny", data["run_id"], data["approval"]["action_hash"], code=1)["error"]
        == "approval_denied"
    )
    data = ask("fix", "three", "--repair")
    assert cli("cancel", data["run_id"], code=1)["status"] == "cancelled"
    data = ask("fix", "four", "--repair")
    for _ in range(3):
        data = cli("approve", data["run_id"], data["approval"]["action_hash"])
    assert data["verification"] == "verified"
    assert "return 0" in cli("patch", data["run_id"])["text"]
    assert len(cli("sessions", "--root", str(root))["runs"]) == 4


def test_profile(tmp_path, monkeypatch):
    conf = tmp_path / "profile.toml"
    monkeypatch.setenv("CUSTOM_KEY", "fake")
    monkeypatch.setenv("CONCURAGENT_API_KEY", "")
    monkeypatch.setenv("CONCURAGENT_BASE_URL", "")
    conf.write_text(
        '[models.default]\nprotocol="openai_responses"\nmodel="sample"\nbase_url="https://example.org/v1"\napi_key_env="CUSTOM_KEY"'
    )
    assert profile(conf) == ("https://example.org/v1", "sample")
    conf.write_text("x")
    with pytest.raises(RunError, match="invalid_profile"):
        profile(conf)
