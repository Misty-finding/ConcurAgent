"""单机 SQLite 写事务与包内版本化迁移。"""

import asyncio
import hashlib
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

from concuragent.contracts.run import RunError


@asynccontextmanager
async def transaction(db: aiosqlite.Connection) -> AsyncIterator[None]:
    """只包围短数据库操作；每个执行者拥有独立连接。"""
    await db.execute("BEGIN IMMEDIATE")
    try:
        yield
        await db.commit()
    except BaseException:
        await db.rollback()
        raise


async def _migrate(db: aiosqlite.Connection) -> None:
    files = sorted(Path(__file__).with_name("migrations").glob("*.sql"))
    if not files:
        raise RunError("missing_migrations")
    async with transaction(db):
        await db.execute(
            "CREATE TABLE IF NOT EXISTS migrations (name TEXT PRIMARY KEY, sha256 TEXT NOT NULL)"
        )
        rows = await db.execute_fetchall("SELECT name,sha256 FROM migrations ORDER BY name")
        applied = {row["name"]: row["sha256"] for row in rows}
        if list(applied) != [f.name for f in files[: len(applied)]]:
            raise RunError("unsupported_schema")
        for path in files:
            body = path.read_text(encoding="utf-8")
            digest = hashlib.sha256(body.encode()).hexdigest()
            if path.name in applied:
                if applied[path.name] != digest:
                    raise RunError("migration_changed")
                continue
            # 不用 executescript：它会在脚本前隐式提交当前事务。
            sql = ""
            for line in body.splitlines(keepends=True):
                sql += line
                if sqlite3.complete_statement(sql):
                    await db.execute(sql)
                    sql = ""
            if sql.strip():
                raise RunError("incomplete_migration")
            await db.execute("INSERT INTO migrations VALUES (?, ?)", (path.name, digest))


@asynccontextmanager
async def database(home: Path) -> AsyncIterator[aiosqlite.Connection]:
    """为当前命令打开本地运行库，恢复前核对迁移历史。"""
    await asyncio.to_thread(home.mkdir, parents=True, exist_ok=True, mode=0o700)
    async with aiosqlite.connect(home / "state.sqlite3", isolation_level=None) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA busy_timeout=5000")
        await db.execute("PRAGMA foreign_keys=ON")
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA synchronous=FULL")
        await _migrate(db)
        yield db
