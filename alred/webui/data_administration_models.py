"""Typed public management replies retain absent data and unverified intent."""
from typing import Literal

from pydantic import Field

from .generation_preview_models import Reply


class LoginChallengeReply(Reply):
    csrf_token: str


class LogoutReply(Reply):
    logged_out: Literal[True]


class SyslogConfig(Reply):
    name: str
    host: str
    port: int = Field(ge=1, le=65535)
    transport: Literal['tls', 'tcp', 'udp']
    facility: int = Field(ge=0, le=7)
    server_name: str
    ca: str
    client_cert: str
    client_key: str
    max_bytes: int = Field(ge=1024, le=8192)


class SyslogDestination(Reply):
    id: str
    config: SyslogConfig
    revision: int = Field(ge=1)
    enabled: Literal[0, 1]
    sent: int = Field(ge=0)
    dropped: int = Field(ge=0)
    expired: int = Field(ge=0)
    last_success: float | None
    last_error: str | None
    pending: int = Field(ge=0)


class SyslogDestinationsReply(Reply):
    items: list[SyslogDestination]


class CableDraftRow(Reply):
    CableID: str
    FromDeviceID: str
    FromPort: str
    ToDeviceID: str
    ToPort: str
    PlannedFromSFP: str
    PlannedToSFP: str
    PlannedSpecification: str
    PlannedCategory: str
    PlannedPatch: str
    PlannedLengthM: str


class CableDraftReply(Reply):
    schema_version: Literal[1]
    draft_id: str
    revision: int = Field(ge=0)
    source_sha256: str
    rows: list[CableDraftRow]
    cli: str
    project_id: str | None = None
    csv_sha256: str | None = None
    csv: str | None = None
    updated_at: float | None = None
    status: Literal['UNVERIFIED'] | None = None
    applies_changes: Literal[False] | None = None


class InventoryExportScope(Reply):
    hostnames: list[str]


class InventoryExportDevice(Reply):
    hostname: str
    ip: str
    device_type: str
    role: str
    site: str
    infrastructure: str
    fabric_type: str
    fabric_ids: list[str]


class InventoryExportFile(Reply):
    name: str
    size: int = Field(ge=0)
    sha256: str


class TerraformExcluded(Reply):
    hostname: str
    reason: str


class InventoryExportManifest(Reply):
    schema_version: Literal[1]
    generator_version: str
    project_id: str
    inventory_revision: str
    definitions_hash: str
    scope: InventoryExportScope
    devices: list[InventoryExportDevice]
    format: Literal['txt', 'yaml', 'tf', 'zip']
    tf_excluded: list[TerraformExcluded]
    files: list[InventoryExportFile]


class InventoryExportReply(Reply):
    manifest: InventoryExportManifest
    filename: str
    size: int = Field(ge=0)
    sha256: str


class InventoryExportPreviewReply(InventoryExportReply):
    confirmation: str
    drift_warning: bool
    cli: str | None = None
    source: str | None = None


class InventoryExportDownloadReply(InventoryExportReply):
    content_base64: str
