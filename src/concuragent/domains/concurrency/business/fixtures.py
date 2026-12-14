"""只从已审核的 2-27 快照提取 DDL，绝不执行项目提供的脚本。"""

import re
import subprocess
from pathlib import Path

from concuragent.contracts.run import RunError
from concuragent.infra import lab
from concuragent.infra.lease import lease
from concuragent.infra.profiles import Project
from concuragent.storage.artifacts import digest

from .maven import ASSETS
from .oracle import Replica

PROJECT = lab.ROOT / "configs/projects/group-buy.toml"
LEASES = lab.ENV.parent / "leases"
SCHEMA = "docs/dev-ops/sql-bak/2-27-group_buy_market.sql"
DDL_HASH = "3a34957d62eb890c7cb8de562d2fa641b780312a79df13f81cb3812a2a50703a"
OBSERVE = """SELECT
(SELECT COUNT(*) FROM group_buy_order_list
 WHERE user_id='cf-user' AND out_trade_no='CF0000000001' AND status=0),
COUNT(*), COALESCE(SUM(lock_count),0) FROM group_buy_order;"""
DIRTY = """INSERT INTO group_buy_order
(team_id,activity_id,source,channel,original_price,deduction_price,pay_price,target_count,
complete_count,lock_count,status,valid_start_time,valid_end_time)
VALUES ('dirty',100123,'s01','c01',100,20,80,3,0,1,0,NOW(),NOW()+INTERVAL 1 HOUR);"""


def fixture(work: Path) -> str:
    data = (work / SCHEMA).read_text("utf8")
    if digest(data.encode()) != DDL_HASH:
        raise RunError("schema_drift")
    tables = re.findall(r"^CREATE TABLE .*?^\) ENGINE=.*?;", data, re.M | re.S)
    if len(tables) != 10:
        raise RunError("schema_incomplete")
    return "\n".join(
        [
            *tables,
            (ASSETS / "compat-v1.sql").read_text("utf8"),
            (ASSETS / "seed-v1.sql").read_text("utf8"),
        ]
    )


TEAM = """SELECT team_id FROM group_buy_order_list
WHERE user_id='cf-user' AND out_trade_no='CF0000000001' AND status=0;"""


def reservation(name: str) -> tuple[str, str]:
    team = query(name, TEAM)
    if not team:
        return ("absent", "absent")
    if not re.fullmatch(r"[0-9]{8}", team):
        raise RunError("invalid_team")
    key = f"{name}:group_buy_market_team_stock:v2:{{100123_{team}}}"
    stock = lab.redis("GET", key)
    token = lab.redis("GET", key + ":reservation:CF0000000001")
    if (stock and not stock.isdecimal()) or token not in {"", "leader", "1"}:
        raise RunError("redis_unreadable")
    return stock or "absent", token or "absent"


def replica() -> Replica:
    try:
        gtid = lab.sql("db1", "SELECT @@GLOBAL.gtid_executed;")
        if not re.fullmatch("[0-9a-fA-F,:-]+", gtid):
            return "unavailable"
        ack = lab.sql("db2", f"SELECT WAIT_FOR_EXECUTED_GTID_SET('{gtid}',3);")
        if ack == "0":
            return "caught_up"
        return "lag" if ack == "1" else "unavailable"
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return "unavailable"


def allocate(run: str, attempt: str, drop: bool = False) -> Path:
    return lease(Project.load(PROJECT), run, attempt, LEASES, drop, lab.sql, lab.mq, lab.redis)


def scope(run: str, attempt: str) -> str:
    return Project.load(PROJECT).namespace(run, attempt)


def initialize(work: Path, name: str, *, dirty: bool = False) -> None:
    statement = fixture(work) + ("\n" + DIRTY if dirty else "")
    query(name, statement)


def query(name: str, statement: str) -> str:
    if not re.fullmatch(r"ca[0-9a-f]{24}", name):
        raise RunError("invalid_namespace")
    try:
        return lab.sql("db1", f"USE {name};\n{statement}")
    except RuntimeError as exc:
        raise RunError("database_error") from exc
