"""Strict proposal shared by the intake domain and native tool contract."""

import re
from collections.abc import Callable
from typing import Annotated, Literal, Self

from pydantic import BeforeValidator, Field, model_validator

from concuragent.domains.concurrency.contracts import Contract


def strict_integer(value: object) -> object:
    if type(value) is not int:
        raise ValueError("expected an integer")
    return value


def _match(pattern: str, message: str) -> Callable[[object], object]:
    def validate(value: object) -> object:
        if not isinstance(value, str) or not re.fullmatch(pattern, value, flags=re.ASCII):
            raise ValueError(message)
        return value

    return validate


Version = Annotated[Literal[1], BeforeValidator(strict_integer)]
Identifier = Annotated[str, BeforeValidator(_match(r"[A-Za-z][A-Za-z0-9_-]{0,47}", "invalid ID"))]
JavaName = r"[A-Za-z_$][A-Za-z0-9_$]*"
IntField = Annotated[
    str, BeforeValidator(_match(JavaName + ":I", "expected an int field selector"))
]


class Citation(Contract):
    start: Annotated[int, Field(ge=1)]
    end: Annotated[int, Field(ge=1)]

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if not 0 <= self.end - self.start < 80:
            raise ValueError("invalid citation interval")
        return self


class Proposal(Contract):
    schema_version: Version
    entry_id: Identifier
    field: IntField
    citations: Annotated[tuple[Citation, ...], Field(min_length=1, max_length=4)]
    reason: Annotated[str, Field(min_length=1, max_length=300)]

    @model_validator(mode="after")
    def check_reason(self) -> Self:
        if not self.reason.strip():
            raise ValueError("reason must not be blank")
        return self
