"""持久化状态只携带值、引用和游标。"""

from pydantic import BaseModel, ConfigDict, Field

from concuragent.contracts.plan import Receipt


class Frame(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    snapshot: str
    origin: str
    allow_edit: bool = False
    allow_test: bool = False
    turn: int = 1
    response: str = ""
    pending: Receipt | None = None
    history: list[Receipt] = Field(default_factory=list)
    error: str | None = None
    resume_at: str | None = None
    outcome: str = "running"
    action_hash: str = ""
    expected_after: str = ""
    patch_ref: str = ""
    packet_units: int = 0
    role: str = "agent"
    files: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    prior: list[str] = Field(default_factory=list)
    feedback: str = ""
    packet_ref: str = ""
    answer: str = ""
    review: str = ""
    verification: str = "unverified"
    correction_used: bool = False
    check_requested: bool = False
    approved_hash: str = ""
    stalls: int = 0
    waiting: str = ""
    auto_test: bool = False
    call_id: str = ""
    last_call: str = ""
    last_call_id: str = ""
    review_start: int = 0
    job_id: str = ""
    experiment_plan: str = ""
    input_snapshot: str = ""
    study_ref: str = ""
    intake_scope: str = Field(default="", exclude_if=lambda v: not v)
    diagnosis_ref: str = ""
