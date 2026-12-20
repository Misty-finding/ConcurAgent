"""Bounded local manifests; provider configuration and scoring labels stay outside."""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from concuragent.contracts.intake import Identifier, IntField, Proposal, Version

from ..contracts import Contract

Group = Literal["manual", "script", "agent"]
Phase = Literal["first", "repeat"]


class ItemSpec(Contract):
    item_id: Identifier
    module: Literal["jvm-demo", "scorebook"]
    target: Annotated[str, Field(min_length=1, max_length=800)]
    field: IntField
    tokens: Annotated[int, Field(ge=1, le=10_000_000)]
    turns: Annotated[int, Field(ge=1, le=100)]
    seconds: Annotated[int, Field(ge=1, le=3600)]
    phase: Phase
    proposal: Proposal | None = None
    followup: Proposal | None = None

    @model_validator(mode="after")
    def choices(self) -> Self:
        if not self.target.strip() or any(
            p and p.field != self.field for p in (self.proposal, self.followup)
        ):
            raise ValueError("invalid_target")
        if self.proposal and self.followup and self.proposal.entry_id == self.followup.entry_id:
            raise ValueError("duplicate_entry")
        return self


class BatchSpec(Contract):
    schema_version: Version
    batch_id: Identifier
    group: Group
    items: Annotated[tuple[ItemSpec, ...], Field(min_length=1, max_length=64)]

    @model_validator(mode="after")
    def unique_items(self) -> Self:
        if len({i.item_id for i in self.items}) != len(self.items):
            raise ValueError("duplicate_item")
        if self.group == "manual":
            if any(i.proposal is None for i in self.items):
                raise ValueError("manual_proposal_required")
        elif any(i.proposal or i.followup for i in self.items):
            raise ValueError("unexpected_manual_proposal")
        return self
