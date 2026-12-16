"""在受管副本上确认构建根与运行模块，只把必要源码窗口交给决策端。"""

import os
from pathlib import Path
from xml.etree import ElementTree

from concuragent.contracts.run import RunError
from concuragent.workspace.copy import materialize

from . import source

FOCUS = {
    source.ENTRY: "lockMarketPayOrder(",
    source.LOCK: "repository.lockOutTradeNo(",
    source.REPO: "queryMarketPayOrderEntityByOutTradeNo(",
    source.XML: 'id="updateAddLockCount"',
}


def native(path: Path) -> Path:
    """深层 Maven 包名在 Windows 上可能超过 MAX_PATH；只转换本地文件访问路径。"""
    if os.name != "nt":
        return path
    name = str(path.resolve())
    if name.startswith("\\\\?\\"):
        return Path(name)
    if name.startswith("\\\\"):
        name = "UNC\\" + name[2:]
    return Path("\\\\?\\" + name)


SETTLE = source.LOCK.replace("lock/TradeLock", "settlement/TradeSettlement")
LIST_XML = source.XML.replace("group_buy_order_mapper", "group_buy_order_list_mapper")


def focus(matrix: str | None) -> dict[str, str]:
    if matrix == "settlement":
        return {
            source.ENTRY: "settlementMarketPayOrder(",
            SETTLE: "settlementMarketPayOrder(",
            source.REPO: "NotifyTaskEntity settlementMarketPayOrder(",
            source.XML: 'id="updateAddCompleteCount"',
            LIST_XML: 'id="updateOrderStatus2COMPLETE"',
        }
    return FOCUS


def windows(work: Path, matrix: str | None = None) -> dict[str, tuple[int, int]]:
    ranges = {}
    for path, symbol in focus(matrix).items():
        lines = (work / path).read_text("utf8").splitlines()
        anchor = next((i for i, line in enumerate(lines, 1) if symbol in line), None)
        if not anchor:
            raise RunError("business_source_drift")
        ranges[path] = (max(1, anchor - 5), min(len(lines), anchor + 30))
    return ranges


def prepare(root: Path, work: Path, inject: bool) -> tuple[str, str]:
    root, work = native(root), native(work)
    original = materialize(root, work, maven=True)
    try:
        pom = ElementTree.parse(work / "pom.xml")
        app = ElementTree.parse(work / "group-buy-market-app/pom.xml")
    except (ElementTree.ParseError, FileNotFoundError) as exc:
        raise RunError("invalid_maven_project") from exc
    if (
        pom.findtext("{*}artifactId") != "group-buy-market"
        or "group-buy-market-app" not in [m.text for m in pom.findall("{*}modules/{*}module")]
        or app.findtext("{*}artifactId") != "group-buy-market-app"
        or app.findtext(".//{*}mainClass") != "cn.bugstack.Application"
    ):
        raise RunError("invalid_maven_project")
    windows(work)
    if inject:
        source.inject(work)
    return original, materialize(work)
