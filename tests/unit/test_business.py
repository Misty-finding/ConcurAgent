from pathlib import Path

import pytest

from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.business import oracle as o
from concuragent.domains.concurrency.business.source import (
    ANCHOR,
    DEFECT,
    REPO,
    inject,
    mapper,
    repair,
)
from concuragent.tools.edit import prepare


def test_known_control_is_reversible_and_path_bound(tmp_path: Path):
    path = tmp_path / REPO
    path.parent.mkdir(parents=True)
    raw = ("before\r\n        " + ANCHOR + "\r\nafter\r\n").encode()
    path.write_bytes(raw)
    inject(tmp_path)
    assert DEFECT.splitlines()[0] in path.read_text()
    _, fixed, _ = prepare(tmp_path, repair())
    assert fixed == raw
    path.write_bytes(raw * 2)
    with pytest.raises(RunError):
        inject(tmp_path)


@pytest.mark.parametrize("content", ["", "<mapper/>", "<mapper><update id='x'/></mapper>"])
def test_missing_sql_is_not_a_zero(content):
    with pytest.raises(RunError):
        mapper(content)


def test_dynamic_sql_not_claimed_as_resolved():
    sql = '<mapper><update id="updateAddLockCount">update t <if test="a">set i=1</if></update></mapper>'
    assert mapper(sql).dynamic
    assert not mapper(sql.replace('<if test="a">', "").replace("</if>", "")).dynamic


def test_primary_vs_unreadable():
    assert o.state("1\t1\t3").locks == 3
    for data in ("", "1\t0", "NULL 0 0", "1 1 -1", "0 0 0\n0 0 0"):
        with pytest.raises(RunError):
            o.state(data)


def test_http_and_probe_quality():
    def complete(*args):
        return o.observe(*args).model_copy(
            update={"background_verified": True, "stock": "0", "reservation": "leader"}
        )

    raw = "200 0000\n" * 16
    marks = "\n".join(f"CA_MARK entry {i%8}" for i in range(16)) + "\nCA_MARK lock 1"
    assert o.observe("parallel", raw, marks, "1 1 1", 90, "caught_up").verdict == "invalid"
    result = complete("parallel", raw, marks, "1 1 1", 90, "caught_up")
    for incomplete in (
        {"reservation": "unknown"},
        {"background_verified": False},
        {"actual": None},
    ):
        assert result.model_copy(update=incomplete).verdict == "invalid"
    assert result.verdict == "passed" and result.threads == 8
    assert complete("parallel", raw, marks, "1 1 3", 42, "lag").verdict == "violated"
    assert (
        complete("parallel", raw.replace("0000", "E0104"), marks, "1 1 1", 1, "lag").verdict
        == "violated"
    )
    for resp, trace in [
        (raw, ""),
        (raw[:9], marks),
        (raw.replace("200", "500"), marks),
        (raw, marks.replace("lock", "entry")),
    ]:
        assert complete("parallel", resp, trace, "1 1 1", 1, "lag").verdict == "invalid"
    assert complete("serial", "200 0000\n" * 2, "", "1 1 1", 1, "lag").verdict == "passed"
