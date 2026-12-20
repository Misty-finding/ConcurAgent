"""持久作业票据，供后续独立 worker 使用；租约交接不代表允许重放副作用。"""

from dataclasses import dataclass
from uuid import uuid4

import aiosqlite

from concuragent.contracts.jobs import Lease
from concuragent.contracts.run import RunError
from concuragent.storage.db import transaction


@dataclass(frozen=True)
class JobStore:
    db: aiosqlite.Connection

    async def submit(
        self,
        run_id: str,
        call_id: str,
        plan_hash: str,
        snapshot: str,
        *,
        profile: str | None = None,
        kind: str = "counter",
        once: bool = False,
        slots: tuple[str, ...] = (),
    ) -> str:
        async with transaction(self.db):
            if kind == "intake":
                from concuragent.storage.intake import one

                scope = await one(
                    self.db,
                    """SELECT b.batch_id,b.cancelled,r.plan_ref,i.snapshot,i.deadline
                    FROM intake_rounds r JOIN intake_items i USING(item_key)
                    JOIN intake_batches b USING(batch_id) WHERE r.run_id=?""",
                    (run_id,),
                )
                if scope:
                    import time

                    if scope["cancelled"] or scope["deadline"] <= time.time():
                        raise RunError("cancelled" if scope["cancelled"] else "deadline")
                    if (scope["plan_ref"], scope["snapshot"]) != (plan_hash, snapshot):
                        raise RunError("intake_round_mismatch")
                    if await one(
                        self.db,
                        """SELECT 1 FROM jobs j JOIN intake_rounds r ON j.run_id=r.run_id
                        JOIN intake_items i USING(item_key) WHERE i.batch_id=? AND j.run_id<>?
                        AND j.state IN ('queued','active')""",
                        (scope["batch_id"], run_id),
                    ):
                        raise RunError("intake_batch_busy")
            async with self.db.execute(
                "SELECT * FROM jobs WHERE run_id=? AND call_id=?", (run_id, call_id)
            ) as cur:
                row = await cur.fetchone()
            if kind == "matrix" or slots:
                if kind != "matrix" or not profile or not slots or len(set(slots)) != len(slots):
                    raise RunError("invalid_slot")
                prior = list(
                    await self.db.execute_fetchall(
                        """SELECT s.slot_id,s.job_id,e.profile FROM job_slots s JOIN experiments e ON s.job_id=e.job_id
                    WHERE run_id=? AND snapshot=? AND plan_hash=? ORDER BY s.rowid""",
                        (run_id, snapshot, plan_hash),
                    )
                )
                if prior or row:
                    if (
                        tuple(r["slot_id"] for r in prior) != slots
                        or any(
                            r["profile"] != profile or r["job_id"] != prior[0]["job_id"]
                            for r in prior
                        )
                        or (row and row["id"] != prior[0]["job_id"])
                    ):
                        raise RunError("job_conflict")
                    return str(prior[0]["job_id"])
            if row:
                if row["snapshot"] != snapshot or row["plan_hash"] != plan_hash:
                    raise RunError("job_conflict")
                if kind == "intake":
                    async with self.db.execute(
                        "SELECT kind,profile FROM experiments WHERE job_id=?", (row["id"],)
                    ) as cursor:
                        existing = await cursor.fetchone()
                    if not existing or tuple(existing) != (kind, profile):
                        raise RunError("job_conflict")
                return str(row["id"])
            if once and await self.db.execute_fetchall(
                "SELECT 1 FROM jobs WHERE run_id=? AND snapshot=?", (run_id, snapshot)
            ):
                raise RunError("duplicate_experiment")
            job = uuid4().hex
            await self.db.execute(
                """INSERT INTO jobs(id,run_id,call_id,plan_hash,snapshot,state)
                VALUES(?,?,?,?,?,'queued')""",
                (job, run_id, call_id, plan_hash, snapshot),
            )
            if profile is not None:
                await self.db.execute(
                    "INSERT INTO experiments(job_id,profile,kind) VALUES(?,?,?)",
                    (job, profile, kind),
                )
            if slots:
                await self.db.executemany(
                    "INSERT INTO job_slots VALUES(?,?,?,?,?)",
                    [(run_id, snapshot, plan_hash, k, job) for k in slots],
                )
        return job

    async def renew(self, lease: Lease, now: int, ttl: int) -> None:
        async with transaction(self.db):
            updated = await self.db.execute(
                """UPDATE jobs SET lease_until=?
                WHERE id=? AND owner=? AND epoch=? AND lease_until>? AND state='active'""",
                (now + ttl, lease.job_id, lease.owner, lease.epoch, now),
            )
            if updated.rowcount != 1:
                raise RunError("stale_lease")

    async def claim(self, job_id: str, owner: str, now: int, ttl: int) -> Lease:
        if ttl <= 0 or not owner:
            raise RunError("invalid_lease")
        async with transaction(self.db):
            async with self.db.execute(
                """UPDATE jobs SET owner=?,epoch=epoch+1,state='active',
                lease_until=? WHERE id=? AND (state='queued' OR (state='active' AND lease_until<=?))
                RETURNING epoch""",
                (owner, now + ttl, job_id, now),
            ) as cur:
                row = await cur.fetchone()
            if not row:
                raise RunError("job_unavailable")
            return Lease(job_id, owner, row[0], row[0] > 1)

    async def _wake(self, job_id: str) -> None:
        await self.db.execute(
            """INSERT OR IGNORE INTO wakeups(job_id,run_id)
            SELECT id,run_id FROM jobs WHERE id=?""",
            (job_id,),
        )

    async def complete(self, lease: Lease, now: int, result_ref: str) -> None:
        async with transaction(self.db):
            updated = await self.db.execute(
                """UPDATE jobs SET result_ref=?,state='done'
                WHERE id=? AND owner=? AND epoch=? AND lease_until>? AND state='active'""",
                (result_ref, lease.job_id, lease.owner, lease.epoch, now),
            )
            if updated.rowcount != 1:
                raise RunError("stale_lease")
            await self._wake(lease.job_id)

    async def cancel(self, job_id: str) -> None:
        async with transaction(self.db):
            updated = await self.db.execute(
                """UPDATE jobs SET state='cancelled'
                WHERE id=? AND state IN ('queued','active')""",
                (job_id,),
            )
            if updated.rowcount:
                await self._wake(job_id)

    async def inspect(self, run_id: str, job_id: str) -> dict[str, object]:
        async with self.db.execute(
            """SELECT id,state,epoch,plan_hash,snapshot,result_ref
            FROM jobs WHERE run_id=? AND id=?""",
            (run_id, job_id),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            raise RunError("unknown_job")
        return dict(row)

    async def consume(self, run_id: str, job_id: str) -> bool:
        """调用方在推进父帧的同一事务内消费，允许作业先完成、父帧后等待。"""
        if not self.db.in_transaction:
            raise RunError("transaction_required")
        updated = await self.db.execute(
            """UPDATE wakeups SET consumed=1
            WHERE job_id=? AND run_id=? AND consumed=0""",
            (job_id, run_id),
        )
        return updated.rowcount == 1
