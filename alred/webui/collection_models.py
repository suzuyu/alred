"""Lossless saved collection contracts; authorization stays in the services."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..config_search import MatchMode


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


ContentMode = Literal["sanitized", "verbatim"]
RecordStatus = Literal["success", "failed", "cancelled", "unknown"]
Assessment = Literal["PASS", "WARN", "FAIL", "UNKNOWN", "NOT_APPLICABLE", "PLAN_ERROR"]


class SavedResultItem(Reply):
    id: str
    state: Literal["queued", "running", "cancel_requested", "cancelled", "failed", "succeeded", "unknown"]
    completed_at: str
    created_at: str
    imported_at: str | None
    purpose: Literal["inspection", "before", "after", "rollback"]
    profiles: list[str]
    target_count: int = Field(ge=0)
    hosts: list[str]
    fabric_ids: list[str] = Field(default_factory=list, exclude_if=lambda items: not items)
    check_fabric_states: bool = Field(default=False, exclude_if=lambda v: not v)
    inspection_fabrics: list[str] = Field(default_factory=list, exclude_if=lambda items: not items)
    input_source: Literal["device", "upload", "cli"]
    available: bool
    assessment: Assessment | Literal["FABRIC別"] | None


class SavedResultsReply(Reply):
    items: list[SavedResultItem]
    next_before: int | None = Field(ge=1)


class RecordBrief(Reply):
    id: str
    collected_at: str | None
    status: RecordStatus


class SavedKindStatus(Reply):
    latest: RecordBrief | None
    last_attempt: RecordBrief | None


class DeviceSavedStatus(Reply):
    config: SavedKindStatus
    log: SavedKindStatus
    git: Literal["missing", "current", "stale"]
    git_mode: Literal["sanitized", "verbatim"]
    git_enabled: bool


class DeviceSavedError(Reply):
    error: str


class SavedStatusReply(Reply):
    current: str
    items: dict[str, DeviceSavedStatus | DeviceSavedError]
    content_verified: Literal[False]


class SavedRevision(Reply):
    id: str
    collected_at: str
    source_id: str
    status: Literal["success"]


class GitRevision(Reply):
    commit_id: str
    committed_at_unix: int
    device_id: str
    mode: ContentMode


class GitReceipt(Reply):
    schema_version: Literal[1]
    scope_id: str
    mode: ContentMode
    record_id: str
    device_id: str
    collected_at: str
    commit_id: str
    raw_sha256: str
    body_sha256: str
    content_sha256: str
    normalizer_version: str
    scanner_version: str
    finding_rule_ids: list[str]


class ConfigUnavailable(Reply):
    available: Literal[False]
    hostname: str
    message: str
    can_view_verbatim: bool
    can_export_verbatim: bool


class ConfigView(Reply):
    available: Literal[True]
    hostname: str
    device_id: str
    record_id: str
    mode: ContentMode
    collected_at: str
    content: str
    source_path: str
    raw_sha256: str
    content_sha256: str
    history: list[GitRevision]
    revisions: list[SavedRevision]
    git_mode: ContentMode
    git_warning: str | None
    git: GitReceipt | None
    git_current: bool
    diff: str | None
    can_view_verbatim: bool
    can_export_verbatim: bool


class LogRecord(Reply):
    id: str
    collected_at: str


class LogSelection(Reply):
    before: LogRecord | None
    after: LogRecord
    automatic: bool
    commands: list[str]
    warning: str | None
    cli: str | None


class LogCandidates(Reply):
    available: bool
    selection: LogSelection | None


class LogUnavailable(Reply):
    available: Literal[False]
    hostname: str
    message: str


class LogCommand(Reply):
    id: str
    status: Literal["success", "failed", "cancelled", "unknown", "skipped"]


class LogView(Reply):
    available: Literal[True]
    presentation: Literal["readable", "technical"]
    presentation_warning: str | None
    revisions: list[SavedRevision]
    commands: list[LogCommand]
    command_warning: str | None
    diff: str | None
    comparison: dict | None = None
    cli: str
    hostname: str
    record_id: str
    collected_at: str
    content: str
    source_path: str
    raw_sha256: str
    content_sha256: str
    truncated: bool
    can_view_verbatim: bool
    can_export_verbatim: bool


class HealthLogAvailable(Reply):
    hostname: str
    available: Literal[True]
    selection: LogSelection


class HealthLogUnavailable(Reply):
    hostname: str
    available: Literal[False]
    message: str


class HealthLogComparisonReply(Reply):
    project: str
    scope: str | None
    items: list[HealthLogAvailable | HealthLogUnavailable]


class ConfigSearchBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    scope_id: str = Field(min_length=1, max_length=256)
    term: str = Field(min_length=1, max_length=256)
    mode: MatchMode = "command"
    case_sensitive: bool = False

    @field_validator("term")
    @classmethod
    def single_line(cls, value: str) -> str:
        if not value.strip() or not value.isprintable():
            raise ValueError("検索語は 1 行で指定してください。")
        return value


class ConfigCheckItem(Reply):
    hostname: str
    status: Literal["configured", "modifier_only", "no_match", "missing", "unknown"]
    collected_at: str | None = None
    record_id: str | None = None
    newer_unsuccessful: bool = False
    positive: int | None = Field(default=None, ge=0)
    modifier: int | None = Field(default=None, ge=0)
    first_positive: int | None = Field(default=None, ge=1)
    first_modifier: int | None = Field(default=None, ge=1)


class ConfigCheckReply(Reply):
    current: str
    version: Literal["stp-lines-1"]
    items: list[ConfigCheckItem]


class ConfigSearchReply(Reply):
    current: str
    version: Literal["config-lines-1"]
    items: list[ConfigCheckItem]
