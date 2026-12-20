"""Strict data contracts for registered Java modules and frozen plans."""

from typing import Annotated, Literal, Self

from pydantic import BeforeValidator, Field, model_validator

from concuragent.contracts.intake import Citation as Citation
from concuragent.contracts.intake import (
    Identifier,
    JavaName,
    Version,
    _match,
    strict_integer,
)
from concuragent.contracts.intake import Proposal as Proposal
from concuragent.domains.concurrency.contracts import Contract

Sha = Annotated[str, BeforeValidator(_match(r"[0-9a-f]{64}", "invalid content digest"))]
RunId = Annotated[str, BeforeValidator(_match(r"[0-9a-f]{32}", "invalid run ID"))]
JavaFile = Annotated[str, BeforeValidator(_match(JavaName + r"\.java", "expected a Java filename"))]
ClassName = Annotated[
    str, BeforeValidator(_match(rf"{JavaName}(\.{JavaName})*", "invalid Java class name"))
]


class Entry(Contract):
    entry_id: Identifier
    case_key: Identifier


class ModuleSpec(Contract):
    schema_version: Version
    module_id: Identifier
    source: JavaFile
    source_sha: Sha
    snapshot: Sha
    main_class: ClassName
    entries: Annotated[tuple[Entry, ...], Field(min_length=1, max_length=8)]
    profile: Literal["direct-java17-v1"]
    max_events: Annotated[Literal[4096], BeforeValidator(strict_integer)]

    @model_validator(mode="after")
    def check_registration(self) -> Self:
        if self.source != self.main_class.rsplit(".", 1)[-1] + ".java":
            raise ValueError("class and source do not match")
        if len({item.entry_id for item in self.entries}) != len(self.entries):
            raise ValueError("duplicate entry ID")
        if len({item.case_key for item in self.entries}) != len(self.entries):
            raise ValueError("duplicate case key")
        return self


class Scope(Contract):
    schema_version: Version
    run_id: RunId
    snapshot: Sha
    toolchain_ref: Sha


class FrozenPlan(Contract):
    schema_version: Version
    scope: Scope
    module_ref: Sha
    proposal: Proposal
