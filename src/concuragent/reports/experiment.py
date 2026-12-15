"""从不可变工件组合前后对照报告；不重新调用模型或 JVM。"""

import asyncio
from pathlib import Path
from typing import Any

from concuragent.app.control import patch
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.assertions import evaluate
from concuragent.domains.concurrency.contracts import Evidence
from concuragent.reports import business, diagnosis
from concuragent.reports.session import query
from concuragent.runtime.session import run_folder
from concuragent.storage.artifacts import digest, get


async def report(home: Path, key: str) -> dict[str, Any]:
    data = await query(home, key, "report")
    if "evidence_index" in data:
        return data
    objects = run_folder(home, key) / "objects"
    if "task" in data:
        return await asyncio.to_thread(business.compose, data, objects)
    runs = []
    for item in data["receipts"]:
        if item["tool"] != "experiment":
            continue
        raw = await asyncio.to_thread(get, objects, item["result_ref"])
        evidence = Evidence.model_validate_json(raw)
        if (
            evidence.snapshot != item["before"]
            or evidence.job_id != item["job_id"]
            or (evidence.contract_hash != digest(evidence.scenario.model_dump_json().encode()))
        ):
            raise RunError("experiment_mismatch")
        if evidence.outcome in {"passed", "violated"}:
            if evaluate(evidence.scenario, evidence.trials) != evidence.outcome:
                raise RunError("assertion_mismatch")
        runs.append(evidence.model_dump(mode="json"))
    data["experiments"] = runs
    data["patch"] = (
        await patch(home, key) if any(r["tool"] == "edit" for r in data["receipts"]) else ""
    )
    return data


def markdown(data: dict[str, Any]) -> str:
    if "evidence_index" in data:
        return diagnosis.markdown(data)
    if data.get("inspection"):
        return f"# 静态检查 · {data['status']}\n\n{data['answer']}\n\n{data['verification']}"
    if "task" in data:
        return business.markdown(data)
    lines = [
        f"# 计数器实验 · {data['status']}",
        "",
        f"Run: {data['run_id']} · {data['mode']} · {data['verification']}",
        f"模型请求：{data['real_requests']}；累计用量：{data['budget']['used']}。",
        "",
    ]
    if data["error"]:
        lines.append("停止原因：" + data["error"])
    for i, job in enumerate(data["experiments"], 1):
        lines.extend(
            [
                f"## 实验 {i} · {job['outcome']}",
                "",
                f"作业：{job['job_id']}；后端：{job['scenario']['backend']}；清理：{job['cleanup']}。",
                "",
                "源码快照：" + job["snapshot"],
                "",
                "JAR：" + job["jar_hash"],
                "",
                "契约：" + job["contract_hash"],
                "",
                "| 模式 | seed | 线程 | 完成 | 命中 | 终值 / 预期 | 裁定 |",
                "|---|---:|---:|---:|---:|---:|---|",
            ]
        )
        for t in job["trials"]:
            lines.append(
                f"| {t['mode']} | {t['seed']} | {t['threads']} | {t['completed']} | "
                f"{t['hits']} | {t['actual']} / 24 | {t['verdict']} |"
            )
        lines.extend(["", job["reason"], ""])
    if data["patch"]:
        lines.extend(["## 副本变更", "", "```diff", data["patch"].rstrip(), "```", ""])
    lines.extend(
        [
            "## 模型答复与独立审核",
            "",
            data.get("answer", ""),
            "",
            data.get("review", ""),
            "",
            "controlled 是测试钩子下的有界调度，不是线上缺陷概率。结果只覆盖本次输入和运行版本。",
        ]
    )
    return "\n".join(lines)
