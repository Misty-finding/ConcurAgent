"""共享实验室受信控制端，始终从主仓根目录启动。"""

import os
import subprocess
from pathlib import Path

ROOT = Path.cwd()
LAB = ROOT / "infra/lab"
ENV = ROOT / ".concuragent" / "lab.env"


def compose(*args: str, stdin: str = "", timeout: int = 60) -> str:
    cmd = ["docker", "compose", "--env-file", str(ENV), "-f", str(LAB / "compose.yaml"), *args]
    result = subprocess.run(
        cmd,
        input=stdin,
        capture_output=True,
        timeout=timeout,
        encoding="utf-8",
        errors="replace",
        env={k: v for k, v in os.environ.items() if not k.startswith(("LAB_", "COMPOSE_"))},
    )
    if result.returncode:
        raise RuntimeError(f"lab {args[0]} failed: {result.stderr[:300]}")
    return result.stdout.strip()


def sql(service: str, statement: str) -> str:
    return compose(
        "exec",
        "-T",
        service,
        "sh",
        "-ec",
        'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql -N -B',
        stdin=statement,
    )


def redis(*args: str, node: str = "redis1") -> str:
    return compose("exec", "-T", node, "redis-cli", "--raw", "-c", *args)


def mq(*args: str, node: str = "mq1") -> str:
    return compose("exec", "-T", node, "rabbitmqctl", "-q", *args)


def check() -> None:
    states = sql(
        "db2",
        "SELECT SERVICE_STATE FROM performance_schema.replication_connection_status "
        "UNION ALL SELECT SERVICE_STATE FROM performance_schema.replication_applier_status;",
    )
    if states.splitlines() != ["ON", "ON"] or sql("db2", "SELECT @@read_only;") != "1":
        raise RuntimeError("mysql replica not ready")
    for i in (1, 2, 3):
        info = redis("CLUSTER", "INFO", node=f"redis{i}").splitlines()
        if not {"cluster_state:ok", "cluster_slots_ok:16384", "cluster_size:3"}.issubset(info):
            raise RuntimeError("redis cluster not ready")
    nodes = mq("eval", "rabbit_mnesia:cluster_nodes(running).")
    if not all(f"rabbit@mq{i}" in nodes for i in (1, 2, 3)):
        raise RuntimeError("rabbitmq cluster not ready")
    print("MySQL primary + replica ON; Redis 3 masters / 16384 slots; RabbitMQ 3 running")
