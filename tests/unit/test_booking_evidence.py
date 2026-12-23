"""Unit tests for booking duplicate-submit evidence verification and rendering."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from concuragent.contracts.run import RunError
from concuragent.domains.booking.evidence import (
    EXPORT_FORMAT,
    LEGACY_CHECK_NAME,
    MAX_ARTIFACT_BYTES,
    MAX_REPORT_BYTES,
    SCENARIO_ID,
    load_booking_report,
    verify_booking_evidence,
)
from concuragent.reports.booking import render_booking_report
from concuragent.storage.artifacts import digest

PROJECT_A = digest(b"project-a")
PROJECT_B = digest(b"project-b")
SNAP_1 = digest(b"snapshot-1")
SNAP_2 = digest(b"snapshot-2")
INPUT_FP = digest(b"input-fp")


def _write_artifacts(directory: Path) -> list[dict[str, str]]:
    directory.mkdir(parents=True, exist_ok=True)
    specs = [
        ("responses.json", "raw_responses", b'{"accepted":1}'),
        ("sql.json", "sql_snapshot", b'{"team_count":1,"occupied_groups":1}'),
        ("redis.json", "redis_snapshot", b'{"participant":"bound","occupancy":1}'),
    ]
    refs: list[dict[str, str]] = []
    for name, role, content in specs:
        (directory / name).write_bytes(content)
        refs.append({"name": name, "role": role, "sha256": digest(content)})
    return refs


def _export(
    *,
    project_id: str = PROJECT_A,
    snapshot: str = SNAP_1,
    source_origin: str = "approved_isolated_runner",
    execution_status: str = "completed",
    scenario_id: str = SCENARIO_ID,
    admission: dict[str, int] | None = None,
    effect: dict[str, Any] | None = None,
    cleanup: str = "verified",
    artifacts: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "format": EXPORT_FORMAT,
        "scenario_id": scenario_id,
        "task_id": "task-001",
        "source_origin": source_origin,
        "suite_version": "booking-it@v1",
        "module": "server/lab-app",
        "project_id": project_id,
        "snapshot_digest": snapshot,
        "input_fingerprint": INPUT_FP,
        "started_at": "2026-12-23T10:00:00Z",
        "finished_at": "2026-12-23T10:00:06Z",
        "execution_status": execution_status,
        "admission": admission
        or {
            "total": 100,
            "accepted": 1,
            "rejected_participation": 90,
            "rate_limited": 9,
            "other": 0,
        },
        "effect": effect
        or {
            "terminal_collected": True,
            "team_count": 1,
            "occupied_groups": 1,
            "redis_participant_bound": True,
            "redis_slot_occupancy": 1,
            "duplicate_sql_zero": True,
        },
        "cleanup": cleanup,
        "artifacts": (
            artifacts
            if artifacts is not None
            else [
                {
                    "name": "responses.json",
                    "role": "raw_responses",
                    "sha256": digest(b'{"accepted":1}'),
                },
                {
                    "name": "sql.json",
                    "role": "sql_snapshot",
                    "sha256": digest(b'{"team_count":1,"occupied_groups":1}'),
                },
                {
                    "name": "redis.json",
                    "role": "redis_snapshot",
                    "sha256": digest(b'{"participant":"bound","occupancy":1}'),
                },
            ]
        ),
        "notes": ["synthetic test export"],
    }


def _raw(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


@pytest.mark.parametrize("passed", [True, False])
def test_legacy_boolean_report_stays_historical(passed: bool) -> None:
    payload = {
        "checks": [
            {"name": "unrelated", "passed": True, "milliseconds": 10},
            {"name": LEGACY_CHECK_NAME, "passed": passed, "milliseconds": 5978},
        ]
    }
    review = verify_booking_evidence(
        _raw(payload),
        report_path="tests/evidence/old.json",
        expected_project_id=PROJECT_A,
    )
    assert review.status == "historical_record"
    assert review.format_kind == "legacy_boolean"
    assert review.completeness == "historical_only"
    assert review.legacy_passed is passed
    assert review.legacy_milliseconds == 5978
    assert not review.source_verified and not review.version_matched
    assert review.cleanup_status == "missing"
    rendered = render_booking_report(review)
    assert "历史记录 · 当前版本未验证" in rendered
    assert ("当时记录为通过" if passed else "当时记录为未通过") in rendered
    assert "受理次数：" in rendered and "最终业务效果：" in rendered
    assert "证据完整性：" in rendered and "资源回收：" in rendered


def test_legacy_and_invalid_malformed_inputs() -> None:
    bad_utf8 = verify_booking_evidence(
        b"\xff\xfe", report_path="bad.json", expected_project_id=PROJECT_A
    )
    assert bad_utf8.format_kind == "invalid" and bad_utf8.status == "insufficient_evidence"

    oversized = verify_booking_evidence(
        b" " * (MAX_REPORT_BYTES + 1), report_path="big.json", expected_project_id=PROJECT_A
    )
    assert "256 KiB" in oversized.gaps[0]

    non_dict = verify_booking_evidence(
        b"[]", report_path="list.json", expected_project_id=PROJECT_A
    )
    assert non_dict.format_kind == "invalid"

    unknown = verify_booking_evidence(
        b'{"hello":"world"}', report_path="u.json", expected_project_id=PROJECT_A
    )
    assert unknown.format_kind == "invalid"

    bad_checks = verify_booking_evidence(
        b'{"checks":"nope"}', report_path="c.json", expected_project_id=PROJECT_A
    )
    assert "checks" in bad_checks.gaps[0]

    missing_target = verify_booking_evidence(
        _raw({"checks": [{"name": "other", "passed": True}]}),
        report_path="m.json",
        expected_project_id=PROJECT_A,
    )
    assert "未找到目标场景" in missing_target.gaps[0]

    non_bool = verify_booking_evidence(
        _raw({"checks": [{"name": LEGACY_CHECK_NAME, "passed": "yes"}]}),
        report_path="nb.json",
        expected_project_id=PROJECT_A,
    )
    assert "布尔 passed" in non_bool.gaps[0]

    bad_export = verify_booking_evidence(
        _raw({"format": EXPORT_FORMAT, "bad": True}),
        report_path="be.json",
        expected_project_id=PROJECT_A,
    )
    assert bad_export.format_kind == "invalid"

    wrong_scenario = verify_booking_evidence(
        _raw(_export(scenario_id="other.scenario")),
        report_path="ws.json",
        expected_project_id=PROJECT_A,
    )
    assert "场景 ID 不匹配" in wrong_scenario.gaps[0]

    with pytest.raises(RunError, match="invalid_expected_snapshot"):
        verify_booking_evidence(
            b"{}",
            report_path="s.json",
            expected_project_id=PROJECT_A,
            expected_snapshot="not-a-digest",
        )


def test_admission_balance_validation_rejects_mismatch() -> None:
    bad = _export(
        admission={
            "total": 100,
            "accepted": 1,
            "rejected_participation": 1,
            "rate_limited": 0,
            "other": 0,
        }
    )
    review = verify_booking_evidence(
        _raw(bad), report_path="bal.json", expected_project_id=PROJECT_A, expected_snapshot=SNAP_1
    )
    assert review.format_kind == "invalid" and review.status == "insufficient_evidence"


def test_satisfied_version_mismatch_untrusted_and_failed_cases() -> None:
    ok = verify_booking_evidence(
        _raw(_export()),
        report_path="ok.json",
        expected_project_id=PROJECT_A,
        expected_snapshot=SNAP_1,
    )
    assert ok.status == "satisfied"
    assert ok.completeness == "complete"
    assert ok.source_verified and ok.version_matched and ok.gaps == ()
    rendered = render_booking_report(ok)
    assert "本次业务断言满足" in rendered and "原始附件：" in rendered

    same_name_other_proj = verify_booking_evidence(
        _raw(_export(project_id=PROJECT_B)),
        report_path="other.json",
        expected_project_id=PROJECT_A,
        expected_snapshot=SNAP_1,
    )
    assert same_name_other_proj.status == "version_mismatch"
    assert not same_name_other_proj.version_matched

    snap_changed = verify_booking_evidence(
        _raw(_export(snapshot=SNAP_2)),
        report_path="snap.json",
        expected_project_id=PROJECT_A,
        expected_snapshot=SNAP_1,
    )
    assert snap_changed.status == "version_mismatch"

    no_snapshot = verify_booking_evidence(
        _raw(_export()),
        report_path="nosnap.json",
        expected_project_id=PROJECT_A,
        expected_snapshot=None,
    )
    assert no_snapshot.status == "insufficient_evidence"
    assert any("未提供当前快照摘要" in g for g in no_snapshot.gaps)

    untrusted = verify_booking_evidence(
        _raw(_export(source_origin="manual_claim")),
        report_path="untrusted.json",
        expected_project_id=PROJECT_A,
        expected_snapshot=SNAP_1,
    )
    assert untrusted.status == "insufficient_evidence" and not untrusted.source_verified

    failed = verify_booking_evidence(
        _raw(_export(execution_status="interrupted")),
        report_path="failed.json",
        expected_project_id=PROJECT_A,
        expected_snapshot=SNAP_1,
    )
    assert failed.status == "execution_failed"


def test_missing_terminal_cleanup_artifacts_and_zero_counts() -> None:
    no_terminal = verify_booking_evidence(
        _raw(
            _export(
                effect={
                    "terminal_collected": False,
                    "team_count": None,
                    "occupied_groups": None,
                    "redis_participant_bound": None,
                    "redis_slot_occupancy": None,
                    "duplicate_sql_zero": None,
                }
            )
        ),
        report_path="nt.json",
        expected_project_id=PROJECT_A,
        expected_snapshot=SNAP_1,
    )
    assert no_terminal.status == "insufficient_evidence"
    assert "终态未收齐" in no_terminal.effect_summary

    partial_effect = verify_booking_evidence(
        _raw(
            _export(
                effect={
                    "terminal_collected": True,
                    "team_count": 1,
                    "occupied_groups": None,
                    "redis_participant_bound": None,
                    "redis_slot_occupancy": 1,
                    "duplicate_sql_zero": None,
                }
            )
        ),
        report_path="pe.json",
        expected_project_id=PROJECT_A,
        expected_snapshot=SNAP_1,
    )
    assert partial_effect.status == "insufficient_evidence"
    assert "缺失" in partial_effect.effect_summary

    pending_cleanup = verify_booking_evidence(
        _raw(_export(cleanup="pending")),
        report_path="cl.json",
        expected_project_id=PROJECT_A,
        expected_snapshot=SNAP_1,
    )
    assert pending_cleanup.status == "insufficient_evidence"
    assert any("资源回收" in g for g in pending_cleanup.gaps)

    no_artifacts = verify_booking_evidence(
        _raw(_export(artifacts=[])),
        report_path="na.json",
        expected_project_id=PROJECT_A,
        expected_snapshot=SNAP_1,
    )
    assert no_artifacts.status == "insufficient_evidence"
    assert any("缺少必需原始附件角色" in g for g in no_artifacts.gaps)

    zero_total = verify_booking_evidence(
        _raw(
            _export(
                admission={
                    "total": 0,
                    "accepted": 0,
                    "rejected_participation": 0,
                    "rate_limited": 0,
                    "other": 0,
                }
            )
        ),
        report_path="z.json",
        expected_project_id=PROJECT_A,
        expected_snapshot=SNAP_1,
    )
    assert zero_total.status == "insufficient_evidence"

    zero_accepted = verify_booking_evidence(
        _raw(
            _export(
                admission={
                    "total": 10,
                    "accepted": 0,
                    "rejected_participation": 10,
                    "rate_limited": 0,
                    "other": 0,
                }
            )
        ),
        report_path="za.json",
        expected_project_id=PROJECT_A,
        expected_snapshot=SNAP_1,
    )
    assert zero_accepted.status == "insufficient_evidence"


def test_violations_detected_for_admission_and_effects() -> None:
    double_accept = verify_booking_evidence(
        _raw(
            _export(
                admission={
                    "total": 100,
                    "accepted": 2,
                    "rejected_participation": 90,
                    "rate_limited": 7,
                    "other": 1,
                }
            )
        ),
        report_path="dup.json",
        expected_project_id=PROJECT_A,
        expected_snapshot=SNAP_1,
    )
    assert double_accept.status == "violated"
    assert "本次观察到违反" in render_booking_report(double_accept)

    bad_effect = verify_booking_evidence(
        _raw(
            _export(
                effect={
                    "terminal_collected": True,
                    "team_count": 2,
                    "occupied_groups": 2,
                    "redis_participant_bound": False,
                    "redis_slot_occupancy": 2,
                    "duplicate_sql_zero": False,
                }
            )
        ),
        report_path="beff.json",
        expected_project_id=PROJECT_A,
        expected_snapshot=SNAP_1,
    )
    assert bad_effect.status == "violated"
    assert len(bad_effect.gaps) == 5


def test_load_booking_report_verifies_siblings_and_guards_paths(tmp_path: Path) -> None:
    proj = tmp_path / "booking"
    ev = proj / "tests" / "evidence"
    refs = _write_artifacts(ev)
    proj_id = digest(os.path.normcase(str(proj.resolve())).encode())

    report = ev / "current.json"
    report.write_bytes(_raw(_export(project_id=proj_id, artifacts=refs)))
    ok = load_booking_report(proj, "tests/evidence/current.json", expected_snapshot=SNAP_1)
    assert ok.status == "satisfied"

    # Missing artifact file on disk
    (ev / "redis.json").unlink()
    missing_art = load_booking_report(proj, "tests/evidence/current.json", expected_snapshot=SNAP_1)
    assert missing_art.status == "insufficient_evidence"
    assert any("原始附件缺失：redis.json" in g for g in missing_art.gaps)

    # Tampered artifact digest on disk
    (ev / "redis.json").write_bytes(b"tampered")
    tampered = load_booking_report(proj, "tests/evidence/current.json", expected_snapshot=SNAP_1)
    assert tampered.status == "insufficient_evidence"
    assert any("原始附件摘要不匹配：redis.json" in g for g in tampered.gaps)

    # Unsafe artifact name (traversal) and oversized artifact
    bad_refs = [
        {"name": "../secret.json", "role": "raw_responses", "sha256": digest(b"x")},
        refs[1],
        refs[2],
    ]
    report.write_bytes(_raw(_export(project_id=proj_id, artifacts=bad_refs)))
    unsafe = load_booking_report(proj, "tests/evidence/current.json", expected_snapshot=SNAP_1)
    assert unsafe.status == "insufficient_evidence"

    (ev / "big.json").write_bytes(b"x" * (MAX_ARTIFACT_BYTES + 1))
    big_refs = [
        {"name": "big.json", "role": "raw_responses", "sha256": digest(b"x")},
        refs[1],
        refs[2],
    ]
    report.write_bytes(_raw(_export(project_id=proj_id, artifacts=big_refs)))
    big = load_booking_report(proj, "tests/evidence/current.json", expected_snapshot=SNAP_1)
    assert big.status == "insufficient_evidence"

    # Non-json / traversal / missing / directory / oversized report
    for bad_path in ("../outside.json", "/abs/report.json", "tests/evidence/report.txt"):
        with pytest.raises(RunError):
            load_booking_report(proj, bad_path)
    with pytest.raises(RunError, match="不存在"):
        load_booking_report(proj, "tests/evidence/missing.json")
    with pytest.raises(RunError, match="普通文件"):
        (ev / "dir.json").mkdir()
        load_booking_report(proj, "tests/evidence/dir.json")
    (ev / "huge.json").write_bytes(b" " * (MAX_REPORT_BYTES + 1))
    with pytest.raises(RunError, match="大小限制"):
        load_booking_report(proj, "tests/evidence/huge.json")

    # Non-list artifacts and invalid json sibling check
    (ev / "badlist.json").write_text(
        json.dumps({"format": EXPORT_FORMAT, "artifacts": "not-a-list"}), encoding="utf-8"
    )
    assert load_booking_report(proj, "tests/evidence/badlist.json").format_kind == "invalid"
    (ev / "rawbad.json").write_bytes(b"{broken")
    assert load_booking_report(proj, "tests/evidence/rawbad.json").format_kind == "invalid"
