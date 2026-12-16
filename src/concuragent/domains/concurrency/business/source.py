"""固定的业务入口、负对照与 SQL 定位。只在冻结副本注入负对照。"""

from pathlib import Path
from xml.etree import ElementTree

from concuragent.contracts.plan import Edit
from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest
from concuragent.tools.edit import prepare

from ..contracts import Contract

APP = "group-buy-market-app/src/main/"
ENTRY = "group-buy-market-trigger/src/main/java/cn/bugstack/trigger/http/MarketTradeController.java"
LOCK = (
    "group-buy-market-domain/src/main/java/cn/bugstack/domain/trade/service/lock/"
    "TradeLockOrderService.java"
)
REPO = (
    "group-buy-market-infrastructure/src/main/java/cn/bugstack/infrastructure/"
    "adapter/repository/TradeRepository.java"
)
XML = APP + "resources/mybatis/mapper/group_buy_order_mapper.xml"
ANCHOR = "if (null == groupBuyOrderListRes) return null;"
# 锁内命中已存在订单时错误地再次占位。串行重试在控制器提前返回，不进入此分支。
DEFECT = ANCHOR + """
        if (redisService.getLock(OUT_TRADE_LOCK_KEY_PREFIX + outTradeNo).isHeldByCurrentThread()) {
            groupBuyOrderDao.updateAddLockCount(groupBuyOrderListRes.getTeamId());
        }"""


def inject(work: Path) -> None:
    path, data, _ = prepare(work.resolve(), Edit(path=REPO, old=ANCHOR, new=DEFECT))
    path.write_bytes(data)


def repair() -> Edit:
    return Edit(path=REPO, old=DEFECT, new=ANCHOR)


class Statement(Contract):
    sql_id: str = "updateAddLockCount"
    text_hash: str
    dynamic: bool


def mapper(content: str, sql_id: str = "updateAddLockCount") -> Statement:
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError as exc:
        raise RunError("invalid_mapper") from exc
    namespace = "cn.bugstack.infrastructure.dao.IGroupBuyOrderDao"
    if root.tag != "mapper" or root.get("namespace", namespace) != namespace:
        raise RunError("invalid_mapper")
    statements = [n for n in root if n.get("id") == sql_id]
    if len(statements) != 1 or statements[0].tag != "update":
        raise RunError("missing_mapper")
    node = statements[0]
    # CDATA 中的文本替换和自定义脚本语言也不能当成已绑定的静态 SQL。
    dynamic = bool(len(node)) or "${" in (node.text or "") or "lang" in node.attrib
    if not dynamic and not (node.text or "").strip():
        raise RunError("missing_mapper")
    return Statement(sql_id=sql_id, text_hash=digest(ElementTree.tostring(node)), dynamic=dynamic)
