from io import BytesIO
from zipfile import ZipFile

import pytest

from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.business import maven as m
from concuragent.memory.experience import ProfileMemory
from concuragent.storage.artifacts import digest


def test_java_anchors_and_source_drift(tmp_path, monkeypatch):
    stage = tmp_path / "out"
    stage.mkdir()
    for name, line in [
        (m.LOCK, "repository.lockOutTradeNo(discount.getOutTradeNo());"),
        (m.ENTRY, "if (requestDTO == null) {"),
        (m.REPO, "groupBuyOrderDao.updateAddLockCount(teamId);"),
    ]:
        p = tmp_path / name
        p.parent.mkdir(parents=True)
        p.write_text("void m() {\n" + line + "\n}")
    raw = "\n".join(
        [
            "entry\t2\tMarketTradeController\tlockMarketPayOrder\t1\t3\tlockMarketPayOrder@2\t-",
            "lock\t2\tTradeLockOrderService\tlockMarketPayOrder\t1\t3\tlockOutTradeNo@2,getOutTradeNo@2\trepository@1",
            "candidate\t0\tTradeRepository\tlockOutTradeNo\t1\t3\tgetLock@2\tredisService@1",
            "candidate\t0\tTradeRepository\tqueryMarketPayOrderEntityByOutTradeNo\t1\t3\tgetTeamId@2\t-",
            "candidate\t0\tTradeRepository\tlockMarketPayOrder\t1\t3\tupdateAddLockCount@2\tgroupBuyOrderDao@1",
        ]
    )

    def command(args, cwd, timeout):
        assert "--network=none" in args and "java" in args and args[-1] == m.REPO
        return raw.encode()

    monkeypatch.setattr(m, "command", command)
    anchors = m.index("test", tmp_path, stage, "a" * 32)
    assert "lockOutTradeNo" in anchors[1].calls
    repo = anchors[1].methods[-1]
    assert repo.sites == ("updateAddLockCount@2",) and repo.fields == ("groupBuyOrderDao@1",)
    with pytest.raises(RunError, match="invalid_catalog"):
        m.catalog(tmp_path, raw.replace("TradeRepository", "OtherClass"))

    original = (tmp_path / m.ENTRY).read_bytes()
    for change in (
        {"mark": 'lock");doSomething();//'},
        {"path": m.REPO},
        {"mapped_line": 5},
        {"line": 3, "mapped_line": 4},
        {"source_hash": anchors[0].source_hash},
    ):
        with pytest.raises(RunError, match="probe_drift"):
            m.instrument(tmp_path, [anchors[0], anchors[1].model_copy(update=change)])
        assert (tmp_path / m.ENTRY).read_bytes() == original
    m.instrument(tmp_path, anchors)
    assert "CA_MARK entry" in (tmp_path / m.ENTRY).read_text().splitlines()[1]
    with pytest.raises(RunError, match="probe_drift"):
        m.instrument(tmp_path, anchors)
    with pytest.raises(RunError, match="probe_drift"):
        m.catalog(tmp_path, raw)


def package(jar, marks=(), *, start="cn.bugstack.Application", omit=""):
    magic = bytes.fromhex("cafebabe")
    with ZipFile(jar, "w") as app:
        app.writestr("META-INF/MANIFEST.MF", "Start-Class: " + start)
        for cls in ("Application", "Drive"):
            app.writestr(f"BOOT-INF/classes/cn/bugstack/{cls}.class", magic)
        for mark, source in [("entry", m.ENTRY), ("lock", m.LOCK)]:
            if mark == omit:
                continue
            module, path = source.split("/src/main/java/")
            data = BytesIO()
            with ZipFile(data, "w") as dep:
                probe = f"CA_MARK {mark} ".encode() if mark in marks else b""
                dep.writestr(path.replace(".java", ".class"), magic + probe)
            app.writestr(f"BOOT-INF/lib/{module}-1.0.jar", data.getvalue())


def test_offline_package_and_overlay(tmp_path, monkeypatch):
    root = tmp_path / "project"
    (root / m.BOOT / "config").mkdir(parents=True)
    dcc = root / m.DCC
    dcc.parent.mkdir(parents=True)
    dcc.write_text("changed")
    with pytest.raises(RunError, match="dcc_drift"):
        m.overlay(root)
    dcc.write_text("".join(f'@DCCValue("x:{i}") private String x{i};\n' for i in range(5)))
    m.overlay(root)
    assert 'x4 = "4"' in dcc.read_text()

    def command(args, cwd, timeout):
        assert "mvn -q -o" in args[-1]
        package(cwd / "app.jar")
        return b""

    monkeypatch.setattr(m, "command", command)
    first = m.build("image", root, tmp_path / "a", "1" * 32)
    assert first.sha == digest((tmp_path / "a/app.jar").read_bytes())
    (root / m.BOOT / "Drive.java").write_text("new")
    assert m.build("image", root, tmp_path / "b", "2" * 32).key != first.key


def test_cached_jar_must_match_mode_even_with_a_valid_digest(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    (root / "pom.xml").write_text("<project/>")
    cache = ProfileMemory(tmp_path / "cache")
    builds = []

    def compile_jar(image, root, stage, *args):
        builds.append(stage)
        package(stage / "app.jar", ("entry", "lock"))

    monkeypatch.setattr(m, "isolated", compile_jar)
    first = m.build("image", root, tmp_path / "a", "a" * 32, cache, mode="parallel")
    hit = m.build("image", root, tmp_path / "b", "b" * 32, cache, mode="parallel")
    assert hit.cached and first.sha == hit.sha and len(builds) == 1
    plain = tmp_path / "plain.jar"
    package(plain)
    cache.remember(first.key, plain, "image", "group-buy-market-app")
    with pytest.raises(RunError, match="jar_probe_mismatch"):
        m.build("image", root, tmp_path / "c", "c" * 32, cache, mode="parallel")
    with pytest.raises(RunError, match="jar_probe_mismatch"):
        m.build("image", root, tmp_path / "d", "d" * 32, cache, mode="serial")
    assert len(builds) == 2


@pytest.mark.parametrize("invalid", [{"marks": ["entry"]}, {"start": "Wrong"}, {"omit": "lock"}])
def test_partial_instrumentation_or_wrong_project_is_rejected(tmp_path, invalid):
    jar = tmp_path / "app.jar"
    package(jar, **invalid)
    with pytest.raises(RunError):
        m.verify_jar(jar, "parallel")


def test_build_failure_reaps_only_this_owner(monkeypatch, tmp_path):
    calls = []

    def command(args, *_):
        calls.append(args)
        if args[1] == "run":
            raise RunError("process_limit")
        return b"owned\n"

    monkeypatch.setattr(m, "command", command)
    with pytest.raises(RunError, match="process_limit"):
        m.isolated("test", tmp_path, tmp_path, "e" * 32, "java")
    assert calls[1][-1] == "label=concuragent.attempt=" + "e" * 32
    assert calls[2] == ["docker", "rm", "-f", "owned"]
    with pytest.raises(RunError, match="invalid_owner"):
        m.reap(tmp_path, "")
