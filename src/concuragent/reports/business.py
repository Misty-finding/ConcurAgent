"""拼团锁单报告：只核对数据库快照、内容寻址对象及既定契约，不访问实验室。"""

from collections import Counter
from pathlib import Path
from typing import Any

from concuragent.contracts.plan import Experiment
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.business.contract import Result, qualify
from concuragent.infra.profiles import Project
from concuragent.storage.artifacts import digest, get

Json = dict[str, Any]
LIMITS = (
    "结论仅限本次版本、初态与驱动。通过表示本轮未观察到违反；"
    "MARK 只证明路径命中，不证明特定交错、线上概率或 JVM 内存竞争。"
)
CASES = {
    "original": "正常版本",
    "injected": "人工注入负对照（不代表原工程有缺陷）",
    "dirty": "脏初态无效环境对照",
}


def _load(objects: Path, data: Json, row: Json) -> Json:
    result = Result.model_validate_json(get(objects, row["result_ref"]))
    return describe(result, data["run_id"], data["task"]["business"], row)


def describe(result: Result, run_id: str, case: str, row: Json) -> Json:
    if (
        result.job_id != row["id"]
        or result.snapshot != row["snapshot"]
        or result.contract_hash != row["plan_hash"]
        or result.scenario.case != case
        or result.scenario.model_dump_json() != row["profile"]
        or row["kind"] != "business"
    ):
        raise RunError("experiment_mismatch")
    qualify(result)
    project = Project(
        lab=result.scenario.lab, project="group-buy", services=("mysql", "redis", "rabbitmq")
    )
    job = result.model_dump(mode="json")
    job["result_ref"] = row["result_ref"]
    for trial, sample in zip(job["trials"], result.trials, strict=True):
        if (
            sample.scope != project.namespace(run_id, sample.attempt_id)
            or sample.snapshot != result.snapshot
            or sample.contract_hash != result.contract_hash
        ):
            raise RunError("unbound_observation")
        obs = sample.data
        trial.update(
            verdict=(
                obs.verdict
                if (obs.background_verified and "unknown" not in (obs.stock, obs.reservation))
                else "invalid"
            ),
            threads=obs.threads,
            entry_hits=sum(m.startswith("CA_MARK entry ") for m in obs.marks),
            lock_hits=sum(m.startswith("CA_MARK lock ") for m in obs.marks),
        )
    return job


def _accepted(row: Json | None, item: Json, data: Json, objects: Path) -> Json:
    action = Experiment(hypothesis=item["hypothesis"])
    if (
        not row
        or row["state"] != "done"
        or row["snapshot"] != item["before"]
        or row["call_id"] != str(item["turn"])
        or row["result_ref"] != item["result_ref"]
        or row["plan_hash"] != item["suite"]
        or row["action_hash"] != digest((item["before"] + action.model_dump_json()).encode())
    ):
        raise RunError("experiment_mismatch")
    job = _load(objects, data, row)
    outcome = job["outcome"]
    if (
        item["exit_code"] != {"passed": 0, "violated": 1}.get(outcome, 2)
        or item["passed"] != (outcome == "passed")
        or item["tests_run"] != len(job["trials"])
    ):
        raise RunError("assertion_mismatch")
    job["hypothesis"] = item["hypothesis"]
    return job


def compose(data: Json, objects: Path) -> Json:
    records = data.pop("records")
    origin = revision = data["task"]["origin"]
    injected = data["task"]["business"] == "injected"
    if (origin != data["task"]["input_snapshot"]) != injected:
        raise RunError("revision_mismatch")
    runs: list[Json] = []
    used: set[tuple[str, str]] = set()
    changes = []
    for item in data["receipts"]:
        raw = get(objects, item["ref"])
        if item["before"] != revision or item["tool"] != "edit" and item["after"] != revision:
            raise RunError("revision_mismatch")
        if item["tool"] == "edit":
            if not runs or runs[0]["outcome"] != "violated":
                raise RunError("missing_failure_or_patch")
            changes.append(raw)
        elif item["tool"] == "experiment":
            job = _accepted(records.pop(item["job_id"], None), item, data, objects)
            if runs and job["contract_hash"] != runs[0]["contract_hash"]:
                raise RunError("contract_changed")
            if any(j["snapshot"] == revision for j in runs):
                raise RunError("duplicate_experiment")
            for t in job["trials"]:
                identities = {
                    ("scope", t["scope"]),
                    ("key", t["build"]["key"]),
                    ("jar", t["build"]["sha"]),
                }
                if not used.isdisjoint(identities):
                    raise RunError("reused_trial")
                used.update(identities)
            runs.append(job)
        revision = item["after"]

    # 取消或崩溃可能发生在 worker 完成和父帧收取之间。保留事实，不据此签收。
    uncollected = [_load(objects, data, r) for r in records.values() if r["state"] == "done"]
    result = "unverified"
    if runs and runs[-1]["snapshot"] == data["revision"] == revision:
        if runs[0]["outcome"] == "violated" and changes and origin != revision:
            if runs[-1]["outcome"] == "passed":
                result = "verified"
        elif not changes and runs[-1]["outcome"] == "passed":
            result = "not_reproduced"
    if data["status"] == "completed" and (
        records or result == "unverified" or data["verification"] != result
    ):
        raise RunError("assertion_mismatch")
    source = "none"
    if changes:
        source = "reference" if data["mode"] == "demo" else "agent"
        if source == "reference" and (not injected or revision != data["task"]["input_snapshot"]):
            raise RunError("revision_mismatch")
    return {
        **data,
        "experiments": runs,
        "uncollected": uncollected,
        "patch": "".join(changes),
        "patch_source": source,
        "recomputed": result,
        "limits": LIMITS,
    }


def triple(value: Json | None) -> str:
    if value is None:
        return "未执行"
    return f"({value['orders']}, {value['teams']}, {value['locks']})"


def _experiment(job: Json) -> list[str]:
    spec = job["scenario"]
    lines = [
        f"作业 {job['job_id']} · 工件 {job['result_ref']}",
        "",
        f"源码 {job['snapshot']} · 契约 {job['contract_hash']}",
        "",
        f"POST {spec['endpoint']} · 串行 2 次；并发 {spec['requests']} 次 / "
        f"{spec['threads']} 路，2 波，seed {spec['seed']}。",
        "",
        f"实验室 {spec['lab']} · Fixture {spec['fixture']} · 驱动 {spec['driver_hash']}",
        "",
        f"离线 Maven / JDK 17 镜像 {spec['image']} · 运行镜像 {spec['runtime']}",
        "",
        "### 静态定位与插桩",
        "",
    ]
    if sql := job["sql"]:
        lines.append(f"- Mapper {sql['sql_id']} · 动态 SQL {sql['dynamic']} · {sql['text_hash']}")
    for p in job["probes"]:
        lines.append(
            f"- {p['mark']} · {p['path']}:{p['line']} → {p['mapped_line']} · {p['source_hash']}"
        )
        for m in p["methods"]:
            fields = ", ".join(m["fields"]) or "无"
            calls = ", ".join(m["sites"]) or "无"
            lines.append(
                f"  - {m['owner']}.{m['method']}:{m['start']}–{m['end']} · "
                f"字段候选 {fields}；调用候选 {calls}"
            )
    lines.extend(["", "### 运行事实与逐轮重算", ""])
    for trial in job["trials"]:
        obs, build = trial["data"], trial["build"]
        responses = ", ".join(f"{k} × {n}" for k, n in Counter(obs["responses"]).items())
        lines.extend(
            [
                f"**{obs['mode']}** · {trial['verdict']} · {obs['elapsed_ms']} ms",
                "",
                f"- 试验 {trial['attempt_id']} · 命名空间 {trial['scope']} · "
                f"后台隔离已核验 {obs['background_verified']}",
                f"- group-buy-market-app 构建键 {build['key']} · 缓存 {build['cached']} · JAR {build['sha']}",
                f"- HTTP / 业务码：{responses or '无回执'}",
                f"- MARK：entry {trial['entry_hits']}，lock {trial['lock_hits']}，"
                f"入口线程 {trial['threads']}",
                f"- MySQL 主库 {triple(obs['initial'])} → {triple(obs['actual'])} · "
                f"GTID 副本 {obs['replica']}",
                f"- Redis stock={obs['stock']}，reservation={obs['reservation']}",
                "",
            ]
        )
    lines.append(
        f"程序判定：{job['outcome']} · 清理完成 {job['cleanup']} · 诊断 {job['reason'] or '无'}"
    )
    return lines


def markdown(data: Json) -> str:
    task = data["task"]
    pool = data["budget"]
    lines = [
        f"# 拼团锁单实验 · {CASES[task['business']]} · {data['status']}",
        "",
        f"Run {data['run_id']} · {task['created_at']} UTC · 目标：{task['prompt']}",
        "",
        f"原始输入 {task['input_snapshot']} · 实验起点 {task['origin']} · 最终版本 {data['revision']}",
        "",
        f"模型 {task['model']}（{data['mode']}）· 请求 {pool['dispatched']} 次，"
        f"其中外部请求 {data['real_requests']} 次 · 账本 Token {pool['used']}，"
        f"待对账预留 {pool['unknown']}。demo 为模拟用量。",
        "",
        "同用户 cf-user、同订单 CF0000000001，s01 / c01，商品 9890001，"
        "活动 100123，MQ fixture-unused。预期每次 200 0000；"
        "主库（订单、团队、锁定数）从 (0, 0, 0) 到 (1, 1, 1)，Redis 为 0 / leader。",
        "",
        f"父任务验证：{data['verification']} · 已收证据重算：{data['recomputed']} · "
        f"停止原因：{data['error'] or '无'}",
    ]
    for i, job in enumerate(data["experiments"], 1):
        lines.extend(["", f"## 实验 {i}", "", "待验证假设：" + job["hypothesis"], ""])
        lines.extend(_experiment(job))
    for job in data["uncollected"]:
        lines.extend(["", "## 后台已完成，父任务未收取（不计入验收）", ""])
        lines.extend(_experiment(job))
    if data["patch"]:
        title = (
            "离线参考逆向补丁（非自主修复）"
            if data["patch_source"] == "reference"
            else "Agent 补丁"
        )
        lines.extend(["", "## " + title, "", "~~~diff", data["patch"].rstrip(), "~~~"])
    lines.extend(
        [
            "",
            "## 模型答复与复核意见（非实验事实）",
            "",
            data["answer"],
            "",
            data["review"],
            "",
            data["limits"],
        ]
    )
    return "\n".join(lines)
