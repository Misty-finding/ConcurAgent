"""Use the published batch command and manifest without starting Java or a provider."""

import json
import sys
from pathlib import Path

import pytest

from concuragent.app.main import main
from concuragent.runtime import session

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "docs" / "intake" / "s5-example.json"


@pytest.fixture
def cli(tmp_path, monkeypatch, capsys):
    def worker_sentinel(*args, **kwargs):
        pytest.fail("CLI preview or replay launched a worker")

    monkeypatch.setattr(session, "supervise", worker_sentinel)

    def invoke(*args, as_json=True, code=0):
        flags = ["--json"] if as_json else []
        monkeypatch.setattr(
            sys, "argv", ["concuragent", *args, "--state-dir", str(tmp_path), *flags]
        )
        assert main() == code
        capture = capsys.readouterr()
        return json.loads(capture.out) if as_json and not code else capture.out + capture.err

    return invoke


def test_preview_approval_and_report_use_original_batch(cli):
    checked = cli("intake-batch", "check", str(SAMPLE))
    key = checked["batch_id"]
    args = ("--root", str(ROOT))
    assert checked["total"] == 1
    report = cli("intake-batch", "advance", key, *args, "--manifest", str(SAMPLE))
    (planned,) = report["items"][0]["rounds"]
    assert planned["approval"]["intake"]["plan_only"]
    markdown = cli("intake-batch", "report", key, *args, as_json=False)
    assert planned["approval"]["action_hash"] in markdown
    assert planned["plan_ref"] in markdown
    cli("approve", planned["run_id"], planned["approval"]["action_hash"])
    report = cli("intake-batch", "report", key, *args)
    assert report["counts"] == {"approved": 1}
    report = cli("intake-batch", "advance", key, *args)
    assert report["items"][0]["reason"] == "intake_plan_only"
    assert not report["items"][0]["rounds"][0]["jobs"]


def test_manifest_and_manual_override_validation(cli, tmp_path):
    prefix = ("intake-batch", "advance", "scorebook-demo", "--root", str(ROOT))
    assert "intake_batch_conflict" in cli(
        "intake-batch",
        "advance",
        "wrong-id",
        "--manifest",
        str(SAMPLE),
        "--root",
        str(ROOT),
        code=1,
    )
    assert "unexpected_intake_model" in cli(
        *prefix, "--manifest", str(SAMPLE), "--model", "fixed", code=1
    )
    cli(*prefix, "--manifest", str(SAMPLE))
    assert "invalid_intake_followup" in cli(*prefix, "--followup-item", "shared-points", code=1)
    malformed = tmp_path / "proposal.json"
    malformed.write_text("{}", encoding="utf-8")
    assert "invalid_proposal" in cli(
        *prefix,
        "--followup-item",
        "shared-points",
        "--followup-proposal",
        str(malformed),
        code=1,
    )
    malformed.write_bytes(b" " * (128 * 1024 + 1))
    assert "intake_manifest_limit" in cli("intake-batch", "check", str(malformed), code=1)
    assert "proposal_too_large" in cli(
        *prefix,
        "--followup-item",
        "shared-points",
        "--followup-proposal",
        str(malformed),
        code=1,
    )


def test_agent_batch_does_not_choose_a_provider_implicitly(cli, tmp_path, monkeypatch):
    monkeypatch.delenv("CONCURAGENT_MODEL", raising=False)
    manifest = json.loads(SAMPLE.read_bytes())
    manifest["group"] = "agent"
    for item in manifest["items"]:
        del item["proposal"], item["followup"]
    path = tmp_path / "agent.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    item = cli(
        "intake-batch",
        "advance",
        manifest["batch_id"],
        "--manifest",
        str(path),
        "--root",
        str(ROOT),
    )["items"][0]
    assert item["reason"] == "missing_intake_planner" and not item["rounds"]
