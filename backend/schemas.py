from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, StrictInt

Status = Literal["queued", "running", "complete", "failed"]
FindingKind = Literal["decision", "action", "question", "fact"]


class ProjectCreate(BaseModel):
    title: str = Field(min_length=1, max_length=80)


class ProjectView(BaseModel):
    id: UUID
    title: str
    created_at: datetime


class FindingDraft(BaseModel):
    kind: FindingKind
    text: str = Field(min_length=1, max_length=440)
    line_from: StrictInt = Field(ge=1)
    line_to: StrictInt = Field(ge=1)


class Extraction(BaseModel):
    findings: list[FindingDraft] = Field(max_length=8)


class Finding(FindingDraft):
    quote: str


class AnalysisResult(BaseModel):
    findings: list[Finding]


class DocumentView(BaseModel):
    id: UUID
    name: str
    created_at: datetime
    status: Status


class DocumentDetail(DocumentView):
    content: str
    run_id: UUID
    model: str | None
    failure: str | None
    result: AnalysisResult | None
    finished_at: datetime | None
