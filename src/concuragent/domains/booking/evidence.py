"""Pure evidence verifier and bounded loader for booking duplicate-submit checks."""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from concuragent.app.project_inspection import _plain, _root
from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest

from .contracts import (
    BASE_LIMITATIONS,
    EXPORT_FORMAT,
    LEGACY_CHECK_NAME,
    REQUIRED_ARTIFACT_ROLES,
    SCENARIO_ID,
    TARGET_CLAIM,
    TRUSTED_SOURCES,
    ArtifactRef,
    BookingEvidenceReview,
    BusinessEffect,
    Completeness,
    ReviewStatus,
    TrustedBookingExport,
)

__all__ = [
    "EXPORT_FORMAT",
    "LEGACY_CHECK_NAME",
    "MAX_ARTIFACT_BYTES",
    "MAX_REPORT_BYTES",
    "SCENARIO_ID",
    "TARGET_CLAIM",
    "TRUSTED_SOURCES",
    "BookingEvidenceReview",
    "load_booking_report",
    "verify_booking_evidence",
]

MAX_REPORT_BYTES: Final = 256 * 1024
MAX_ARTIFACT_BYTES: Final = 2 * 1024 * 1024
HEX64: Final = re.compile(r"^[0-9a-f]{64}$")


def _opt_int(value: int | None) -> str:
    return str(value) if value is not None else "缺失"


def _opt_bool(value: bool | None, yes: str, no: str) -> str:
    return "缺失" if value is None else (yes if value else no)


def _format_effect(effect: BusinessEffect) -> str:
    if not effect.terminal_collected:
        return "终态未收齐，不能判定最终生效"
    return (
        f"终态已收齐；SQL 团队数 {_opt_int(effect.team_count)}，"
        f"SQL 占位组 {_opt_int(effect.occupied_groups)}，"
        f"Redis 参与绑定 {_opt_bool(effect.redis_participant_bound, '已绑定', '未绑定')}，"
        f"Redis 占位 {_opt_int(effect.redis_slot_occupancy)}，"
        f"重复请求零 SQL {_opt_bool(effect.duplicate_sql_zero, '是', '否')}"
    )


def _effect_violations(effect: BusinessEffect) -> list[str]:
    if not effect.terminal_collected:
        return []
    rules = (
        (effect.team_count not in (None, 1), f"SQL 团队数为 {effect.team_count}（预期 1）"),
        (
            effect.occupied_groups not in (None, 1),
            f"SQL 占位组为 {effect.occupied_groups}（预期 1）",
        ),
        (effect.redis_participant_bound is False, "Redis 参与标记未绑定到成功记录"),
        (
            effect.redis_slot_occupancy not in (None, 1),
            f"Redis 占位计数为 {effect.redis_slot_occupancy}（预期 1）",
        ),
        (effect.duplicate_sql_zero is False, "重复提交未在进入 SQL 前被拦截"),
    )
    return [message for triggered, message in rules if triggered]


def _effect_missing(effect: BusinessEffect) -> list[str]:
    if not effect.terminal_collected:
        return ["终态未收齐，不能仅凭受理响应判定最终生效"]
    labels = (
        ("team_count", "SQL 团队数"),
        ("occupied_groups", "SQL 占位组"),
        ("redis_participant_bound", "Redis 参与标记"),
        ("redis_slot_occupancy", "Redis 占位计数"),
        ("duplicate_sql_zero", "重复请求零 SQL 核对"),
    )
    return [
        f"缺少最终业务效果字段：{label}" for name, label in labels if getattr(effect, name) is None
    ]


def _invalid_review(report_path: str, sha: str, reason: str) -> BookingEvidenceReview:
    return BookingEvidenceReview(
        report_path=report_path,
        report_sha256=sha,
        format_kind="invalid",
        status="insufficient_evidence",
        admission_summary="无法解析",
        effect_summary="无法解析",
        completeness="invalid",
        cleanup_status="missing",
        source_verified=False,
        version_matched=False,
        gaps=(reason,),
        limitations=BASE_LIMITATIONS,
    )


def _review_legacy(data: dict[str, object], report_path: str, sha: str) -> BookingEvidenceReview:
    checks = data.get("checks")
    if not isinstance(checks, list):
        return _invalid_review(report_path, sha, "历史报告缺少 checks 数组")
    match = next(
        (
            item
            for item in checks
            if isinstance(item, dict) and item.get("name") == LEGACY_CHECK_NAME
        ),
        None,
    )
    if match is None:
        return _invalid_review(report_path, sha, "未找到目标场景检查记录")
    passed, millis = match.get("passed"), match.get("milliseconds")
    if not isinstance(passed, bool):
        return _invalid_review(report_path, sha, "目标场景缺少布尔 passed 字段")
    duration = millis if type(millis) is int and millis >= 0 else None
    return BookingEvidenceReview(
        report_path=report_path,
        report_sha256=sha,
        format_kind="legacy_boolean",
        status="historical_record",
        admission_summary="缺失（仅历史布尔结果，无请求分类计数）",
        effect_summary="缺失（仅历史布尔结果，无终态 SQL / Redis 观测）",
        completeness="historical_only",
        cleanup_status="missing",
        source_verified=False,
        version_matched=False,
        legacy_passed=passed,
        legacy_milliseconds=duration,
        gaps=(
            "缺少当前项目 ID 与源码快照绑定",
            "缺少受信测试来源、任务 ID、套件版本与输入指纹",
            "缺少受理响应分类计数与最终业务效果原件",
            "缺少资源回收状态与原始附件 SHA-256 摘要",
        ),
        limitations=(
            "历史记录的 passed 仅反映旧报告导出时结果，不能作为当前版本验证结论。",
            *BASE_LIMITATIONS,
        ),
    )


def _build_export_review(
    export: TrustedBookingExport,
    report_path: str,
    sha: str,
    *,
    status: ReviewStatus,
    completeness: Completeness,
    source_verified: bool,
    version_matched: bool,
    gaps: tuple[str, ...],
) -> BookingEvidenceReview:
    counts = export.admission
    admission = (
        f"受理 {counts.accepted}/{counts.total}"
        f"（参与拒绝 {counts.rejected_participation}，限流 {counts.rate_limited}，"
        f"其他 {counts.other}）"
    )
    return BookingEvidenceReview(
        report_path=report_path,
        report_sha256=sha,
        format_kind="trusted_export",
        status=status,
        admission_summary=admission,
        effect_summary=_format_effect(export.effect),
        completeness=completeness,
        cleanup_status=export.cleanup,
        source_verified=source_verified,
        version_matched=version_matched,
        gaps=gaps,
        limitations=(*export.notes, *BASE_LIMITATIONS),
        artifacts=export.artifacts,
        task_id=export.task_id,
        suite_version=export.suite_version,
        snapshot_digest=export.snapshot_digest,
        input_fingerprint=export.input_fingerprint,
    )


def _artifact_gaps(
    artifacts: tuple[ArtifactRef, ...], verified_digests: dict[str, str] | None
) -> list[str]:
    gaps: list[str] = []
    missing_roles = sorted(REQUIRED_ARTIFACT_ROLES - {art.role for art in artifacts})
    if missing_roles:
        gaps.append("缺少必需原始附件角色：" + "、".join(missing_roles))
    if verified_digests is not None:
        for art in artifacts:
            actual = verified_digests.get(art.name)
            if actual is None:
                gaps.append(f"原始附件缺失：{art.name}")
            elif actual != art.sha256:
                gaps.append(f"原始附件摘要不匹配：{art.name}")
    return gaps


def _review_export(
    text: str,
    report_path: str,
    sha: str,
    *,
    expected_project_id: str,
    expected_snapshot: str | None,
    trusted_sources: frozenset[str],
    verified_artifact_digests: dict[str, str] | None,
) -> BookingEvidenceReview:
    try:
        export = TrustedBookingExport.model_validate_json(text)
    except ValidationError:
        return _invalid_review(report_path, sha, "受信证据导出格式校验失败")
    if export.scenario_id != SCENARIO_ID:
        return _invalid_review(report_path, sha, f"场景 ID 不匹配：{export.scenario_id}")

    source_ok = export.source_origin in trusted_sources
    project_ok = export.project_id == expected_project_id
    has_snap = expected_snapshot is not None
    snap_ok = has_snap and export.snapshot_digest == expected_snapshot
    version_ok = project_ok and snap_ok

    gaps: list[str] = []
    if not source_ok:
        gaps.append(f"运行来源未在受信清单内：{export.source_origin}")
    if not project_ok:
        gaps.append("报告所属项目 ID 与当前项目不一致")
    elif not has_snap:
        gaps.append("未提供当前快照摘要，无法核实报告是否对应当前版本")
    elif not snap_ok:
        gaps.append("报告快照摘要与当前项目快照不一致")

    tail = (
        *_effect_missing(export.effect),
        *_artifact_gaps(export.artifacts, verified_artifact_digests),
        *([] if export.cleanup == "verified" else [f"资源回收状态未核实：{export.cleanup}"]),
    )

    def finish(status: ReviewStatus, all_gaps: tuple[str, ...]) -> BookingEvidenceReview:
        complete: Completeness = (
            "complete" if not tail and status in {"satisfied", "violated"} else "incomplete"
        )
        return _build_export_review(
            export,
            report_path,
            sha,
            status=status,
            completeness=complete,
            source_verified=source_ok,
            version_matched=version_ok,
            gaps=all_gaps,
        )

    if export.execution_status != "completed":
        return finish(
            "execution_failed", (*gaps, f"测试执行未正常完成：{export.execution_status}", *tail)
        )
    if not project_ok or (has_snap and not snap_ok):
        return finish("version_mismatch", (*gaps, *tail))
    if not source_ok or not has_snap:
        return finish("insufficient_evidence", (*gaps, *tail))

    violations = [
        *(
            [f"同一申请被受理 {export.admission.accepted} 次（预期 1）"]
            if export.admission.accepted > 1
            else []
        ),
        *([f"存在未预期响应 {export.admission.other} 条"] if export.admission.other > 0 else []),
        *_effect_violations(export.effect),
    ]
    if violations:
        return finish("violated", (*violations, *tail))
    if export.admission.total == 0:
        gaps.append("请求总数为 0，未实际执行重复提交")
    elif export.admission.accepted == 0:
        gaps.append("受理次数为 0，未完成幂等受理验证")
    all_gaps = (*gaps, *tail)
    return finish("insufficient_evidence" if all_gaps else "satisfied", all_gaps)


def verify_booking_evidence(
    raw: bytes,
    *,
    report_path: str,
    expected_project_id: str,
    expected_snapshot: str | None = None,
    trusted_sources: frozenset[str] = TRUSTED_SOURCES,
    verified_artifact_digests: dict[str, str] | None = None,
) -> BookingEvidenceReview:
    """Validate a legacy boolean report or trusted v1 export without touching disk."""
    sha = digest(raw)
    if len(raw) > MAX_REPORT_BYTES:
        return _invalid_review(report_path, sha, "报告文件超出 256 KiB 上限")
    if expected_snapshot is not None and not HEX64.fullmatch(expected_snapshot):
        raise RunError("invalid_expected_snapshot")
    try:
        text = raw.decode("utf-8-sig")
        parsed = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _invalid_review(report_path, sha, "报告不是有效的 UTF-8 JSON")
    if not isinstance(parsed, dict):
        return _invalid_review(report_path, sha, "报告根节点必须是 JSON 对象")
    if parsed.get("format") == EXPORT_FORMAT:
        return _review_export(
            text,
            report_path,
            sha,
            expected_project_id=expected_project_id,
            expected_snapshot=expected_snapshot,
            trusted_sources=trusted_sources,
            verified_artifact_digests=verified_artifact_digests,
        )
    if "checks" in parsed:
        return _review_legacy(parsed, report_path, sha)
    return _invalid_review(report_path, sha, "未识别的预约证据报告格式")


def _safe_relative(relative_path: str) -> Path:
    normalized = relative_path.strip().replace("\\", "/")
    if not normalized or normalized.startswith("/") or ":" in normalized:
        raise RunError("只允许选择当前项目内的相对 JSON 路径")
    rel = Path(normalized)
    if any(part in {"", ".", ".."} or part.startswith(".") for part in rel.parts):
        raise RunError("报告路径超出允许范围")
    if rel.suffix.lower() != ".json":
        raise RunError("只支持读取 JSON 报告文件")
    return rel


def _read_bounded_file(root: Path, target: Path, limit: int) -> bytes:
    for parent in reversed(target.relative_to(root).parents):
        if parent.parts:
            _plain(root / parent)
    info = _plain(target)
    if not stat.S_ISREG(info.st_mode):
        raise RunError("报告路径不是普通文件")
    if info.st_size > limit:
        raise RunError("文件超出读取大小限制")
    with target.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise RunError("文件超出读取大小限制")
    return raw


def _verify_sibling_artifacts(root: Path, report_file: Path, raw: bytes) -> dict[str, str] | None:
    try:
        parsed = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, dict) or parsed.get("format") != EXPORT_FORMAT:
        return None
    items = parsed.get("artifacts")
    if not isinstance(items, list):
        return None
    digests: dict[str, str] = {}
    for entry in items:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if (
            not isinstance(name, str)
            or not name
            or "/" in name
            or "\\" in name
            or name in {".", ".."}
        ):
            continue
        try:
            blob = _read_bounded_file(root, report_file.parent / name, MAX_ARTIFACT_BYTES)
            digests[name] = digest(blob)
        except (OSError, RunError):
            continue
    return digests


def load_booking_report(
    project_root: Path,
    relative_path: str,
    *,
    expected_project_id: str | None = None,
    expected_snapshot: str | None = None,
    trusted_sources: frozenset[str] = TRUSTED_SOURCES,
) -> BookingEvidenceReview:
    """Safely load one user-selected JSON report under project_root and verify it."""
    root = _root(project_root)
    rel = _safe_relative(relative_path)
    target = root / rel
    try:
        raw = _read_bounded_file(root, target, MAX_REPORT_BYTES)
    except FileNotFoundError as exc:
        raise RunError("所选报告文件不存在") from exc
    except OSError as exc:
        raise RunError("无法读取所选报告文件") from exc
    project_key = expected_project_id or digest(os.path.normcase(str(root)).encode())
    siblings = _verify_sibling_artifacts(root, target, raw)
    return verify_booking_evidence(
        raw,
        report_path=rel.as_posix(),
        expected_project_id=project_key,
        expected_snapshot=expected_snapshot,
        trusted_sources=trusted_sources,
        verified_artifact_digests=siblings,
    )
