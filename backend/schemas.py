from datetime import date as calendar_date
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, PrivateAttr, StrictInt

Status = Literal["queued", "running", "complete", "failed"]
FindingKind = Literal["decision", "action", "question", "fact"]
SourceKind = Literal["note", "document", "minutes", "transcript", "decision", "correspondence", "task_register", "minutes_draft"]
DecisionStatus = Literal["confirmed", "proposed", "disputed"]


class ProjectCreate(BaseModel):
    title: str = Field(min_length=1, max_length=80)


class ProjectView(BaseModel):
    id: UUID
    title: str
    created_at: datetime
    demo_package: str | None = None
    demo_version: str | None = None
    generation: int = 1


class DemoReset(BaseModel):
    generation: StrictInt = Field(ge=1)


class FindingDraft(BaseModel):
    kind: FindingKind
    text: str = Field(min_length=1, max_length=440)
    line_from: StrictInt = Field(ge=1)
    line_to: StrictInt = Field(ge=1)


class Extraction(BaseModel):
    findings: list[FindingDraft] = Field(max_length=8)
    _partial: bool = PrivateAttr(default=False)


class Finding(FindingDraft):
    quote: str


class AnalysisResult(BaseModel):
    findings: list[Finding]
    partial: bool = Field(default=False, exclude_if=lambda value: not value)


class DocumentView(BaseModel):
    id: UUID
    name: str
    created_at: datetime
    status: Status
    kind: SourceKind = "note"
    meeting_date: calendar_date | None = None


class TaskMark(BaseModel):
    action_id: UUID
    title: str
    line_from: int
    line_to: int


class DocumentDetail(DocumentView):
    content: str
    run_id: UUID
    model: str | None
    failure: str | None
    result: AnalysisResult | None
    finished_at: datetime | None
    task_marks: list[TaskMark] = Field(default_factory=list)
    claim_marks: list[TaskMark] = Field(default_factory=list)
    question_marks: list[TaskMark] = Field(default_factory=list)
    boards_pending: bool = False


class DecisionEvidence(BaseModel):
    document_id: UUID
    document_name: str
    line_from: int
    line_to: int
    quote: str


class DecisionEvent(BaseModel):
    statement: str
    status: DecisionStatus
    date: calendar_date | None = None
    source_uploaded_at: datetime | None = Field(default=None, exclude_if=lambda value: value is None)
    people: list[str]
    evidence: DecisionEvidence


class DecisionTopic(BaseModel):
    title: str
    current: DecisionEvent | None = None
    events: list[DecisionEvent]


class DecisionHistory(BaseModel):
    topics: list[DecisionTopic]
    partial: bool = False


class DecisionHistoryView(BaseModel):
    status: Status | Literal["idle"]
    history: DecisionHistory | None = None
    from_previous_snapshot: bool = False
