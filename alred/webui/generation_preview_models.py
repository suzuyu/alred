"""Fixed saved-input previews: absence, provenance and expiry remain explicit."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .topology_models import TopologyModel


class Reply(BaseModel):
    model_config = ConfigDict(extra='forbid')


class SnapshotEntry(Reply):
    device_id: str
    # Imported inputs use the original command ID, not only config/log.
    kind: str
    record_id: str | None
    collected_at: str | None


class SelectedEntry(SnapshotEntry):
    hostname: str
    origin: Literal['latest', 'selected', 'missing', 'supplement', 'package']
    older: bool


class TopologySelectedEntry(SelectedEntry):
    source_path: str | None


class FixedInputPreview(Reply):
    confirmation: str
    count: int = Field(ge=0)
    included: int = Field(ge=0)
    excluded: list[str]
    source_bytes: int = Field(ge=0)
    entries: list[SnapshotEntry]
    expires_at: float


class CollectionExportPreviewReply(FixedInputPreview):
    cli: str


class DefinitionSource(Reply):
    path: str | None
    sha256: str
    builtin: bool
    package_id: str | None = None


class TopologySelection(Reply):
    reference_time: str | None
    entries: list[TopologySelectedEntry]


class TopologyPreviewReply(CollectionExportPreviewReply):
    dci_boundary_domains: int | None = Field(default=None, ge=0)
    hostnames: list[str]
    missing: list[SnapshotEntry]
    source_job: str | None
    package_job: str | None
    selection: TopologySelection
    definition_sources: dict[str, DefinitionSource]


class LabObservation(Reply):
    config: str | None
    lldp: str | None


class LabSelectionReply(Reply):
    observations: dict[str, LabObservation]
    model: TopologyModel | None
    records: dict[str, str]
    missing_config: list[str]
    missing_lldp: list[str]
    unresolved: list[str]
    links: list[tuple[str, str]]
    pairs: list[tuple[str, str]]
    message: str


class EvidenceCreatePreviewReply(CollectionExportPreviewReply):
    single_collection: bool
    source_jobs: dict[str, str] | None = None
    dci_boundary_domains: int | None = Field(default=None, ge=0)
    entries: list[SelectedEntry]
    missing: list[SelectedEntry]
    working_bytes_estimate: int = Field(ge=0)
    source_job: str | None
    reference_time: str | None
    profile: Literal['digital-twin', 'ai-analysis']
    config_content: Literal['sanitized', 'verbatim']


class SupportCreatePreviewReply(FixedInputPreview):
    change_id: str
    phase: Literal['all', 'before', 'after', 'rollback']


class LocationPlanPreviewReply(CollectionExportPreviewReply):
    changed_hosts: list[str]
    baseline_job: str


class LogDiagnosticConditions(Reply):
    source_job: str | None
    severity: int = Field(ge=0, le=7)
    window_hours: Literal[0, 1, 24, 168]
    include: list[str]
    exclude: list[str]
    reference_time: str


class LogDiagnosticPreviewReply(FixedInputPreview):
    conditions: LogDiagnosticConditions
    hostnames: list[str]
    missing: list[str]


class SnapshotReference(Reply):
    path: str
    sha256: str
    collected_at: str | None = None


class OverlayDiagnosticPreviewReply(FixedInputPreview):
    source_job: str
    change_id: str
    hosts: list[str]
    expected_sha256: str | None
    snapshots: dict[Literal['before', 'after'], SnapshotReference]
