from concuragent.ui.intake_screen import describe


def test_describe_includes_error_dependency_and_evidence():
    view = {
        "preview": False,
        "batch_id": "sample-1",
        "sample_root": "C:/samples",
        "effective": 0,
        "total": 1,
        "counts": {"reconcile": 1},
        "active": False,
        "error": "reconcile_failed",
        "item": {
            "module": "scorebook",
            "snapshot": "a" * 64,
            "target": "shared writes",
            "field": "points:I",
            "item_id": "item-1",
            "state": "reconcile",
            "reason": "待对账",
            "limits": {"tokens": 100, "turns": 2, "seconds": 30},
            "rounds": [
                {
                    "round": 2,
                    "status": "completed",
                    "run_id": "run-1",
                    "plan_ref": "b" * 64,
                    "prior_ref": "c" * 64,
                    "dependency_error": "首轮原件缺失",
                    "approval": {
                        "intake": {
                            "proposal": {
                                "entry_id": "points",
                                "field": "points:I",
                                "reason": "来源",
                                "citations": [{"start": 4, "end": 6}],
                            },
                            "toolchain_ref": "toolchain-1",
                        }
                    },
                    "evidence": {
                        "entry_id": "points",
                        "coverage": {"status": "complete"},
                        "verdict": "not_reproduced",
                        "reason": "未复现",
                        "cleanup": True,
                        "result_ref": "d" * 64,
                        "witness": [{"method": "capture", "line": 9, "event": "WRITE"}],
                    },
                }
            ],
        },
    }
    text = describe(view)
    assert "推进未完成" in text
    assert "首轮原件待对账" in text
    assert "工具链" in text and "capture:9" in text
