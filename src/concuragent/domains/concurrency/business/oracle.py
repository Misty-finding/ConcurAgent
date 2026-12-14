"""HTTP、MARK 和主库事实分别判定；无效证据不得用于修复。"""

import re
from collections import Counter
from typing import Literal

from concuragent.contracts.run import RunError

from ..contracts import Contract

Mode = Literal["serial", "parallel"]
Status = Literal["passed", "violated", "invalid"]
Replica = Literal["caught_up", "lag", "unavailable"]


class State(Contract):
    orders: int
    teams: int
    locks: int


EMPTY = State(orders=0, teams=0, locks=0)
EXPECTED = State(orders=1, teams=1, locks=1)


def state(raw: str) -> State:
    if not re.fullmatch(r"[0-9]+[ \t]+[0-9]+[ \t]+[0-9]+", raw.strip()):
        raise RunError("state_unreadable")
    orders, teams, locks = map(int, raw.split())
    return State(orders=orders, teams=teams, locks=locks)


class Observation(Contract):
    mode: Mode
    responses: list[str]
    marks: list[str]
    elapsed_ms: int
    actual: State | None
    replica: Replica
    initial: State = EMPTY
    stock: str = "unknown"
    reservation: str = "unknown"
    background_verified: bool = False
    diagnostic: str = ""

    @property
    def threads(self) -> int:
        return len({m.split()[-1] for m in self.marks if m.startswith("CA_MARK entry ")})

    @property
    def verdict(self) -> Status:
        if (
            self.initial != EMPTY
            or self.actual is None
            or not self.background_verified
            or "unknown" in (self.stock, self.reservation)
            or self.diagnostic
            or "200 0001" in self.responses
        ):
            return "invalid"
        serial = self.mode == "serial"
        if len(self.responses) != (2 if serial else 16) or not all(
            re.fullmatch("200 [A-Za-z0-9]{4,8}", r) for r in self.responses
        ):
            return "invalid"
        hits = Counter(
            m.split()[1] for m in self.marks if re.fullmatch(r"CA_MARK (lock|entry) [0-9]+", m)
        )
        if sum(hits.values()) != len(self.marks) or (serial and self.marks):
            return "invalid"
        if not serial and (hits["entry"] != 16 or not 1 <= hits["lock"] <= 16 or self.threads < 2):
            return "invalid"
        if (self.stock, self.reservation) != ("0", "leader"):
            return "violated"
        if self.actual != EXPECTED or any(r != "200 0000" for r in self.responses):
            return "violated"
        return "passed"


def observe(
    mode: Mode, raw: str, log: str, db: str, elapsed_ms: int, replica: Replica
) -> Observation:
    return Observation(
        mode=mode,
        responses=raw.splitlines(),
        marks=[m for m in log.splitlines() if m.startswith("CA_MARK")],
        elapsed_ms=elapsed_ms,
        actual=state(db),
        replica=replica,
    )
