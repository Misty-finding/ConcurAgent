"""只在受管的本地实验室中分配项目账户，不把凭据写进版本库。"""

import base64
import hashlib
import os
import secrets
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path

from concuragent.infra.profiles import Project
from concuragent.storage.artifacts import publish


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
            rollback.callback(redis, "ACL", "DELUSER", name, node=f"redis{i}")


def lease(
    project: Project,
    run: str,
    trial: str,
    folder: Path,
    drop: bool,
    sql: Callable[..., str],
    mq: Callable[..., str],
    redis: Callable[..., str],
) -> Path:
    values = project.bindings(run, trial)
    name = values["LAB_SCOPE"]
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / (name + ".env")
    if path.is_file():
        existing = dict(line.split("=", 1) for line in path.read_text().splitlines())
        if any(existing.get(k) != v for k, v in values.items()):
            raise RuntimeError("lease configuration changed")
        if not drop:
            if "redis" in project.services:
                setup_redis(redis, name, existing["REDIS_PASSWORD"])
            return path
        if "rabbitmq" in project.services:
            mq("delete_user", name)
            mq("delete_vhost", name)
        if "redis" in project.services:
            for i in range(1, 4):
                node = f"redis{i}"
                redis("ACL", "DELUSER", name, node=node)
                for prefix in (name + ":", "redisson_unlock_latch:{" + name + ":"):
                    keys = redis("--scan", "--pattern", prefix + "*", node=node).splitlines()
                    for key in keys:
                        if key.startswith(prefix):
                            redis("UNLINK", key, node=node)
        if "mysql" in project.services:
            sql("db1", f"DROP USER IF EXISTS '{name}'@'%'; DROP DATABASE IF EXISTS {name};")
        path.unlink()
        return path
    if drop:
        raise RuntimeError("no local lease for this scope")
    with ExitStack() as rollback:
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
            rollback.callback(mq, "delete_vhost", name)
            mq("add_user", name, password_hash(mqpass), "--pre-hashed-password")
            rollback.callback(mq, "delete_user", name)
            mq("set_permissions", "-p", name, name, ".*", ".*", ".*")
            values.update(MQ_USER=name, MQ_PASSWORD=mqpass)
        if "redis" in project.services:
            password = secrets.token_hex(16)
            setup_redis(redis, name, password, rollback)
            values.update(REDIS_USER=name, REDIS_PASSWORD=password)
        publish(path, "".join(f"{k}={v}\n" for k, v in values.items()).encode())
        rollback.pop_all()
        return path
