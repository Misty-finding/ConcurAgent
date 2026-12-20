"""单用户、单团队、目标三人的重复结算契约；只读按业务键限定的主库事实。"""

import re
from pathlib import Path

from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest

from ..business import project, review, source
from .catalog import Json

STATE = """SELECT l.order_id,l.team_id,l.status,g.lock_count,g.complete_count,g.target_count,g.status,
(SELECT COUNT(*) FROM notify_task n WHERE n.team_id=g.team_id AND n.activity_id=g.activity_id),
UNIX_TIMESTAMP(g.valid_start_time),UNIX_TIMESTAMP(g.valid_end_time)
FROM group_buy_order_list l JOIN group_buy_order g ON g.team_id=l.team_id
WHERE l.user_id='cf-user' AND l.out_trade_no='CF0000000001' AND l.activity_id=100123
AND g.activity_id=100123 AND l.source='s01' AND l.channel='c01';"""


def contract(work: Path) -> None:
    for path, terms in {
        source.ENTRY: ("settlement_market_pay_order", "getOutTradeTime()"),
        source.REPO: (
            "@Transactional",
            "updateOrderStatus2COMPLETE",
            "updateAddCompleteCount",
            "ResponseCode.UPDATE_ZERO",
        ),
        project.LIST_XML: (
            'id="updateOrderStatus2COMPLETE"',
            "out_trade_no = #{outTradeNo}",
            "user_id = #{userId}",
        ),
        source.XML: ("complete_count = complete_count + 1", "complete_count < target_count"),
    }.items():
        text = (work / path).read_text("utf8")
        if not all(term in text for term in terms):
            raise RunError("settlement_contract_drift")


def initial(state: str) -> int:
    row = state.split()
    if (
        len(row) != 10
        or not re.fullmatch("[0-9]{12}", row[0])
        or not re.fullmatch("[0-9]{8}", row[1])
        or row[2:8] != ["0", "1", "0", "3", "0", "0"]
        or int(row[9]) <= int(row[8]) + 1
    ):
        raise RunError("invalid_pending_order")
    return (int(row[8]) + 1) * 1000


def inputs(raw: Json, attempt: str) -> str:
    ts = initial(raw["pending"])
    if raw["paid_at"] != ts:
        raise RunError("settlement_input_changed")
    uid, code, msg = raw["setup"].split()
    record = raw["setup_interval"].split()
    if (
        not re.fullmatch("[0-9a-f]{32}", uid)
        or [code, msg] != ["200", "0000"]
        or record[:3] != ["CA_INTERVAL", attempt, uid]
        or int(record[3]) <= 0
        or int(record[4]) >= int(record[5])
        or record[6:] != [review.BODY_HASH, "200", "-", "/api/v1/gbm/trade/lock_market_pay_order"]
        or any(int(r.split()[4]) < int(record[5]) or r.split()[2] == uid for r in raw["intervals"])
    ):
        raise RunError("invalid_setup")
    return digest(
        (
            '{"userId":"cf-user","source":"s01","channel":"c01","outTradeNo":"CF0000000001","outTradeTime":'
            + str(ts)
            + "}"
        ).encode()
    )


def result(raw: Json, replies: list[str]) -> Json:
    before, after = raw["pending"].split(), raw["settled"].split()
    if (
        len(after) != 10
        or before[:2] != after[:2]
        or before[8:] != after[8:]
        or after[2:4] != ["1", "1"]
        or after[5] != "3"
        or "200 0000" not in replies
    ):
        raise RunError("invalid_settlement")
    return dict(
        order_id=after[0],
        team_id=after[1],
        order_status=int(after[2]),
        complete_delta=int(after[4]) - int(before[4]),
        team_status=int(after[6]),
        notifications=int(after[7]),
    )
