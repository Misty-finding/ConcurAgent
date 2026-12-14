import pytest

from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.business.source import mapper

UPDATE = '<update id="updateAddLockCount">update t set n=n+1 where id=#{v}</update>'


@pytest.mark.parametrize(
    "content",
    [
        f'<mapper namespace="wrong.Dao">{UPDATE}</mapper>',
        f'<mapper>{UPDATE}<insert id="updateAddLockCount">insert into t</insert></mapper>',
        '<mapper><update id="updateAddLockCount"> </update></mapper>',
    ],
)
def test_missing_or_ambiguous_binding(content):
    with pytest.raises(RunError):
        mapper(content)


def test_unknown_sql_substitution_and_scripting_language():
    raw = f"<mapper>{UPDATE}</mapper>"
    assert not mapper(raw).dynamic
    assert mapper(raw.replace("id=#{v}", "<![CDATA[id=${v}]]>")).dynamic
    assert mapper(raw.replace("<update ", '<update lang="script" ')).dynamic
