from pathlib import Path

from concuragent.workspace.copy import materialize
from scripts.maven_image import artifacts


def test_bounded_maven_copy(tmp_path: Path):
    root = tmp_path / "project"
    app = "group-buy-market-app/"
    src = app + "src/main/"
    accepted = [
        "pom.xml",
        app + "pom.xml",
        src + "java/Orders.java",
        src + "resources/mybatis/mapper/order.xml",
        "docs/dev-ops/sql-bak/2-27-group_buy_market.sql",
    ]
    excluded = [
        "settings.xml",
        app + "src/test/java/Test.java",
        src + "resources/application-prod.yml",
        "docs/dev-ops/sql-bak/real.sql",
        "other/Source.java",
        app + "target/App.java",
    ]
    for file in accepted + excluded:
        p = root / file
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("test")
    copy = tmp_path / "copy"
    key = materialize(root, copy, maven=True)
    assert key == materialize(copy)
    assert {p.relative_to(copy).as_posix() for p in copy.rglob("*") if p.is_file()} == set(accepted)
    (copy / accepted[3]).write_text("changed")
    assert key != materialize(copy)


def test_maven_cache_only_binary_and_pom(tmp_path):
    repo = tmp_path / "app"
    repo.mkdir()
    for name in (
        "app.jar",
        "app.pom",
        "app-sources.jar",
        ".local.jar",
        "settings.xml",
        "_remote.repositories",
    ):
        (repo / name).touch()
    assert set(artifacts(tmp_path)) == {repo / "app.jar", repo / "app.pom"}
