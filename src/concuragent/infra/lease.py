"""只在受管的本地实验室中分配项目账户，不把凭据写进版本库。"""

import base64
import hashlib
import os
import secrets
import subprocess
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path

from concuragent.infra.profiles import Project
from concuragent.storage.artifacts import publish

Control = Callable[..., str]


def _mq_exists(mq: Control, resource: str, name: str) -> bool:
    listing = mq("list_users") if resource == "user" else mq("list_vhosts", "name")
    return any(line.split()[:1] == [name] for line in listing.splitlines())


def _drop_mq(mq: Control, resource: str, name: str) -> None:
    try:
        mq("delete_" + resource, name)
    except RuntimeError:
        # 重试可能发生在操作已完成、收据未落盘时。只有读回确实不存在才能继续。
        if _mq_exists(mq, resource, name):
            raise


def _drop_acl(redis: Control, node: str, name: str) -> None:
    # redis-cli --raw 遇到服务器错误时也可能以 0 退出。
    if redis("ACL", "DELUSER", name, node=node) not in {"0", "1"}:
        raise RuntimeError("redis ACL deletion failed")


def _check_empty(project: Project, name: str, sql: Control, mq: Control, redis: Control) -> None:
    if "mysql" in project.services:
        occupied = sql(
            "db1",
            f"SELECT EXISTS(SELECT 1 FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='{name}') "
            f"OR EXISTS(SELECT 1 FROM mysql.user WHERE User='{name}');",
        )
        if occupied != "0":
            raise RuntimeError("mysql namespace not empty")
    if "rabbitmq" in project.services and (
        _mq_exists(mq, "user", name) or _mq_exists(mq, "vhost", name)
    ):
        raise RuntimeError("rabbitmq namespace not empty")
    if "redis" in project.services:
        for node in ("redis1", "redis2", "redis3"):
            if redis("ACL", "GETUSER", name, node=node) or redis(
                "--scan", "--pattern", name + ":*", node=node
            ):
                raise RuntimeError("redis namespace not empty")


def _drop(project: Project, name: str, sql: Control, mq: Control, redis: Control) -> None:
    if "rabbitmq" in project.services:
        _drop_mq(mq, "user", name)
        _drop_mq(mq, "vhost", name)
    if "redis" in project.services:
        for node in ("redis1", "redis2", "redis3"):
            _drop_acl(redis, node, name)
            for prefix in (name + ":", "redisson_unlock_latch:{" + name + ":"):
                keys = redis("--scan", "--pattern", prefix + "*", node=node).splitlines()
                for key in keys:
                    if not key.startswith(prefix):
                        raise RuntimeError("unexpected redis scan result")
                    if redis("UNLINK", key, node=node) not in {"0", "1"}:
                        raise RuntimeError("redis key deletion failed")
    if "mysql" in project.services:
        sql("db1", f"DROP USER IF EXISTS '{name}'@'%'; DROP DATABASE IF EXISTS {name};")


def password_hash(password: str) -> str:
    """RabbitMQ 默认 SHA-256 的盐化凭据；避免在进程参数传递明文。"""
    salt = os.urandom(4)
    return base64.b64encode(salt + hashlib.sha256(salt + password.encode()).digest()).decode()


def setup_redis(
    redis: Callable[..., str], name: str, password: str, rollback: ExitStack | None = None
) -> None:
    encoded = "#" + hashlib.sha256(password.encode()).hexdigest()
    for i in range(1, 4):
        result = redis(
            "ACL",
            "SETUSER",
            name,
            "reset",
            "on",
            encoded,
            f"~{name}:*",
            "+@read",
            "+@write",
            "-@dangerous",
            "+ping",
            "+info|replication",
            "+cluster|slots",
            "+cluster|shards",
            "+cluster|nodes",
            "+eval",
            "+evalsha",
            "+script|load",
            "+subscribe",
            "+unsubscribe",
            "+publish",
            "+spublish",
            "+ssubscribe",
            "+sunsubscribe",
            f"~redisson_lock__channel:{{{name}:*}}",
            f"&redisson_lock__channel:{{{name}:*}}",
            f"~redisson_unlock_latch:{{{name}:*}}:*",
            "-keys",
            "-scan",
            "-randomkey",
            node=f"redis{i}",
        )
        if result != "OK":
            raise RuntimeError("redis ACL setup failed")
        if rollback is not None:
            rollback.callback(_drop_acl, redis, f"redis{i}", name)


def lease(
    project: Project,
    run: str,
    trial: str,
    folder: Path,
    drop: bool,
    sql: Control,
    mq: Control,
    redis: Control,
) -> Path:
    values = project.bindings(run, trial)
    name = values["LAB_SCOPE"]
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / (name + ".env")
    pending = "".join(f"{k}={v}\n" for k, v in values.items()).encode() + b"LAB_PENDING=1\n"
    if path.is_file():
        existing = dict(line.split("=", 1) for line in path.read_text().splitlines())
        bound = {
            key: value
            for key, value in existing.items()
            if not key.endswith(("_USER", "_PASSWORD")) and key != "LAB_PENDING"
        }
        if bound != values:
            raise RuntimeError("lease configuration changed")
        if not drop:
            if "LAB_PENDING" in existing:
                raise RuntimeError("release incomplete lease before reacquiring")
            if "redis" in project.services:
                setup_redis(redis, name, existing["REDIS_PASSWORD"])
            return path
        publish(path, pending)
        _drop(project, name, sql, mq, redis)
        path.unlink()
        return path
    if drop:
        raise RuntimeError("no local lease for this scope")
    _check_empty(project, name, sql, mq, redis)
    # 首个远端写入前排他声明作用域；未完成的记录没有凭据，也不能被重新使用。
    with path.open("xb") as record:
        record.write(pending)
        record.flush()
        os.fsync(record.fileno())
    rollback = ExitStack()
    try:
        if "mysql" in project.services:
            dbpass = secrets.token_hex(16)
            sql("db1", f"CREATE DATABASE {name};")
            rollback.callback(sql, "db1", f"DROP DATABASE IF EXISTS {name};")
            sql("db1", f"CREATE USER '{name}'@'%' IDENTIFIED BY '{dbpass}';")
            rollback.callback(sql, "db1", f"DROP USER IF EXISTS '{name}'@'%';")
            sql(
                "db1",
                f"GRANT ALL ON {name}.* TO '{name}'@'%';",
            )
            values.update(MYSQL_USER=name, MYSQL_PASSWORD=dbpass)
        if "rabbitmq" in project.services:
            mqpass = secrets.token_hex(16)
            mq("add_vhost", name)
            rollback.callback(_drop_mq, mq, "vhost", name)
            mq("add_user", name, password_hash(mqpass), "--pre-hashed-password")
            rollback.callback(_drop_mq, mq, "user", name)
            mq("set_permissions", "-p", name, name, ".*", ".*", ".*")
            values.update(MQ_USER=name, MQ_PASSWORD=mqpass)
        if "redis" in project.services:
            password = secrets.token_hex(16)
            setup_redis(redis, name, password, rollback)
            values.update(REDIS_USER=name, REDIS_PASSWORD=password)
        publish(path, "".join(f"{k}={v}\n" for k, v in values.items()).encode())
    except BaseException as exc:
        rollback.close()
        if not isinstance(exc, (subprocess.TimeoutExpired, KeyboardInterrupt, SystemExit)):
            # 控制端未收到成功响应时，远端仍可能已写入，核验后才能抹掉归属。
            _check_empty(project, name, sql, mq, redis)
            path.unlink()
        raise
    rollback.pop_all()
    return path
