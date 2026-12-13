from pathlib import Path

import pytest

from concuragent.infra.profiles import Project


def test_namespaces_are_stable_and_distinct():
    root = Path(__file__).parents[2] / "configs/projects"
    a, b = [Project.load(root / f"{p}.toml") for p in ("orders", "booking")]
    params = a.bindings("run", "17")
    assert params == a.bindings("run", "17")
    for other in (b.bindings("run", "17"), a.bindings("run", "41"), a.bindings("run2", "17")):
        assert params["MYSQL_PRIMARY"] == other["MYSQL_PRIMARY"]
        for key in ("MYSQL_DATABASE", "REDIS_PREFIX", "MQ_VHOST"):
            assert params[key] != other[key]
    with pytest.raises(ValueError):
        a.namespace("", "abc")
    with pytest.raises(ValueError):
        Project(project="orders", lab=a.lab, services=("redis", "redis"))
