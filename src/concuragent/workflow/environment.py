"""Read-only capability probes and receipts for the operator-started shared lab."""

import re
import subprocess
import sys
from asyncio import to_thread
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from concuragent.contracts.workflow import EnvironmentPlan, WorkflowModel
from concuragent.storage.artifacts import digest
from concuragent.storage.workflow import OperationState, WorkflowStore

_ROOT = Path(__file__).resolve().parents[3]
_IMAGE = "concuragent-maven:17"
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")


class LabProbeResult(WorkflowModel):
    status: Literal["ok", "blocked"]
    reasons: tuple[str, ...] = ()
    image_digest: str | None = None


class EnvironmentReceipt(WorkflowModel):
    op_id: str
    input_hash: str
    state: OperationState
    result_ref: str | None = None
    reasons: tuple[str, ...] = ()


def probe_capabilities(
    image: str = _IMAGE,
    image_digest: str | None = None,
    *,
    docker_cmd: str = "docker",
) -> LabProbeResult:
    """Check the Linux daemon and local image ID without pulling or starting anything."""

    def inspect(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [docker_cmd, *args], capture_output=True, encoding="utf-8", errors="replace", timeout=10
        )

    reason = "docker_daemon_unavailable"
    try:
        daemon = inspect("info", "--format", "{{.OSType}}")
        if daemon.returncode == 0:
            reason = "docker_linux_required"
            if daemon.stdout.strip() == "linux":
                reason = "target_image_unavailable"
                local = inspect("image", "inspect", "--format", "{{.Id}}", "--", image)
                if local.returncode == 0:
                    actual = local.stdout.strip()
                    if not _IMAGE_ID.fullmatch(actual):
                        reason = "target_image_digest_unavailable"
                    elif image_digest is not None and actual != image_digest:
                        reason = "target_image_digest_mismatch"
                    elif inspect("compose", "version").returncode != 0:
                        reason = "docker_compose_unavailable"
                    else:
                        return LabProbeResult(status="ok", image_digest=actual)
    except FileNotFoundError:
        reason = "docker_cli_missing"
    except subprocess.TimeoutExpired:
        reason = "docker_probe_timeout"
    except (OSError, ValueError):
        reason = "docker_probe_unavailable"
    return LabProbeResult(status="blocked", reasons=(reason,))


def _execute_lab(plan: EnvironmentPlan) -> None:
    # The CLI's "up" also starts containers. Invoke only the shared bootstrap/check functions,
    # in the repository cwd expected by infra.lab. Do not publish subprocess logs or credentials.
    code = "from scripts.lab import bootstrap, check; "
    code += "bootstrap(); check()" if plan.bootstrap_required else "check()"
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=_ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=300,
    )


async def bootstrap_lab(
    env_plan: EnvironmentPlan,
    store: WorkflowStore,
    run_id: str,
    task_id: str,
    *,
    executor: Callable[[EnvironmentPlan], str | None] = _execute_lab,
) -> EnvironmentReceipt:
    input_hash = digest(env_plan.model_dump_json().encode("utf-8"))
    receipt = await store.record_operation(run_id, task_id, "environment_bootstrap", input_hash)
    refs = {"op_id": receipt.op_id, "input_hash": input_hash}
    if receipt.state == "pending":
        await store.update_operation(receipt.op_id, "running")
        await store.append_event(
            run_id, "environment", task_id, "environment_bootstrap", "running", refs
        )
        try:
            result_ref = await to_thread(executor, env_plan)
        except Exception:
            receipt = await store.update_operation(receipt.op_id, "failed")
        else:
            receipt = await store.update_operation(receipt.op_id, "done", result_ref=result_ref)
        event_type = "environment_bootstrap"
    else:
        event_type = "environment_bootstrap_replay"
    reasons = () if receipt.state == "done" else (f"environment_bootstrap_{receipt.state}",)
    await store.append_event(
        run_id,
        "environment",
        task_id,
        event_type,
        receipt.state,
        {**refs, "result_ref": receipt.result_ref, "reasons": reasons},
    )
    return EnvironmentReceipt(
        op_id=receipt.op_id,
        input_hash=input_hash,
        state=receipt.state,
        result_ref=receipt.result_ref,
        reasons=reasons,
    )
