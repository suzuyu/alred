"""Audit queries pin a snapshot independently of retention and capacity forecasts."""
from pydantic import Field

from .backup_models import CapacityReply
from .settings_models import Reply


class AuditEvent(Reply):
    id: int = Field(ge=1)
    at: str
    actor: str | None
    username: str | None
    action: str
    outcome: str
    detail: str | None


class AuditExportCommands(Reply):
    csv: str
    jsonl: str


class AuditPageReply(Reply):
    items: list[AuditEvent]
    snapshot_id: int = Field(ge=0)
    snapshot_hash: str
    next_before_id: int | None
    source: str
    cli: AuditExportCommands


class AuditExportReply(Reply):
    filename: str
    content_base64: str
    count: int = Field(ge=0)
    size: int = Field(ge=0)
    sha256: str
    snapshot_id: int = Field(ge=0)
    snapshot_hash: str
    source: str


class AuditMaintenance(Reply):
    at: str
    deleted: int = Field(ge=0)
    cutoff: str


class AuditSettingsReply(Reply):
    revision: int = Field(ge=1)
    retention_days: int = Field(ge=1)
    expired_count: int = Field(ge=0)
    maintenance: AuditMaintenance | None
    batch_limit: int = Field(ge=1)


class PendingDestination(Reply):
    name: str
    count: int = Field(ge=0)


class AuditRetentionPreviewReply(Reply):
    confirmation: str
    signature: str
    count: int = Field(ge=0)
    pending: list[PendingDestination]
    cutoff: str
    revision: int = Field(ge=1)
    retention_days: int = Field(ge=1)


class AuditUsageReply(Reply):
    as_of: str
    events: int = Field(ge=0)
    payload_bytes: int = Field(ge=0)
    database_bytes: int = Field(ge=0)
    database_used_bytes: int = Field(ge=0)
    database_reusable_bytes: int = Field(ge=0)
    database_auxiliary_bytes: int = Field(ge=0)
    retention_days: int = Field(ge=1)
    cli: str
    complete_days: int = Field(ge=0)
    daily_events: float | None
    daily_payload_bytes: float | None
    retention_forecast_events: float | None
    retention_forecast_payload_bytes: float | None
    warning_events: int = Field(ge=1)
    warning_payload_bytes: int = Field(ge=1)
    audit_warning: bool
    capacity: CapacityReply
    emergency_used_bytes: int = Field(ge=0)
    emergency_budget_bytes: int = Field(ge=1)
