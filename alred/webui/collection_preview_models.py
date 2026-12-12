"""Read-only preview shapes retain immutable input provenance and unknowns."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, JsonValue
from .input_lifecycle_models import HealthBeforeCandidate
from .project_inventory_models import InventoryRow
from .settings_models import DeviceGroup


class Reply(BaseModel):
    model_config = ConfigDict(extra='forbid')


class RouteInputSource(Reply):
    input_format: Literal['nxos-route-text', 'nxos-transcript']
    command_id: str | None = None
    completeness: Literal['asserted'] | None = None
    vrf: str | None = None
    start_line: int | None = None
    end_line: int | None = None


class InputFilePreview(Reply):
    id: str
    name: str
    side: Literal['before', 'after', 'input']
    sha256: str
    size: int = Field(ge=0)
    hosts: list[str]
    mode: Literal['none', 'teraterm-default', 'leading-bracket']
    removed_lines: int = Field(ge=0)
    original_preview: str
    processed_preview: str
    source: RouteInputSource | None = None
    saved_command_id: str | None = None


class SavedRouteSource(Reply):
    id: str
    artifacts_sha256: str
    purpose: Literal['inspection', 'before', 'after'] | None
    completed_at: str
    side: Literal['before', 'after']


class OfflinePreviewReply(Reply):
    confirmation: str
    purpose: Literal['inspection', 'before', 'after']
    saved_sources: list[SavedRouteSource]
    before: HealthBeforeCandidate | None
    temporary: bool
    expires_at: str | None
    cli: str
    cli_message: str
    cli_directory: str
    cli_input_directory: str
    cli_required_files: list[str]
    files: list[InputFilePreview]
    hosts: list[str]
    inventory_revision: str | None
    profiles: list[str]
    estimated_bytes: int = Field(ge=0)
    contains_secrets: Literal[True]


class ObservationOptions(Reply):
    auto: bool
    mode: Literal['related', 'full']
    extra: list[str] | None = None
    excluded: list[str] | None = None


class ObservationDevice(Reply):
    hostname: str
    role: str | None
    # The published CLI role schema supplies these function-specific values.
    functions: dict[str, JsonValue]
    reasons: list[str]
    automatic: bool


class ObservationDiagnostic(Reply):
    code: str
    cause: str
    action: str


class ConfigProvenance(Reply):
    job_id: str
    sha256: str
    collected_at: str
    path: str
    artifact_id: str
    record_id: str | None = None
    device_id: str | None = None
    source_path: str | None = None


class FixedObservation(Reply):
    targets: list[str]
    base: list[str]
    items: list[ObservationDevice]
    warnings: list[str]
    complete: bool
    diagnostics: dict[str, list[ObservationDiagnostic]]
    inventory_revision: str
    role_source: str
    role_policy_sha256: str
    source: str
    rule_version: str
    config_sources: dict[str, ConfigProvenance]
    derived_hosts: list[str]
    source_sha256: str | None
    reviewed_at: str | None
    options: ObservationOptions
    revision: str


class ObservationSuggestion(Reply):
    hostname: str
    reason: str
    verified: bool


class ObservationReply(FixedObservation):
    inspection_skipped: list[str] = Field(default_factory=list)
    suggestions: list[ObservationSuggestion]
    candidates: list[str]
    available: list[str]


class FabricGroup(Reply):
    id: str
    name: str
    rows: list[InventoryRow]


class CollectionCommandItem(Reply):
    hostname: str
    role: str | None
    functions: list[str]
    commands: list[str]


class CollectionCommandsReply(Reply):
    items: list[CollectionCommandItem]
    legacy: bool
    extra_show_commands: list[str]


class CollectionPreviewReply(OfflinePreviewReply):
    command_plan: CollectionCommandsReply | None = None
    fabric_groups: list[FabricGroup]
    group_selection: list[DeviceGroup]
    observation: FixedObservation | None
    observation_warning: str


class CLIHealthPreviewReply(Reply):
    confirmation: str
    hosts: list[str]
    profiles: list[str]
    purpose: Literal['inspection', 'before', 'after']
    assessment: Literal['PASS', 'WARN', 'FAIL', 'UNKNOWN']
    source_bytes: int = Field(ge=0)
    source_path: str
    completed_at: str
    reusable_before: bool
