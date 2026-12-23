"""Pure text renderer for booking duplicate-submit evidence reviews."""

from concuragent.domains.booking.contracts import BookingEvidenceReview
from concuragent.domains.booking.runner import BookingRunRecord

STATUS_LABELS = {
    "historical_record": "历史记录 · 当前版本未验证",
    "version_mismatch": "版本不符 · 当前快照未验证",
    "insufficient_evidence": "已执行但证据不足 / 待对账",
    "execution_failed": "执行失败 · 未取得有效结论",
    "violated": "本次观察到违反",
    "satisfied": "本次业务断言满足",
}

COMPLETENESS_LABELS = {
    "historical_only": "仅历史布尔记录",
    "complete": "完整",
    "incomplete": "不完整",
    "invalid": "无效",
}

CLEANUP_LABELS = {
    "verified": "已核实",
    "pending": "待对账",
    "failed": "清理失败",
    "unknown": "未知",
    "missing": "缺失",
}


def render_booking_report(review: BookingEvidenceReview) -> str:
    """Format a BookingEvidenceReview with acceptance, effect, completeness, and cleanup split."""
    lines = [
        f"预约业务报告 · {STATUS_LABELS[review.status]}",
        f"测试目标：{review.target_claim}（{review.scenario_id}）",
        f"报告文件：{review.report_path}",
        f"报告摘要：{review.report_sha256}",
        f"来源校验：{'已核验受信来源' if review.source_verified else '未核验'}",
        f"版本绑定：{'匹配当前快照' if review.version_matched else '未匹配或未提供快照'}",
    ]
    if review.task_id:
        lines.append(f"任务标识：{review.task_id} · 套件 {review.suite_version or '未知'}")
    if review.snapshot_digest:
        lines.append(f"报告快照：{review.snapshot_digest}")
    if review.input_fingerprint:
        lines.append(f"输入指纹：{review.input_fingerprint}")
    if review.format_kind == "legacy_boolean" and review.legacy_passed is not None:
        outcome = "通过" if review.legacy_passed else "未通过"
        timing = (
            f" · 耗时 {review.legacy_milliseconds} ms"
            if review.legacy_milliseconds is not None
            else ""
        )
        lines.append(f"历史参考：当时记录为{outcome}{timing}（不计入当前版本完成数）")
    lines += [
        "",
        f"受理次数：{review.admission_summary}",
        f"最终业务效果：{review.effect_summary}",
        f"证据完整性：{COMPLETENESS_LABELS[review.completeness]}",
        f"资源回收：{CLEANUP_LABELS[review.cleanup_status]}",
    ]
    if review.artifacts:
        lines.append("原始附件：")
        for art in review.artifacts:
            lines.append(f"  · [{art.role}] {art.name} · {art.sha256}")
    if review.gaps:
        lines.append("")
        lines.append("缺失条件 / 阻断原因：")
        lines.extend(f"  · {gap}" for gap in review.gaps)
    lines.append("")
    lines.append("说明与限制：")
    lines.extend(f"  · {item}" for item in review.limitations)
    return "\n".join(lines)


def render_booking_run(record: BookingRunRecord) -> str:
    """Format a U4c booking run record without masking adapter_pending_verification."""
    lines = [
        "预约业务测试运行 · 适配待验（离线端口，不代表真实送测完成）",
        f"Run / Job：{record.run_id} / {record.job_id or '未取得作业号'}",
        f"计划摘要：{record.plan_digest}",
        f"请求标识：{record.request_id}",
        f"项目 ID：{record.project_id}",
        f"快照摘要：{record.snapshot_digest}",
        f"场景 / 环境 / 输入版本：{record.scenario_id} · {record.env_id} · {record.input_version}",
        f"清理范围：{record.cleanup_scope}",
        f"作业状态：{record.state} · 清理状态：{CLEANUP_LABELS[record.cleanup_state]}",
        f"适配状态：{record.adapter_status}",
    ]
    if record.last_error:
        lines.append(f"异常说明：{record.last_error}")
    if record.review is not None:
        lines += ["", render_booking_report(record.review)]
    else:
        lines.append("业务证据：尚未收集到有效导出报告（不冒充 RAPID 或通过结论）")
    return "\n".join(lines)
