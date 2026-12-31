"""Published artifact views reuse canonical data and bounded streaming services."""
from typing import Literal

from pydantic import Field, JsonValue

from .collection_models import Reply


class OperationSource(Reply):
    root: str
    change_id: str
    member: str


class ArtifactEntry(Reply):
    id: str
    path: str
    size: int = Field(ge=0)
    sha256: str
    operation_source: OperationSource | None = None
    restore_unavailable: bool | None = None
    category: str | None = None


class HealthViews(Reply):
    phase: Literal["before", "after", "rollback"]
    checklist: dict[Literal["json", "markdown"], ArtifactEntry | None]
    devices: dict[Literal["csv", "markdown"], ArtifactEntry | None]
    vni: dict[Literal["csv", "markdown"], ArtifactEntry | None]
    vni_diff: dict[Literal["csv", "markdown", "json"], ArtifactEntry | None] | None = None
    raw: list[ArtifactEntry]


class FabricResult(Reply):
    id: str
    name: str
    state: Literal["succeeded", "failed"]
    error: str | None = None
    data: dict[str, JsonValue] | None
    health_views: HealthViews | None


class ArtifactSummary(Reply):
    lab_start_valid_seconds: int | None = None
    kind: str
    purpose: Literal["inspection", "before", "after", "rollback"]
    action: str | None = None
    managed_health: JsonValue = None
    convergence: JsonValue = None
    input_source: Literal["device", "upload", "cli"] | None = None
    saved_sources: list[dict[str, JsonValue]] | None = None
    before: JsonValue
    observation: JsonValue = None
    data: JsonValue
    files: list[ArtifactEntry]
    cli: str | None = None
    cli_message: str | None
    contains_secrets: bool
    archive_state: Literal["ready", "failed", "removed"] | None
    archive_available: bool | None
    archive_error: str | None = None
    source_bytes: int | None = Field(ge=0)
    archive_bytes: int | None = Field(ge=0)
    health_views: HealthViews | None
    fabric_results: list[FabricResult] | None = None
    paged: bool | None = None
    scoped_batch: Literal[True] | None = None
    saved_result: Literal[True] | None = None
    can_read_raw: bool | None = None
    can_export_raw: bool | None = None


class ProfileCounts(Reply):
    profile: str
    counts: dict[str, int]
    total: int = Field(ge=0)


class ChecklistCounts(Reply):
    counts: dict[str, int]
    hosts: int = Field(ge=0)
    profiles: list[ProfileCounts]


class ChecklistFilters(Reply):
    host: list[str]
    profile: list[str]
    status: list[str]


class Table(Reply):
    columns: list[str]
    rows: list[list[str]]
    total: int = Field(ge=0)
    truncated: bool | None = None
    matched: int | None = Field(default=None, ge=0)
    page: int | None = Field(default=None, ge=0)
    page_size: int | None = Field(default=None, ge=1)
    has_next: bool | None = None
    cells_truncated: bool | None = None
    paged: bool | None = None
    exception_refs: list[str] | None = None
    row_indices: list[int] | None = None
    summary: ChecklistCounts | None = None
    filters: ChecklistFilters | None = None


class ArtifactTable(ArtifactEntry):
    table: Table


class ArtifactText(ArtifactEntry):
    text: str
    offset: int = Field(ge=0)
    end_offset: int = Field(ge=0)
    next_offset: int | None = Field(ge=0)
    encoding_replaced: bool


class ArtifactEncoded(ArtifactEntry):
    filename: str
    content_base64: str


class EvidenceSource(Reply):
    command: str
    parse_status: str | None
    start_line: int = Field(ge=1)
    end_line: int | None = Field(ge=1)
    artifact: ArtifactEntry | None
    unavailable: str | None


class EvidenceSources(Reply):
    sources: list[EvidenceSource]
    truncated: bool


class EvidenceBody(Reply):
    text: str
    command: str
    start_line: int = Field(ge=1)
    end_line: int | None = Field(ge=1)
    next_offset: int | None = Field(ge=0)


class DownloadInfo(Reply):
    filename: str
    size: int = Field(ge=0)
    source_bytes: int | None = Field(ge=0)
    warning_bytes: int = Field(ge=0)
    size_warning: bool


class VniResourceEntry(Reply):
    index: int = Field(ge=0)
    resource_type: Literal["L2VNI", "L3VNI"]
    vni: int = Field(ge=1,le=16777215)
    vrf: str
    status: Literal["CONSISTENT", "DEVICE_VARIANT", "CONFLICT", "UNKNOWN"]
    device_count: int = Field(ge=0)


class VniResources(ArtifactEntry):
    resources: list[VniResourceEntry]
    summary: dict[str,int]
    total: int = Field(ge=0)
    matched: int = Field(ge=0)
    page: int = Field(ge=0)
    page_size: int = Field(ge=1)
    has_next: bool


class CanonicalDevice(Reply):
    host: str
    fields: str


class CanonicalFinding(Reply):
    reason: str
    details: str


class CanonicalEvidence(EvidenceSource):
    host: str
    start_line: int = Field(default=1, ge=1)
    end_line: int | None = None


class VniCanonical(Reply):
    available: bool
    unavailable: str | None = None
    source: ArtifactEntry | None = None
    phase: Literal["before", "after", "rollback"] | None = None
    generated_at: str | None = None
    change_id: str | None = None
    devices: list[CanonicalDevice] | None = None
    conflicts: list[CanonicalFinding] | None = None
    unknowns: list[CanonicalFinding] | None = None
    evidence: list[CanonicalEvidence] | None = None
    truncated: bool | None = None


class VniResourceDetail(ArtifactEntry):
    resource: VniResourceEntry
    table: Table
    canonical: VniCanonical | None = None


ArtifactReply = VniResources | VniResourceDetail | ArtifactTable | ArtifactText | ArtifactEncoded | EvidenceSources | EvidenceBody | DownloadInfo
