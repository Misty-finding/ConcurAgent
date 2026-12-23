"""Local inspection metadata, independent of source snapshots and execution."""

from typing import Literal

from concuragent.domains.concurrency.contracts import Contract


class Fact(Contract):
    value: str
    path: str
    basis: str


class Material(Contract):
    path: str
    kind: Literal["test", "historical_report"]


class ProjectSummary(Contract):
    project_id: str
    resolved_root: str
    metadata_digest: str
    build_files: tuple[str, ...]
    java_level: Fact | None
    spring_boot: Fact | None
    modules: tuple[Fact, ...]
    evidence_sources: tuple[Material, ...]
    capabilities: tuple[Literal["local_inventory", "historical_report"], ...]
    gaps: tuple[str, ...]
    partial: bool
