"""管理专用 Docker 实验室。只操作固定的 Compose 项目，不读取项目提供的服务地址。"""

import argparse
import json
import os
import secrets
import subprocess
import time
from pathlib import Path

from lab_lease import lease, setup_redis

from concuragent.infra.profiles import Project

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / "infra/lab"
ENV = ROOT / ".concuragent" / "lab.env"
MQ = "registry.cn-hangzhou.aliyuncs.com/xfg-studio/rabbitmq:3.12.9"


def initialize() -> None:
    ENV.parent.mkdir(exist_ok=True, mode=0o700)
    if not ENV.exists():
        lines = [
            f"{key}={secrets.token_hex(24)}"
            for key in ("LAB_DB_PASSWORD", "LAB_MQ_PASSWORD", "LAB_COOKIE", "LAB_REPLICA")
        ]
        if subprocess.run(["docker", "image", "inspect", MQ], capture_output=True).returncode == 0:
            lines.append(f"LAB_MQ_IMAGE={MQ}")
        with ENV.open("x", encoding="utf-8") as stream:
            ENV.chmod(0o600)
            stream.write("\n".join(lines) + "\n")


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


def bootstrap() -> None:
    if not sql("db2", "SHOW REPLICA STATUS;"):
        password = dict(line.split("=", 1) for line in ENV.read_text().splitlines())["LAB_REPLICA"][
            :32
        ]
        sql(
            "db1",
            f"CREATE USER IF NOT EXISTS 'lab_repl'@'%' IDENTIFIED BY '{password}';"
            f"ALTER USER 'lab_repl'@'%' IDENTIFIED BY '{password}';"
            "GRANT REPLICATION SLAVE ON *.* TO 'lab_repl'@'%';",
        )
        sql(
            "db2",
            f"CHANGE REPLICATION SOURCE TO SOURCE_HOST='db1', SOURCE_USER='lab_repl',"
            f"SOURCE_PASSWORD='{password}', GET_SOURCE_PUBLIC_KEY=1,SOURCE_AUTO_POSITION=1; START REPLICA;",
        )
    connect_redis()
    for node in ("mq2", "mq3"):
        if "rabbit@mq1" not in mq("eval", "rabbit_mnesia:cluster_nodes(all).", node=node):
            mq("stop_app", node=node)
            mq("join_cluster", "rabbit@mq1", node=node)
            mq("start_app", node=node)


def connect_redis() -> None:
    """Desktop 重启后地址可能变化。只重连原集群成员，绝不重置槽位。"""
    nodes = {
        f"redis{i}": compose("exec", "-T", f"redis{i}", "hostname", "-i") for i in range(1, 4)
    }
    tables = [redis("CLUSTER", "NODES", node=n).splitlines() for n in nodes]
    ids = [{line.split()[0] for line in rows} for rows in tables]
    if all(len(rows) == 1 and len(rows[0].split()) == 8 for rows in tables):
        redis("--cluster", "create", *(ip + ":6379" for ip in nodes.values()), "--cluster-yes")
        return
    if len(ids[0]) != 3 or not ids[0] == ids[1] == ids[2]:
        raise RuntimeError("inconsistent redis membership")
    for node in nodes:
        if "cluster_state:ok" not in redis("CLUSTER", "INFO", node=node).splitlines():
            for peer, ip in nodes.items():
                if node != peer:
                    redis("CLUSTER", "MEET", ip, "6379", node=node)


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


def create(scope: str) -> None:
    sql("db1", f"CREATE DATABASE {scope};")
    mq("add_vhost", scope)
    mq("set_permissions", "-p", scope, "caadmin", ".*", ".*", ".*")


def release(scope: str) -> None:
    sql("db1", f"DROP DATABASE IF EXISTS {scope};")
    redis("DEL", f"{scope}:status")
    mq("delete_vhost", scope)


def wait_ready() -> None:
    for _ in range(30):
        try:
            sql("db1", "SELECT 1;")
            sql("db2", "SELECT 1;")
            for i in (1, 2, 3):
                mq("eval", "rabbit:is_running().", node=f"mq{i}")
            return
        except RuntimeError:
            time.sleep(2)
    raise RuntimeError("lab startup timeout")


def smoke() -> None:
    check()
    run = secrets.token_hex(8)
    owned = []
    try:
        for name in ("orders", "booking"):
            project = Project.load(ROOT / f"configs/projects/{name}.toml")
            scope = project.namespace(run, "smoke")
            create(scope)
            owned.append(scope)
            sql(
                "db1",
                f"CREATE TABLE {scope}.sample (name VARCHAR(20));"
                f"INSERT INTO {scope}.sample VALUES ('{name}');",
            )
            if redis("SET", scope + ":status", name, "EX", "600") != "OK":
                raise RuntimeError("redis write failed")
            expression = (
                f'rabbit_amqqueue:declare(rabbit_misc:r(<<"{scope}">>,queue,<<"sample">>),'
                'true,false,[],none,<<"caadmin">>).'
            )
            mq("eval", expression)
        gtid = sql("db1", "SELECT @@GLOBAL.gtid_executed;")
        if sql("db2", f"SELECT WAIT_FOR_EXECUTED_GTID_SET('{gtid}',10);") != "0":
            raise RuntimeError("replication lag")
        for scope, name in zip(owned, ("orders", "booking"), strict=True):
            if sql("db2", f"SELECT name FROM {scope}.sample;") != name:
                raise RuntimeError("mysql isolation failed")
            if redis("GET", scope + ":status", node="redis3") != name:
                raise RuntimeError("redis isolation failed")
            queues = mq("list_queues", "-p", scope, "name", node="mq2")
            if "sample" not in queues.splitlines():
                raise RuntimeError("mq isolation failed")
            print(f"{name}: replica, key and queue verified")
    finally:
        for scope in owned:
            release(scope)


def main() -> None:
    parser = argparse.ArgumentParser(description="管理共享实验室，不操作已有业务容器")
    parser.add_argument(
        "command", choices=("up", "stop", "check", "smoke", "bindings", "acquire", "release")
    )
    parser.add_argument("--project", type=Path)
    parser.add_argument("--run")
    parser.add_argument("--trial")
    args = parser.parse_args()
    if args.command in {"bindings", "acquire", "release"}:
        if not (args.project and args.run and args.trial):
            parser.error("bindings requires --project --run --trial")
        project = Project.load(args.project)
        if args.command == "bindings":
            print(json.dumps(project.bindings(args.run, args.trial), indent=2))
        else:
            check()
            print(
                lease(
                    project,
                    args.run,
                    args.trial,
                    ENV.parent / "leases",
                    args.command == "release",
                    sql,
                    mq,
                    redis,
                )
            )
        return
    if args.command == "up":
        initialize()
        compose("up", "-d", "--pull", "missing", timeout=300)
        wait_ready()
        bootstrap()
        for path in (ENV.parent / "leases").glob("ca*.env"):
            data = dict(line.split("=", 1) for line in path.read_text().splitlines())
            if data.get("REDIS_USER") == path.stem and path.stem == data.get("LAB_SCOPE"):
                setup_redis(redis, path.stem, data["REDIS_PASSWORD"])
        for _ in range(20):
            try:
                check()
                return
            except RuntimeError:
                time.sleep(1)
        raise RuntimeError("cluster formation timeout")
    if args.command == "stop":
        compose("stop")
    elif args.command == "check":
        check()
    else:
        smoke()


if __name__ == "__main__":
    main()
