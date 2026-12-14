import sys

import pytest

from scripts import lab_lease

sys.modules.setdefault("lab_lease", lab_lease)
from scripts import lab  # noqa: E402


@pytest.mark.parametrize("mode", ["fresh", "changed_ip", "healthy", "foreign"])
def test_redis_membership(monkeypatch, mode):
    mutations = []
    monkeypatch.setattr(lab, "compose", lambda *args: "10.0.0." + args[2][-1])

    def redis(*args, node="redis1"):
        if args[1] == "NODES":
            if mode == "fresh":
                return f"{node} ip myself,master - 0 0 0 connected"
            if mode == "foreign" and node == "redis3":
                return "foreign ip"
            return "a ip\nb ip\nc ip"
        if args[1] == "INFO":
            return "cluster_state:ok" if mode == "healthy" else "cluster_state:fail"
        mutations.append((node, *args))
        return "OK"

    monkeypatch.setattr(lab, "redis", redis)
    if mode == "foreign":
        with pytest.raises(RuntimeError, match="membership"):
            lab.connect_redis()
        assert not mutations
        return
    lab.connect_redis()
    if mode == "fresh":
        assert mutations == [
            (
                "redis1",
                "--cluster",
                "create",
                "10.0.0.1:6379",
                "10.0.0.2:6379",
                "10.0.0.3:6379",
                "--cluster-yes",
            )
        ]
    elif mode == "changed_ip":
        assert len(set(mutations)) == 6
        assert all(m[2] == "MEET" and m[0][-1] != m[3][-1] for m in mutations)
    else:
        assert not mutations
