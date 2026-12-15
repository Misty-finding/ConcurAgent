"""纯离线、预置真值的虚构锁单样例。没有执行 HTTP、数据库或 JVM。"""

import json

import pytest

from concuragent.domains.concurrency.business import review
from concuragent.storage.artifacts import put

IDENTITY = dict(run_id="a" * 32, snapshot="b" * 64, contract_hash="c" * 64)


def control(i):
    parallel = i % 2 == 1
    attempt = f"{i:032x}"
    rows = []
    for j in range(16):
        start = 10 * (j // 8 if parallel else j)
        rows.append(
            dict(
                request_id=f"{i * 16 + j:032x}",
                start_ns=start,
                end_ns=start + 10,
                thread=j % 8 + 1 if parallel else 1,
                response="200 0000",
                body_hash=review.BODY_HASH,
            )
        )
    return dict(
        **IDENTITY,
        schema_version=1,
        kind="lock_order_control",
        pair_id=f"pair-{i//2}",
        attempt_id=attempt,
        scope=review.PROJECT.namespace(IDENTITY["run_id"], attempt),
        jar_hash=("d" if i < 2 else "e") * 64,
        fixture_hash="0" * 64,
        mode="parallel" if parallel else "serial",
        width=8 if parallel else 1,
        variant="plain" if i < 2 else "perturb_lock",
        driver_seed=None,
        cct_seed=None if i < 2 else 41,
        collect_jvm=False,
        interval_source="server_monotonic",
        requests=rows,
        db="primary",
        user_id="cf-user",
        order_id="CF0000000001",
        initial=dict(orders=0, teams=0, locks=0),
        actual=dict(orders=1, teams=1, locks=(2 + i if parallel else 1)),
        stock="0",
        reservation="leader",
        background_verified=True,
        cleanup=True,
    )


def freeze(objects, rows):
    return tuple(put(objects, json.dumps(row)) for row in rows)


def test_only_complete_control_witnesses_confirm(tmp_path):
    none = review.verify(tmp_path, **IDENTITY)
    assert none.verdict == "inconclusive" and none.gaps
    p4 = review.verify(tmp_path, **IDENTITY, observed_violation=True)
    assert p4.verdict == "candidate" and p4.variant == "p4" and p4.gaps
    refs = freeze(tmp_path, [control(i) for i in range(4)])
    result = review.verify(tmp_path, **IDENTITY, refs=refs)
    assert result.verdict == "confirmed" and result.variant == "control"
    assert not result.gaps and result.input_refs == refs
    for subset in (refs[:2], refs[:3], refs + refs[:2], refs[2:]):
        assert review.verify(tmp_path, **IDENTITY, refs=subset).verdict == "inconclusive"
    (tmp_path / refs[-1]).write_bytes(b"PASS")
    broken = review.verify(tmp_path, **IDENTITY, refs=refs)
    assert broken.verdict == "inconclusive" and "corrupt_artifact" in broken.gaps
    (tmp_path / refs[-1]).unlink()
    assert "missing_artifact" in review.verify(tmp_path, **IDENTITY, refs=refs).gaps


@pytest.mark.parametrize(
    ("i", "changes"),
    [
        (3, "PASS"),
        (3, dict(schema_version=2)),
        (3, dict(kind="original")),
        (3, dict(run_id="d" * 32)),
        (3, dict(snapshot="d" * 64)),
        (3, dict(contract_hash="d" * 64)),
        (3, dict(user_id="other")),
        (3, dict(order_id="other")),
        (3, dict(jar_hash="0" * 64)),
        (3, dict(fixture_hash="1" * 64)),
        (3, dict(cct_seed=83)),
        (3, dict(driver_seed=17)),
        (3, dict(scope="foreign")),
        (3, dict(db="replica")),
        (3, dict(stock="unknown")),
        (3, dict(background_verified=False)),
        (3, dict(cleanup=False)),
        (3, dict(initial=dict(orders=0, teams=1, locks=1))),
        (3, dict(actual=dict(orders=2, teams=1, locks=2))),
        (3, dict(interval_source="client_barrier")),
        (3, dict(requests=control(4)["requests"])),
        (0, dict(actual=dict(orders=1, teams=1, locks=2))),
        (0, dict(requests=control(4)["requests"][:2])),
        (1, dict(requests=control(3)["requests"])),
        (1, dict(variant="mark")),
        (1, dict(cct_seed=17)),
    ],
)
def test_rehashed_forgery_never_confirms(tmp_path, i, changes):
    rows = [control(i) for i in range(4)]
    if changes == "PASS":
        rows[i] = changes
    else:
        rows[i].update(changes)
    result = review.verify(tmp_path, **IDENTITY, refs=freeze(tmp_path, rows))
    assert result.verdict == "inconclusive" and result.gaps


@pytest.mark.parametrize(
    "field,value",
    [
        ("body_hash", "f" * 64),
        ("response", "200 0001"),
        ("end_ns", 0),
        ("thread", 2),
        ("end_ns", 11),
    ],
)
def test_one_invalid_request_blocks_confirmation(tmp_path, field, value):
    rows = [control(i) for i in range(4)]
    rows[3]["requests"][0][field] = value
    result = review.verify(tmp_path, **IDENTITY, refs=freeze(tmp_path, rows))
    assert result.verdict == "inconclusive" and result.gaps


def test_no_plain_reproduction(tmp_path):
    rows = [control(i) for i in range(4)]
    for row in rows[:2]:
        row.update(variant="mark")
    result = review.verify(tmp_path, **IDENTITY, refs=freeze(tmp_path, rows))
    assert result.verdict == "inconclusive" and result.gaps


def test_second_plain_replay_uses_same_build_and_fresh_attempts(tmp_path):
    rows = [control(i) for i in range(4)]
    for row in rows[2:]:
        row.update(variant="plain", cct_seed=None)
    assert (
        review.verify(tmp_path, **IDENTITY, refs=freeze(tmp_path, rows)).verdict == "inconclusive"
    )
    for row in rows[2:]:
        row.update(jar_hash=rows[0]["jar_hash"])
    assert review.verify(tmp_path, **IDENTITY, refs=freeze(tmp_path, rows)).verdict == "confirmed"
    for row in rows:
        row.update(driver_seed=17)
    assert (
        review.verify(tmp_path, **IDENTITY, refs=freeze(tmp_path, rows)).verdict == "inconclusive"
    )
