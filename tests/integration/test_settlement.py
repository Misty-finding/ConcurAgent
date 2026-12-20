"""按订单及团队复核结算，不接受不同订单或错误时间的收据。"""

import pytest

from concuragent.domains.concurrency.business import project, review, source
from concuragent.domains.concurrency.study import runner, settlement
from concuragent.reports.experiment import markdown
from tests.integration import test_matrix

market = test_matrix.market
lab = test_matrix.lab


@pytest.mark.parametrize(
    "case", ["single", "serial_duplicate", "wrong_order", "time", "notification"]
)
async def test_settlement_receipts(lab, monkeypatch, tmp_path, case):
    root, _, sent, cleaned, _ = lab
    entry = root / source.ENTRY
    entry.write_bytes(
        entry.read_bytes().rstrip()[:-1]
        + b" void settlementMarketPayOrder(){ service.settlementMarketPayOrder(); } } //settlement_market_pay_order getOutTradeTime()"
    )
    service = root / project.SETTLE
    service.parent.mkdir(parents=True)
    service.write_text(
        "class TradeSettlementOrderService { void settlementMarketPayOrder(){ repo.settlementMarketPayOrder(); } }"
    )
    repo = root / source.REPO
    repo.write_bytes(
        repo.read_bytes()
        + b"\nclass Orders { @Transactional NotifyTaskEntity settlementMarketPayOrder(){ dao.updateOrderStatus2COMPLETE(); dao.updateAddCompleteCount(); return null; } } //ResponseCode.UPDATE_ZERO"
    )
    (root / source.XML).write_text(
        '<mapper><update id="updateAddLockCount">old</update><update id="updateAddCompleteCount">'
        "<![CDATA[set complete_count = complete_count + 1 where complete_count < target_count]]></update></mapper>"
    )
    (root / project.LIST_XML).write_text(
        '<mapper><update id="updateOrderStatus2COMPLETE">where out_trade_no = #{outTradeNo} and user_id = #{userId}</update></mapper>'
    )

    def simulate(folder, stage, bundle, plan, slot, attempt, phase):
        sent.append(attempt)
        raw = test_matrix.observation(folder, slot, attempt, 1)
        uid = attempt
        raw.update(
            setup=f"{uid} 200 0000",
            setup_interval=f"CA_INTERVAL {attempt} {uid} 1 1 5 {review.BODY_HASH} 200 - /api/v1/gbm/trade/lock_market_pay_order",
            pending="111111111111 22222222 0 1 0 3 0 0 100 300",
            paid_at=101000,
            settled="111111111111 22222222 1 1 1 3 0 0 100 300",
        )
        h = settlement.inputs(raw, attempt)
        raw["driver"] = raw["driver"].replace(" lock ", " settlement ")
        raw["intervals"] = [
            i.replace("lock_market", "settlement_market").replace(review.BODY_HASH, h)
            for i in raw["intervals"]
        ]
        if case == "time":
            raw["paid_at"] += 1
        if case == "wrong_order":
            raw["settled"] = raw["settled"].replace("22222222", "33333333")
        if case == "serial_duplicate":
            raw["settled"] = raw["settled"].replace("1 1 1 3", "1 1 2 3")
        if case == "notification":
            raw["settled"] = raw["settled"].replace("3 0 0", "3 0 1")
        return raw

    monkeypatch.setattr(runner, "drive", simulate)
    _, data = await test_matrix.launch(tmp_path / "home", lab, repeats=1, target="settlement")
    (job,) = data["experiments"]
    assert "重复结算" in markdown(data) and cleaned == sent
    if case == "single":
        assert data["recomputed"] == "not_reproduced" and len(sent) == 2
    else:
        assert data["recomputed"] == "inconclusive" and len(sent) == 1
        assert job["reason"] == {
            "time": "settlement_input_changed",
            "wrong_order": "invalid_settlement",
        }.get(case, "failed_control")
