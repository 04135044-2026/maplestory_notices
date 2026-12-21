"""Named assistant-facing projection records."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, JsonValue, RootModel, model_serializer


class WireRecord(BaseModel):
    """Keep optional absent fields absent in the existing wire representation."""

    @model_serializer(mode="wrap")
    def serialize_present(self, handler):
        return {k: v for k, v in handler(self).items() if k in self.model_fields_set}


class DisplayPeriod(WireRecord):
    kind: str
    label: str
    text: str


class DatePoint(WireRecord):
    date: str
    exact: str | None


class PeriodSource(WireRecord):
    id: str | None = None
    source_id: str | None = None
    text: str


class AnnouncementPeriod(WireRecord):
    start: DatePoint | None = None
    end: DatePoint | None = None
    source: PeriodSource | None = None


class Reward(WireRecord):
    id: str
    name: str
    quantity: str | None
    category: str | None
    group: str | None
    condition: str | None
    type: str
    possible: bool


class DraftCheck(WireRecord):
    label: str
    code: str | None = None
    fact_index: int | None = None
    values: list[str] | None = None
    block_id: str | None = None
    count: int | None = None


class DraftOriginal(WireRecord):
    id: str
    text: str
    kind: str
    images: list[JsonValue]
    image: JsonValue
    original_structure: JsonValue
    original_text: str


class ChangedLines(RootModel[str]):
    """Unified diff text, preserving the existing string representation."""


class RecentChange(WireRecord):
    notice_id: str
    checked_at: datetime
    is_new: bool
    title: str
    kind: str
    activity_count: int
    label: str
    needs_action: bool


class RecentChanges(WireRecord):
    ignored: int
    entries: list[RecentChange]


class LatestUpdate(WireRecord):
    notice_id: str
    checked_at: str
    outcome: str | None


class Qualification(BaseModel):
    text: str
    source_id: str | None


class Fact(BaseModel):
    text: str
    label: str
    source_ids: list[str]
    origin: str


class Original(BaseModel):
    source_id: str
    text: str


class Method(BaseModel):
    id: str
    title: str | None
    state: str | None
    periods: list[DisplayPeriod]
    eligibility: Qualification
    missing_information: Any = None
    summary_status: str | None = None
    facts: list[Fact] = []
    original_ids: list[str] = []
    image_notice: str | None = None


class Match(BaseModel):
    method_id: str | None
    method_title: str | None
    state: str
    reward: Reward | None


class Activity(BaseModel):
    id: str
    title: str
    state: str
    periods: list[DisplayPeriod]
    eligibility: str | None
    official_url: str | None
    notice_title: str
    matches: list[Match] | None = None
    omitted_rewards: int | None = None
    match_kind: str | None = None
    excerpt: str | None = None


class Deadline(BaseModel):
    activity_id: str
    method_id: str | None
    title: str
    activity_title: str
    method_title: str | None
    official_url: str | None
    state: str
    kind: str
    date: str
    exact: str | None
    time_note: str


class UnknownDeadline(BaseModel):
    id: str
    title: str


class DraftItem(BaseModel):
    id: str
    activity: str | None
    method: str | None
    check_count: int


class DraftFact(BaseModel):
    kind: str
    text: str
    block_ids: list[str]


class Draft(BaseModel):
    id: str
    activity: str | None
    method: str | None
    status: str
    status_note: str
    stale: bool
    facts: list[DraftFact]
    checks: list[DraftCheck]
    originals: list[DraftOriginal]
    unreferenced_originals: list[DraftOriginal]
    changed_lines: ChangedLines
    missing_information: str


class ImportWork(BaseModel):
    notice_id: str
    notice_title: str | None
    state: str
    updated_at: datetime
    public_message: str | None


class SummaryWork(BaseModel):
    id: str
    notice_id: str
    notice_title: str | None
    activities: list[str]
    methods: list[str]
    status: str
    processed: int
    updated_at: datetime


class Generation(BaseModel):
    activity_id: str
    method_id: str
    activity_name: str
    method_name: str
    notice_title: str
    category: str
