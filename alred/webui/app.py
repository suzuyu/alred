"""Authenticated HTTP adapter. No device execution endpoints in this increment."""

from __future__ import annotations

from . import virtual_lab, lab_reset
from .overlay_history import HistoryPolicyBody, HistoryReply, PolicyReply
from .overlay_plan_status import PlanStatusReply

from copy import deepcopy
import hmac
import ipaddress
import json
import sys
from pathlib import Path
import secrets
import re
import sqlite3
import time
from urllib.parse import urlsplit
from typing import Literal

from fastapi import BackgroundTasks, Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from . import recovery_api, check_exceptions
from .exception_conditions import Examples, ExampleReply, Preview as ExceptionPreview
from .backup_models import BackupListingReply, BackupPlanReply, BackupCancelReply
from .lab_generation_draft import DraftReply, DraftRequest
from pydantic import JsonValue, StrictBool, BaseModel, ConfigDict, Field, SecretStr, field_validator
from starlette.exceptions import HTTPException

from alred import __version__
from .config import Settings, WebUIError
from .store import Store
from .iam import IAM
from .project_inventory import ProjectInventory
from .project_inventory_models import ProjectInventoryReply
from .collection_models import (
    SavedResultsReply, SavedStatusReply, ConfigSearchBody, ConfigSearchReply, ConfigCheckReply, ConfigView, ConfigUnavailable,
    LogView, LogUnavailable, LogCandidates, HealthLogComparisonReply,
)
from .artifact_models import ArtifactReply, ArtifactSummary, DownloadInfo
from .download_models import ArchiveDownloadReply, ReportDownloadInfo, BINARY_RESPONSES, REPORT_RESPONSES, ZIP_RESPONSES
from .generation_preview_models import (
    CollectionExportPreviewReply, TopologyPreviewReply, EvidenceCreatePreviewReply,
    SupportCreatePreviewReply, LocationPlanPreviewReply,
    LogDiagnosticPreviewReply, OverlayDiagnosticPreviewReply,
)
from .settings_models import (
    RolePolicyReply, ApprovalPolicyReply, ExecutionPolicyReply, CollectionPolicyReply,
    PreferencesReply, AssignableScopesReply, DeviceGroupsReply, DownloadPolicyReply,
    DefinitionSourcesReply, DefinitionReply, DefinitionHistoryReply, DefinitionPreviewReply,
    DefinitionProbeReply,
)
from .console_models import (
    HostCollectionProgress, CollectionProgressReply, ConsolePageReply, JobCancelReply,
    TemporaryPurgeReply, ViewerAccessReply, SSE_RESPONSES, JOB_EVENT_OPENAPI, CONSOLE_EVENT_OPENAPI,
)
from .control_state_models import (
    OverlayOperationReply, RuntimeLocksReply, LockInspectionReply,
    ReferenceChangesReply, ReferencePreviewReply,
)
from .data_administration_models import (
    LoginChallengeReply, LogoutReply, SyslogDestinationsReply, CableDraftReply,
    InventoryExportPreviewReply, InventoryExportDownloadReply,
)
from .change_preview_models import (
    ChangePreviewReply, OverlayPlanPreviewReply, OverlayPreparationPreviewReply,
    OverlayReferenceCandidatesReply, ConvergenceCandidatesReply, ConvergencePreviewReply,
)
from .collection_preview_models import (
    OfflinePreviewReply, CollectionPreviewReply, ObservationReply, CLIHealthPreviewReply, CollectionCommandsReply,
)
from .input_lifecycle_models import (
    EvidenceUploadReply, EvidenceChunkReply, EvidenceReceivedReply,
    HealthBeforeCandidatesReply, ChangeReservationPreviewReply, PublicReservation,
)
from .audit_models import (
    AuditPageReply, AuditExportReply, AuditSettingsReply, AuditRetentionPreviewReply, AuditUsageReply,
)
from .audit import Filters as AuditFilters, web_read as read_audit
from alred.project import ProjectError

# Capture the running backend contract, rather than re-reading a replaced file.
UI_CONTRACT = json.loads(
    (Path(__file__).parent / "data" / "ui-contract.json").read_text()
)["id"]


class EvidenceUploadBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    lab: bool = False
    checksum_file: str | None = Field(default=None, max_length=1024)
    filename: str = Field(min_length=1, max_length=255, pattern=r"^[^/\\\x00-\x1f]+\.tar\.gz$")
    size: int = Field(ge=1, le=2**53-1)
    checksum: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    sensitive: bool = False


class EvidenceChunkBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    offset: int = Field(ge=0, le=2**53-1)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    content: str = Field(min_length=1, max_length=1398104)


class EvidenceImportBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    confirm_source: bool = False
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")
    acknowledge_sensitive: bool = False
    current_password: SecretStr = Field(default=SecretStr(""), max_length=128)
    reason: str = Field(min_length=1, max_length=500)


class LabEndpointSelectionBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    lab_id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$')
    generation_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    left_host: str = Field(min_length=1, max_length=253)
    right_host: str = Field(min_length=1, max_length=253)
    left_port: str = Field(pattern=r'^Ethernet[1-9]\d*/[1-9]\d*(?:/[1-9]\d*)?$')
    right_port: str = Field(pattern=r'^Ethernet[1-9]\d*/[1-9]\d*(?:/[1-9]\d*)?$')


class LabEndpointCsvBody(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    lab_id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$')
    generation_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    linux_csv: str = Field(default='', max_length=2 * 1024**2)
    kind_cluster_csv: str = Field(default='', max_length=2 * 1024**2)
    image_profile: str = Field(default='', max_length=2 * 1024**2)


class LabEndpointGenerationBody(LabEndpointCsvBody):
    replace_endpoints: bool = False
    execution_directory: str | None = Field(default=None, max_length=4096)
    revision: int = Field(ge=1)
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")


class LabEndpointDraftBody(LabEndpointCsvBody):
    revision: int = Field(ge=0)


class LabTransferBody(BaseModel):
    reconcile_job: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    inspect_runtime: StrictBool = False
    inspect_start: StrictBool = False
    bind_runtime: StrictBool = False
    runtime_identity_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    confirm_runtime_binding: StrictBool = False
    bastion: "BastionSelection | None" = None
    prepare_execution: StrictBool = False
    model_config = ConfigDict(extra='forbid', strict=True)
    revision: int = Field(ge=1)
    server_id: str = Field(pattern=r'^[a-z0-9][a-z0-9_-]{0,63}$')
    server_revision: int = Field(ge=1)
    lab_id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')
    generation_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    workspace_id: str = Field(default='main', pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')
    instance_id: str = Field(default='default', pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')
    request_key: str = Field(pattern=r'^[A-Za-z0-9_-]{16,128}$')


class LabRuntimeActionBody(LabTransferBody):
    cpu_overcommit: Literal["1.25", "1.5", "2", "2.5", "3", "4"] | None = None
    runtime_action: Literal['start', 'stop', 'destroy']
    runtime_confirmation: str = Field(pattern=r'^[a-f0-9]{64}$')
    observation_job: str = Field(pattern=r'^[a-f0-9]{32}$')
    confirm_runtime_action: StrictBool
    reason: str = Field(min_length=1, max_length=500)
    current_password: str = Field(min_length=1, max_length=1024, repr=False)


class LabTransferRecoveryBody(LabTransferBody):
    transfer_job: str = Field(pattern=r'^[a-f0-9]{32}$')
    mode: Literal['inspect','unlock']
    recovery_snapshot: str | None = Field(default=None,pattern=r'^[a-f0-9]{64}$')
    recovery_id: str | None = Field(default=None,pattern=r'^[a-f0-9]{32}$')
    confirm_sender_stopped: StrictBool = False
    reason: str = Field(default='',max_length=500)
    current_password: str = Field(default='',max_length=1024,repr=False)


class CompositionDraftReply(BaseModel):
    document: dict[str, JsonValue]
    draft_id: str
    revision: int


class CompositionExportReply(BaseModel):
    archive: str
    checksum: str


class CompositionDraftBody(BaseModel):
    transfer: Literal["export","import"] | None = None
    archive: str | None = Field(default=None,max_length=2*1024**2+4096)
    checksum: str | None = Field(default=None,max_length=128)
    confirm_disclosure: bool = False
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=1)
    lab_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    package_job: str = Field(pattern=r"^[a-f0-9]{32}$")
    acknowledge_sensitive_config: bool = False
    unverified_confirmation: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}:[a-f0-9]{64}$")
    draft_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    expected_revision: int | None = Field(default=None, ge=1)
    document: str | None = Field(default=None, min_length=1, max_length=2 * 1024**2)


class LabSubnetBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    lab_parameters: str = Field(min_length=1, max_length=2 * 1024**2)


class LabImageProfileBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    image_profile: str = Field(max_length=2 * 1024**2)
    nodes: list[str] = Field(max_length=10000)


class CompositionDeviceBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=1)
    lab_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    package_job: str = Field(pattern=r"^[a-f0-9]{32}$")
    acknowledge_sensitive_config: bool = False
    unverified_confirmation: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}:[a-f0-9]{64}$")
    document: str = Field(min_length=1, max_length=2 * 1024**2)
    lab_parameters: str = Field(min_length=1, max_length=2 * 1024**2)
    left: str = Field(min_length=1, max_length=255)


class CompositionAttachmentBody(CompositionDeviceBody):
    right: str = Field(min_length=1, max_length=255)


class ReproductionReply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rows: dict[str, list[dict[str, JsonValue]]]
    profile_sha256: str


class ReproductionBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    package_job: str = Field(pattern=r"^[a-f0-9]{32}$")
    revision: int = Field(ge=1)
    acknowledge_sensitive_config: bool = False
    hosts: list[str] = Field(min_length=1, max_length=10000)
    options: dict[str, JsonValue]
    image: str = Field(min_length=1, max_length=512)
    composition: str | None = Field(default=None, max_length=2*1024**2)


class LabProjectPlanBody(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    backend: Literal["containerlab"] = "containerlab"
    lab_design: dict | None = None
    management_selection: dict | None = None
    lab_composition: str | None = Field(default=None, min_length=1, max_length=2 * 1024**2)
    accept_composition: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    update_base: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    confirm_update: bool = False
    unverified_confirmation: str | None = Field(default=None, pattern=r'^[a-f0-9]{32}:[a-f0-9]{64}$')
    revision: int = Field(ge=1)
    package_job: str = Field(pattern=r'^[a-f0-9]{32}$')
    lab_id: str = Field(pattern=r'^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$')
    template_id: str | None = Field(default=None, pattern=r'^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$')
    template_revision: int | None = Field(default=None, ge=1)
    lab_parameters: str = Field(min_length=1, max_length=2 * 1024**2)
    clab_lab_profile: str = Field(min_length=1, max_length=2 * 1024**2)
    fabrics: str = Field(min_length=1, max_length=2 * 1024**2)
    server_id: Literal['local']
    route_id: Literal['direct']
    acknowledge_sensitive_config: bool = False
    request_key: str = Field(pattern=r'^[A-Za-z0-9_-]{16,128}$')


class DeviceGroupReference(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=r"^[a-f0-9]{64}$")
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class OverlayPlanBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str = Field(min_length=1, max_length=128)
    before_job: str = Field(default="", pattern=r"^([a-f0-9]{32})?$")
    reference_mode: Literal["before", "saved", "latest"] = "before"
    device_groups: list[DeviceGroupReference] = Field(default_factory=list, max_length=1000)
    change_set: str = Field(default="", max_length=262144)
    desired_candidate_id: str | None = Field(default=None, pattern=r"^[0-9a-f-]{36}$")
    prohibit_save: bool = False
    forwarding_request: dict | None = None
    forwarding_confirmation: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    allocation_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    allocation_candidate: dict | None = None
    preparation_job: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    replan_job: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")

    acknowledge_before_fail: bool = False
    before_fail_reason: str = Field(default="", max_length=1000)
    before_fail_password: SecretStr = Field(default=SecretStr(""), max_length=4096)


class BastionSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    route_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
    method: Literal["stored-key", "runtime-password"]
    username: str = Field(default="", max_length=128)
    password: SecretStr = Field(default=SecretStr(""), max_length=4096)
    key_passphrase: SecretStr = Field(default=SecretStr(""), max_length=4096)


class DirectChangeBody(BaseModel):
    bastion: BastionSelection | None = None
    location_plan_job: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str = Field(min_length=1, max_length=128)
    action: Literal["push", "save"] = "push"
    write_memory: bool = False
    targets: list[str] = Field(min_length=1, max_length=2000)
    configs: dict[str, str] = Field(default_factory=dict)
    username: str = Field(min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f]+$")
    ssh_port: int = Field(default=22, ge=1, le=65535)
    use_enable: bool = False
    force: bool = False
    include_line_vty_config: bool = False
    ignore_all_cli_errors: bool = False
    allow_cli_error_patterns: str | None = Field(default=None, max_length=2097152)


class DirectChangeSubmit(DirectChangeBody):
    confirmation: str = Field(pattern=r"^[a-f0-9]{64}$")
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")
    password: SecretStr = Field(min_length=1, max_length=4096)
    enable_secret: SecretStr = Field(default=SecretStr(""), max_length=4096)


class ManagedChangeBody(DirectChangeBody):
    action: Literal["apply", "save", "rollback", "save-rollback"] = "apply"
    plan_job: str = Field(pattern=r"^[a-f0-9]{32}$")


class ManagedChangeSubmit(ManagedChangeBody):
    confirm_change_id: str = Field(min_length=1, max_length=128)
    confirmation: str = Field(pattern=r"^[a-f0-9]{64}$")
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")
    password: SecretStr = Field(min_length=1, max_length=4096)
    enable_secret: SecretStr = Field(default=SecretStr(""), max_length=4096)


class ManagedHealthBody(ManagedChangeBody):
    action: Literal["after", "verify-rollback"] = "after"


class ManagedHealthSubmit(ManagedChangeSubmit):
    action: Literal["after", "verify-rollback"] = "after"


class DefinitionBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project: str | None = None
    revision: str = Field(max_length=64)
    document: dict = Field(default_factory=dict)
    upload: str | None = Field(default=None, max_length=65536)
    upload_format: Literal["yaml", "csv"] = "yaml"
    confirmation: str = Field(default="", max_length=64)
    current_password: str = Field(default="", max_length=128)
    reason: str = Field(default="", max_length=500)
    sample: str = Field(default="", max_length=4096)


class StorageRetentionBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    root_id: str = Field(min_length=64, max_length=64)
    action: Literal["policy", "archive", "delete", "acknowledge"]
    change_id: str = Field(default="", max_length=128)
    confirm_id: str = Field(default="", max_length=128)
    confirmation: str = Field(max_length=64)
    policy: dict = Field(default_factory=dict)
    current_password: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=500)


class CLIResultBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str = Field(min_length=1, max_length=64)
    change_id: str = Field(min_length=1, max_length=128)
    phase: Literal["before", "after"] = "before"
    confirmation: str = Field(default="", max_length=64)
    request_key: str = Field(default="", max_length=64)


class LoginBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class PasswordBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)
    confirm_password: str = Field(min_length=1, max_length=128)


class UserInfo(BaseModel):
    id: str
    username: str
    system_admin: bool
    temporary_analysis: bool
    must_change_password: bool
    authenticated_at: str
    idle_expires_at: str
    expires_at: str


class ActivityReply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user: UserInfo


class SessionReply(BaseModel):
    user: UserInfo
    csrf_token: str


class CreateAccountBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    username: str = Field(min_length=1, max_length=64)
    temporary_password: str = Field(min_length=1, max_length=128)
    confirm_password: str = Field(min_length=1, max_length=128)
    current_password: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=500)
    account_only: bool


class AccountInfo(BaseModel):
    id: str
    username: str
    system_admin: bool
    temporary_analysis: bool
    statuses: list[
        Literal["active", "disabled", "dormant", "locked", "password_change_required"]
    ]
    last_login_at: str | None
    created_at: str
    lock_until: str | None
    revision: int
    dormant_grace_until: str | None


class AccountListReply(BaseModel):
    items: list[AccountInfo]
    total: int
    offset: int
    limit: int
    server_time: str


class CreateAccountReply(SessionReply):
    account: AccountInfo


class AccountActionBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal[
        "disable", "enable", "unlock-login", "unlock-dormant", "reset-password",
        "allow-temporary-analysis", "deny-temporary-analysis"
    ]
    revision: int = Field(ge=1)
    current_password: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=500)
    temporary_password: str | None = Field(default=None, min_length=1, max_length=128)
    confirm_password: str | None = Field(default=None, min_length=1, max_length=128)


class IPLockInfo(BaseModel):
    ip: str
    until_at: float
    expires_at: str


class IPLockListReply(BaseModel):
    items: list[IPLockInfo]
    total: int
    offset: int
    limit: int


class ReleaseIPBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ip: str = Field(min_length=1, max_length=128)
    until_at: float = Field(gt=0, allow_inf_nan=False)
    current_password: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=500)


class ReleaseIPReply(SessionReply):
    ip: str
    released: bool


class ScopeInfo(BaseModel):
    environment: str | None = None
    reference_only: bool = False
    id: str
    name: str
    kind: str
    parent: str | None
    revision: int
    roles: list[str]
    navigation_only: bool


class ScopeReply(BaseModel):
    items: list[ScopeInfo]


class ScopeRecord(BaseModel):
    id: str
    name: str
    kind: str
    parent: str | None
    revision: int


class InheritedRole(BaseModel):
    role: str
    scope_id: str
    scope_name: str


class IAMMember(BaseModel):
    user_id: str
    username: str
    direct: list[str]
    inherited: list[InheritedRole]
    effective: list[str]
    editable: bool


class IAMViewReply(BaseModel):
    scope: ScopeRecord
    project_id: str
    revision: int
    can_manage: bool
    allowed_roles: list[str]
    members: list[IAMMember]
    children: list[ScopeRecord]


class RegistryProject(BaseModel):
    id: str
    name: str
    revision: int
    root: str
    environment: str
    created: float


class ProjectListReply(BaseModel):
    items: list[RegistryProject]
    workspace: str
    create_base: str


class ProjectDirectoryReply(BaseModel):
    workspace: str
    directory: str
    root: str
    mode: Literal["register", "create"]


class MemberCandidate(BaseModel):
    username: str


class MemberCandidatesReply(BaseModel):
    items: list[MemberCandidate]
    has_more: bool


class InfoReply(BaseModel):
    name: str
    full_name: str
    version: str
    capabilities: list[str]
    implementation_stage: str
    ui_contract: str
    runtime_kind: Literal["source", "binary"]


class ManagementBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    current_password: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=500)


class InspectionWindowReply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    host: str
    device_id: str
    generation: str
    start: str
    end: str | None
    reason: str
    actor: str
    peer_count: int
    blocked_work: list[Literal["fabric_overlay"]] = Field(default_factory=list)
    evidence: dict[str, str]
    ended_at: str | None = None
    ended_by: str | None = None
    end_reason: str | None = None


class InspectionWindowListing(BaseModel):
    items: list[InspectionWindowReply]


class InspectionMaintenanceBody(ManagementBody):
    blocked_work: list[Literal["fabric_overlay"]] = Field(default_factory=list, max_length=1)
    host: str = Field(min_length=1, max_length=253)
    generation: str = Field(min_length=1, max_length=256)
    start: str = Field(max_length=64)
    end: str | None = Field(default=None, max_length=64)


class OverlayWithdrawBody(ManagementBody):
    confirmation: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    release_allocation: bool = False


class AfterHealthAcceptBody(ManagementBody):
    confirmation: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    acknowledged: bool = False


class BackupPlanBody(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    revision: int = Field(ge=1)
    profile: Literal['management','management-config','management-latest','full'] = 'management-config'
    config_history: Literal['latest','all'] = 'latest'
    include_config_git: bool = False
    include_operations: bool = False
    include_images: bool = False


class BackupCreateBody(ManagementBody):
    revision: int = Field(ge=1)
    plan_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    passphrase: SecretStr
    confirmed: bool = False
    request_key: str = Field(pattern=r'^[A-Za-z0-9_-]{16,128}$')


class BackupPolicyBody(ManagementBody):
    revision: int = Field(ge=1)
    directory: str = Field(min_length=1,max_length=4096)


class ChangeReservationBody(ManagementBody):
    current_password: SecretStr = Field(min_length=1, max_length=128)
    scope_id: str = Field(min_length=1, max_length=128)
    action: Literal["acquire", "extend", "release"]
    confirmation: str = Field(pattern=r"^[0-9a-f]{64}$")
    minutes: Literal[15, 30, 60, 120] = 30
    exclusion: Literal["write", "all"] = "write"
    version: int = Field(default=1, ge=1)


class DownloadPolicyBody(ManagementBody):
    revision: str = Field(max_length=64)
    policy: dict


class ImageUploadBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    filename: str = Field(min_length=1, max_length=255, pattern=r"^[^/\\\x00-\x1f]+\.tar(?:\.gz)?$")
    size: int = Field(ge=1, le=64*1024**3)
    checksum: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    sensitive: Literal[True] = True


class ImageRegisterBody(ManagementBody):
    request_key: str = Field(pattern=r"^[a-f0-9]{32}$")
    revision: int = Field(ge=0)
    project_ids: list[str] = Field(min_length=1, max_length=1000)
    source_note: str = Field(default="", max_length=1024)
    acknowledge_source: bool = False


class ImagePlacement(BaseModel):
    id: str
    revision: int
    observed_at: str | None
    placements: dict[str, Literal["MISSING","PRESENT","UNCONFIRMED","BLOCKED_PLATFORM","BLOCKED_TAG_COLLISION"]]


class ImageStatusReply(BaseModel):
    items: list[ImagePlacement]


class LocalImageBody(ImageRegisterBody):
    revision: Literal[0] = 0
    server_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    server_revision: int = Field(ge=1)
    daemon_id: str = Field(min_length=1,max_length=512)
    reference: str = Field(min_length=3,max_length=512)
    image_id: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")


class OnboardingBody(ManagementBody):
    allowed_projects: list[str] | None = Field(default=None, min_length=1, max_length=1000)
    phase: Literal["start", "trust", "apply"]
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    revision: int = Field(ge=0)
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")
    project: str = Field(default="", max_length=128)
    name: str = Field(default="", max_length=128)
    host: str = Field(default="", max_length=64)
    port: int = Field(default=22, ge=1, le=65535)
    login: str = Field(default="", max_length=128)
    ssh_password: SecretStr | None = Field(default=None, max_length=1024)
    sudo_login: bool = False
    operator: str = Field(default="clab", pattern=r"^[a-z_][a-z0-9_-]{0,31}$")
    root: str = Field(default="/home/clab/alred-clab", max_length=512)
    actions: list[Literal["user", "key", "docker", "clab_admins"]] = Field(
        default_factory=list, max_length=4
    )
    create_root: bool = False
    parent: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    fingerprint: str | None = Field(default=None, pattern=r"^SHA256:[A-Za-z0-9+/]{43}$")
    approvals: list[Literal["trust", "server", "profile", "groups", "sharing"]] = Field(
        default_factory=list, max_length=4
    )


class ClabServerBody(ManagementBody):
    ssh_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    revision: int = Field(ge=0)
    config: dict


class LabTemplateBody(ManagementBody):
    server_id: str = Field(pattern=r'^[a-z0-9][a-z0-9_-]{0,63}$')
    template_id: str = Field(pattern=r'^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$')
    revision: int = Field(ge=0)
    document: str = Field(min_length=1, max_length=2 * 1024**2)
    enabled: bool = True
    default: bool = False


class ClabProbeBody(ManagementBody):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    revision: int = Field(ge=1)
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")
    project_id: str | None = Field(default=None, min_length=1, max_length=128)
    bastion: BastionSelection | None = None


class ClabSetupBody(ClabProbeBody):
    ssh_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    plan: dict
    confirmation: str | None = Field(default=None,pattern=r"^[0-9a-f]{64}$")


class ClabImagePreviewBody(ManagementBody):
    server_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    server_revision: int = Field(ge=1,strict=True)
    artifact_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    artifact_revision: int = Field(ge=1,strict=True)
    project_id: str = Field(min_length=1,max_length=128)
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")
    bastion: BastionSelection | None = None


class ClabImageInstallBody(ManagementBody):
    bastion: BastionSelection | None = None
    source_job: str = Field(pattern=r"^[a-f0-9]{32}$")
    action: Literal['load','observe'] = 'load'
    confirmation: str | None = Field(default=None,pattern=r"^[a-f0-9]{64}$")
    acknowledge_image_load: bool = Field(default=False,strict=True)
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")


class ProjectBody(ManagementBody):
    directory: str = Field(min_length=1, max_length=512)
    name: str = Field(min_length=1, max_length=128)
    environment: str = Field(min_length=1, max_length=128)
    owner_username: str = Field(min_length=1, max_length=64)
    mode: Literal["register", "create"] = "register"
    expected_root: str | None = Field(default=None, max_length=4096)


class InventoryActionBody(ManagementBody):
    revision: int = Field(ge=1)


class InventoryInitializeBody(InventoryActionBody):
    backend: Literal['containerlab'] | None = None
    reference_only: StrictBool = False


class InventoryIdentityBody(InventoryActionBody):
    confirmation: str = Field(pattern=r"^[0-9a-f]{64}$")
    adopt_cli_metadata: bool = False


class InventoryExportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope_id: str | None = Field(default=None, max_length=128)
    format: Literal["txt", "yaml", "tf", "zip"] = "zip"
    confirmation: str = Field(pattern=r"^[a-f0-9]{64}$")


class AuditExportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: str | None = Field(default=None, max_length=64)
    end: str | None = Field(default=None, max_length=64)
    actor: str = Field(default="", max_length=128)
    action: str = Field(default="", max_length=128)
    outcome: str = Field(default="", max_length=128)
    format: Literal["csv", "jsonl"] = "csv"
    snapshot_id: int = Field(ge=0, le=2**63 - 1)
    snapshot_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class InventoryPlanBody(InventoryActionBody):
    hosts: str = Field(min_length=1, max_length=2097152)
    input_format: Literal["hosts-txt", "hosts-yaml"]
    inventory_mode: Literal["merge", "replace"]
    definitions: dict[str, str] = Field(default_factory=dict)


class HostPlanBody(InventoryActionBody):
    base: str = Field(pattern=r"^[0-9a-f]{32}$")
    original: str = Field(min_length=1, max_length=253)
    hostname: str = Field(min_length=1, max_length=253)
    ip: str = Field(min_length=1, max_length=64)
    device_type: str = Field(min_length=1, max_length=253)
    same_device: bool
    new_device_id: str | None = Field(default=None, min_length=1, max_length=253)


class InventoryPublishBody(InventoryActionBody):
    plan_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class ReferencePlanBody(InventoryActionBody):
    source: str = Field(min_length=1, max_length=128)
    confirmation: str = Field(pattern=r"^[0-9a-f]{64}$")


class ChildBody(ManagementBody):
    revision: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=128)
    kind: Literal["infrastructure", "fabric"]


class MemberBody(ManagementBody):
    revision: int = Field(ge=1)
    username: str = Field(min_length=1, max_length=64)
    roles: list[Literal["owner", "administrator", "editor", "viewer", "browser"]] = Field(max_length=5)


class AssignmentBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str = Field(min_length=1, max_length=128)
    roles: list[Literal["owner", "administrator", "editor", "viewer", "browser"]] = Field(max_length=5)


class BatchMemberBody(ManagementBody):
    username: str = Field(min_length=1, max_length=64)
    assignments: list[AssignmentBody] = Field(min_length=1, max_length=100)
    revisions: dict[str, int]
    temporary_password: str | None = Field(default=None, min_length=1, max_length=128)
    confirm_password: str | None = Field(default=None, min_length=1, max_length=128)


class SyslogBody(ManagementBody):
    operation: Literal["create", "update", "toggle", "delete", "test"]
    id: str | None = Field(default=None, max_length=128)
    revision: int = Field(default=1, ge=1)
    config: dict = Field(default_factory=dict)
    enabled: bool = False
    allow_plaintext: bool = False
    discard_pending: bool = False
    expected_pending: int | None = Field(default=None, ge=0)


class RolePolicyBody(ManagementBody):
    revision: int = Field(ge=1)
    roles: dict[str, list[str]]


class OverlayVerificationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")


class OverlayVerificationReply(BaseModel):
    verified: bool
    repeated: bool


class OverlayWorkspaceJob(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    state: str
    created: float
    updated: float
    withdrawn: bool = False


class OverlayWorkspaceReply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    project_id: str
    scope_id: str
    project_name: str
    scope_name: str
    preparation: bool
    automatic_supported: bool = False
    manual_after_resumable: bool = False
    targets: list[str]
    before: list[OverlayWorkspaceJob]
    plans: list[OverlayWorkspaceJob]
    phases: dict[str, list[OverlayWorkspaceJob]]
    work_started_at: str | None
    reservation_active: bool
    own_work: bool
    before_refresh_required: bool = False


class OverlayWorkReply(BaseModel):
    started: bool
    started_at: str


class OverlayWithdrawalPlan(BaseModel):
    id: str
    change_id: str
    withdrawn: bool


class OverlayWithdrawalReservation(BaseModel):
    id: str
    state: str


class OverlayWithdrawalReply(BaseModel):
    root_job: str
    plans: list[OverlayWithdrawalPlan]
    reservations: list[OverlayWithdrawalReservation]
    work_reserved: bool
    withdrawn: bool
    confirmation: str


class OverlayApprovalBody(ManagementBody):
    acknowledge_unverified: bool = False
    confirmation: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirm_change_id: str = Field(min_length=1, max_length=128)
    approval_hours: int | None = Field(default=None, ge=1, le=720)
    approval_expires_at: str | None = Field(default=None, max_length=64)


class OverlayWarningBody(OverlayApprovalBody):
    confirmation: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")


class ApprovalPolicyBody(ManagementBody):
    policy_revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    require_separate_approver: bool


class ExecutionPolicyBody(ManagementBody):
    policy_revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    allow_multi_fabric_collection: bool


class PreferencesBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=1)
    scheme: Literal["system", "light", "dark"]
    contrast: Literal["system", "default", "high", "glass"]


class RetentionPreviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    retention_days: int = Field(ge=1, le=3650)


class RetentionBody(ManagementBody):
    revision: int = Field(ge=1)
    confirmation: str = Field(min_length=1, max_length=4096)
    signature: str = Field(pattern=r"^[a-f0-9]{64}$")


class ManagementReply(SessionReply):
    result: dict


class LockRecoveryManagementReply(ManagementReply):
    result: LockInspectionReply


class ChangeReservationManagementReply(ManagementReply):
    result: PublicReservation


class OfflineFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=132)
    side: Literal["before", "after", "input"]
    content_base64: str = Field(max_length=1400000)


class OfflineBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["route-diff", "health-snapshot"]
    purpose: Literal["inspection", "before", "after"] = "inspection"
    before_job: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    scope_id: str | None = None
    files: list[OfflineFile] = Field(default_factory=list, max_length=20)
    before_saved_job: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    after_saved_job: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    before_prefix: Literal["none", "teraterm-default", "leading-bracket"] = "none"
    after_prefix: Literal["none", "teraterm-default", "leading-bracket"] = "none"
    profiles: list[str] = Field(default_factory=lambda: ["network-baseline-nxos"], max_length=3)
    af: Literal["both", "ipv4", "ipv6"] = "both"
    vrfs: list[str] = Field(default_factory=list, max_length=32)


class OfflineSubmit(OfflineBody):
    confirmation: str = Field(pattern=r"^[a-f0-9]{64}$")
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")


class ObservationOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    auto: bool = True
    mode: Literal["related", "full"] = "related"
    extra: list[str] = Field(default_factory=list, max_length=1000)
    excluded: list[str] = Field(default_factory=list, max_length=1000)


class ObservationBody(BaseModel):
    inspection: bool = False
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str = Field(min_length=1, max_length=128)
    targets: list[str] = Field(min_length=1, max_length=1000)
    profiles: list[Literal["nxos-overlay", "network-baseline-nxos", "network-baseline-eos", "route-diff-nxos", "nxos-route-leak"]] = Field(min_length=1, max_length=5)
    observation: ObservationOptions = Field(default_factory=ObservationOptions)


class CollectionCommandsBody(ObservationBody):
    extra_show_commands: list[str] | None = Field(default=None, max_length=50)
    before_job: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


class DeviceCollectionBody(OfflineBody):
    lab_binding_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    overlay_work: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    extra_show_commands: list[str] | None = Field(default=None, max_length=50)
    bastion: BastionSelection | None = None
    observation: ObservationOptions = Field(default_factory=ObservationOptions)
    observation_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    device_groups: list[DeviceGroupReference] = Field(default_factory=list, max_length=1000)
    @property
    def device_collection(self):
        return True
    profiles: list[Literal["network-baseline-nxos", "network-baseline-eos", "nxos-overlay", "route-diff-nxos", "nxos-route-leak"]] = Field(default_factory=lambda: ["network-baseline-nxos"], min_length=1, max_length=5)
    kind: Literal["health-snapshot"] = "health-snapshot"
    files: list[OfflineFile] = Field(default_factory=list, max_length=0)
    targets: list[str] = Field(min_length=1, max_length=1000)
    username: str = Field(min_length=1, max_length=128)
    workers: int = Field(default=5, ge=1, le=32, strict=True)
    ssh_port: int = Field(default=22, ge=1, le=65535, strict=True)
    access_mode: Literal["read"]
    use_enable: bool = False

class CollectionCLIRequest(BaseModel):
    extra_show_commands: list[str] | None = Field(default=None, max_length=50)
    bastion: BastionSelection | None = None
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str = Field(min_length=1, max_length=128)
    targets: list[str] = Field(min_length=1, max_length=1000)
    profiles: list[str] = Field(min_length=1, max_length=4)
    purpose: Literal["inspection", "before", "after"] = "inspection"
    username: str = Field(default="", max_length=128)
    workers: int = Field(default=5, ge=1, le=32)
    ssh_port: int = Field(default=22, ge=1, le=65535)
    use_enable: bool = False
    cli_before_id: str = Field(default="", pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$|^$")


class DeviceAccessBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str | None = None
    mode: Literal["none", "read", "write"]


class SSHKeyScanBody(BaseModel):
    inspection: bool = False
    bastion: BastionSelection | None = None
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str = Field(min_length=1, max_length=128)
    targets: list[str] = Field(min_length=1, max_length=20)
    ssh_port: int = Field(default=22, ge=1, le=65535)
    workers: int = Field(default=5, ge=1, le=32)
    access_mode: Literal["read"]


class BastionKeyScanBody(BaseModel):
    via_project: str | None = Field(default=None, min_length=1, max_length=128)
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    profile: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class BastionKeyEnrollBody(ManagementBody):
    trust_first_seen: bool = False
    preview: str = Field(pattern=r"^[a-f0-9]{32}$")
    fingerprint: str = Field(pattern=r"^SHA256:[A-Za-z0-9+/]{43}$")


class ServerKeyStatusReply(BaseModel):
    revision: str
    endpoint: str
    via: bool
    registered: bool


class BastionKeyScanReply(BaseModel):
    key_type: str
    tofu_allowed: bool
    id: str
    endpoint: str
    fingerprint: str
    status: Literal["new", "match", "changed"]
    expires_at: float
    registered_fingerprints: list[str]


class SSHKeyEnrollBody(ManagementBody):
    previews: list[str] = Field(min_length=1, max_length=50)
    trust_first_seen: bool = False


class SSHKeySelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    preview: str = Field(pattern=r"^[a-f0-9]{32}$")
    hostname: str = Field(min_length=1, max_length=255)


class SSHKeyReplaceBody(ManagementBody):
    selections: list[SSHKeySelection] = Field(min_length=1, max_length=1000)
    trust_replacement: bool = False


class DeviceCollectionSubmit(DeviceCollectionBody):
    confirmation: str = Field(pattern=r"^[a-f0-9]{64}$")
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")
    password: SecretStr = Field(min_length=1, max_length=1024)
    enable_secret: SecretStr = Field(default=SecretStr(""), max_length=1024)


class TemporaryPurgeBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    confirm_job: str = Field(pattern=r"^[a-f0-9]{32}$")


class BackupProgressReply(BaseModel):
    job_id: str
    phase: Literal['snapshot','compress','encrypt','verify','finished']
    at: float


class ImageProgressReply(BaseModel):
    phase: Literal["probe", "save", "normalize", "sync", "verify", "recheck", "register", "publish"]
    bytes_done: int = Field(ge=0)
    bytes_total: int | None = Field(ge=0)
    phase_seconds: float | None = Field(default=None, ge=0)
    updated_at: float


class JobReply(BaseModel):
    smoke_phase: str | None = None
    smoke_guests: dict[str,str] | None = None
    image_progress: ImageProgressReply | None = None
    overlay_work_status: PlanStatusReply | None = None
    overlay_withdrawn: bool = False
    worker_stopped: bool | None = None
    progress: CollectionProgressReply | None = None
    id: str
    project_id: str | None
    temporary: bool = False
    expires_at: str | None = None
    data_expired: bool = False
    restored_data_state: Literal['available', 'partial', 'not_in_backup', 'no_result', 'unmapped_root', 'unsupported_result'] | None = None
    restored_archive_available: bool | None = None
    kind: Literal["backup-create", "lab-transfer", "clab-image-register", "clab-image-load-preview", "clab-image-load", "clab-image-load-observe", "lab-endpoint-generation", "clab-server-setup", "clab-server-probe", "lab-project-plan", "location-plan", "topology-generate", "inventory-export", "route-diff", "health-snapshot", "collection-export", "saved-logging", "overlay-diagnostics", "evidence-create", "support-create", "direct-change", "evidence-import", "overlay-plan", "managed-change", "managed-health", "overlay-auto"]
    purpose: Literal["inspection", "before", "after", "rollback"] | None = None
    input_source: Literal["upload", "device", "cli"] = "upload"
    state: Literal[
        "queued",
        "running",
        "cancel_requested",
        "succeeded",
        "failed",
        "cancelled",
        "unknown",
    ]
    revision: int
    created_at: str
    updated_at: str
    target_count: int
    inventory_revision: str | None
    result: dict | None
    error: str | None
    backup_progress: BackupProgressReply | None = None


class LabTransferRecoveryReply(JobReply):
    user: UserInfo | None = None
    csrf_token: str | None = None


class JobListReply(BaseModel):
    items: list[JobReply]
    next_before: int | None


class CollectionExportPreviewBody(BaseModel):
    config_content: Literal["sanitized", "verbatim"] = "sanitized"
    acknowledge_sensitive_config: bool = False
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str | None = None
    hostnames: list[str] | None = Field(default=None, max_length=10000)
    include: Literal["all", "config", "logs"] = "config"
    with_device_summary: bool = True
    on_missing: Literal["error", "skip-host"] = "error"


class SupportCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str | None = None
    source_job: str = Field(pattern=r"^[a-f0-9]{32}$")
    fabric_id: str | None = Field(default=None, max_length=256)
    phase: Literal["all", "before", "after", "rollback"] = "all"
    split: Literal["none", "phase", "device"] = "none"
    max_size_mib: int = Field(default=100, ge=1, le=1024)
    include_generated_config: bool = True
    include_rollback_config: bool = True
    include_raw_logging: bool = True


class EvidenceCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    inventory_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    source_jobs: dict[str, str] | None = Field(default=None, min_length=1, max_length=10000)
    diagram_records: dict[str, str] | None = Field(default=None, max_length=500)
    include_lab_groups: bool = False
    include_dci_boundaries: bool = False
    scope_id: str | None = None
    hostnames: list[str] | None = Field(default=None, max_length=10000)
    profile: Literal["digital-twin", "ai-analysis"] = "digital-twin"
    config_content: Literal["sanitized", "verbatim"] = "sanitized"
    acknowledge_sensitive_config: bool = False
    at_or_before: str | None = Field(default=None, max_length=64)


    source_job: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    supplement_missing: bool = False


class LocationPlanBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str | None = None
    baseline_job: str = Field(pattern=r"^[a-f0-9]{32}$")
    locations_csv: str = Field(min_length=1, max_length=4 * 1024**2)
    output_rule: str | None = Field(default=None, max_length=80)


class CableDraftBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    artifact_id: str = Field(min_length=1, max_length=128)
    revision: int = Field(ge=0, le=2**63 - 2)
    csv: str = Field(max_length=4 * 1024**2)


class TopologyGenerateBody(BaseModel):
    include_overlay_service: bool = False
    include_materials: bool = False
    materials_include_nodes: bool = False
    include_logical_views: bool = False
    cable_plan_csv: str | None = Field(default=None, max_length=4 * 1024**2)
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str | None = None
    hostnames: list[str] | None = Field(default=None, max_length=10000)
    source_job: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    package_job: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    acknowledge_sensitive_config: bool = False
    supplement_missing: bool = False
    direction: Literal["TD", "LR"] = "TD"
    min_confidence: Literal["low", "medium", "high"] = "low"


class OverlayDiagnosticBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str | None = None
    after_job: str = Field(pattern=r"^[a-f0-9]{32}$")
    fabric_id: str | None = Field(default=None, max_length=256)
    change_set: str | None = Field(default=None, max_length=2 * 1024**2)


class OverlayConvergenceBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str | None = None
    start_job: str = Field(pattern=r"^[a-f0-9]{32}$")
    end_job: str = Field(pattern=r"^[a-f0-9]{32}$")
    consecutive_passes: int = Field(default=2, ge=1, le=100)


class LogDiagnosticBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str | None = None
    source_job: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    hostnames: list[str] | None = Field(default=None, max_length=10000)
    severity: int = Field(default=4, ge=0, le=7)
    window_hours: Literal[0, 1, 24, 168] = 0
    include_patterns: list[str] = Field(default_factory=list, max_length=100)
    exclude_patterns: list[str] = Field(default_factory=list, max_length=100)

    @field_validator("include_patterns", "exclude_patterns")
    @classmethod
    def patterns(cls, values):
        if any(not v.strip() or v.lstrip().startswith("#") or len(v) > 2000 or any(ord(c) < 32 for c in v) for v in values):
            raise ValueError("文字列条件は空行・コメント・制御文字を含めず、各 2000 文字以内で指定してください。")
        return [v.strip() for v in values]


class CollectionExportJobBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str | None = None
    confirmation: str = Field(pattern=r"^[a-f0-9]{64}$")
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")


class JobExportBody(InventoryExportBody):
    format: Literal["zip"] = "zip"
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")


class JobCancelBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reason: str = Field(min_length=1, max_length=500)


class JobPurgeBody(ManagementBody):
    action: Literal["purge", "regenerate"] = "purge"
    job_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    confirmation: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirm_job: str = Field(min_length=1, max_length=32)


class LockRecoveryBody(ManagementBody):
    resource: str = Field(min_length=1, max_length=256)
    confirmation: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirm_resource: str = Field(min_length=1, max_length=256)
    action: Literal["release", "resolve"]


class LockRecoveryItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    resource: str = Field(min_length=1, max_length=256)
    confirmation: str = Field(pattern=r"^[a-f0-9]{64}$")


class LockRecoveryBatchBody(ManagementBody):
    items: list[LockRecoveryItem] = Field(min_length=1, max_length=2000)
    confirm_count: int = Field(ge=1, le=2000)
    action: Literal["release", "resolve"]


class DisplaySettingsReply(BaseModel):
    revision: int
    header_display_name: str
    header_text_color: str
    header_font_size: int
    favicon_preset: str
    favicon_url: str


class LabResourcePreview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    document: str = Field(min_length=1, max_length=131072, repr=False)


class NetworkProfileBody(ManagementBody):
    server: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    revision: int = Field(ge=1)
    data: dict
    release: bool = False
    access_only: StrictBool = False
    rebind_server: StrictBool = False


class ImageDefaultsBody(ManagementBody):
    capability: dict | None = None
    revision: int = Field(ge=0)
    event: int = Field(ge=0)
    resources_revision: int = Field(ge=0)
    artifact_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    artifact_revision: int = Field(ge=1)
    kind: str = Field(max_length=32)
    allowed_projects: list[str] = Field(min_length=1, max_length=1000)
    scopes: list[str] = Field(max_length=1001)
    allocation: dict[str, int] = Field(max_length=2)


class LabResourceBody(ManagementBody, LabResourcePreview):
    revision: int = Field(ge=0)


class DisplaySettingsBody(ManagementBody):
    revision: int = Field(ge=1)
    header_display_name: str = Field(min_length=1, max_length=160)
    header_text_color: str | None = Field(default=None, pattern=r"^(auto|#[a-fA-F0-9]{6})$")
    header_font_size: int | None = Field(default=None, ge=16, le=40)
    favicon_preset: str | None = Field(default=None, pattern=r"^(custom|(cube|network|a)-(blue|red))$")
    favicon_png: str | None = Field(default=None, max_length=699052)


class SSHCredentialBody(ManagementBody):
    source_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    content: str = Field(min_length=1, max_length=65536)


class ErrorReply(BaseModel):
    code: str
    message: str
    request_id: str
    retryable: bool



class EvidenceImportManagementReply(ManagementReply):
    result: JobReply

def create_app(settings: Settings, store: Store):
    from .retention_models import StorageRootsReply, StorageRetentionReply, JobArtifactsReply
    from .lab_transfer_models import LabTransferServersReply, ServerRoutesReply
    from .lab_endpoint_models import LabImageProfileReply, DeviceComparisonReply, LabTopologyReply, CompositionDeviceReply, CompositionAttachmentReply, LabResourceReply, EstimateReply, SavedCapacity, LabCommandReply, LabPackageReply, LabDraftReply, LabCandidatesReply, LabCsvReply, LabEndpointCatalogReply, LabEndpointDiagramReply
    from .lab_registry_models import LabTemplatesReply, BastionRoutesReply
    from .clab_management_models import ClabServersReply, ClabImagesReply, ImageUploadBeginReply, UploadChunkReply, ImageUploadSealReply
    from .device_access_models import DeviceAccessReply, CollectionCLIReply, DeviceKeyScanReply
    from .config import require_restoration_ready
    require_restoration_ready(store.state)
    from . import backup_maintenance
    app = FastAPI(
        title="alred WebUI",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        responses={
            code: {"model": ErrorReply}
            for code in [400, 401, 403, 404, 409, 413, 415, 422, 428, 429, 503]
        },
    )
    app.state.store = store
    iam = IAM(store, settings.workspace)
    from .jobs import Jobs
    from ..runtime_locks import LockError

    jobs = Jobs(store, iam, settings.runtime.root if settings.runtime else None)
    jobs.runtime = settings.runtime
    jobs.lab_route_profile = settings.lab_route_profile
    app.state.jobs = jobs
    inventory = ProjectInventory(iam, jobs)
    allowed_hosts = {urlsplit(origin).netloc for origin in settings.origins}

    def error(request, code, message, status):
        return JSONResponse(
            {
                "code": code,
                "message": message,
                "request_id": getattr(request.state, "request_id", "unavailable"),
                "retryable": status in {429, 503},
            },
            status_code=status,
        )

    @app.exception_handler(WebUIError)
    async def known_error(request, exc):
        actor = getattr(request.state, "ai_actor", None)
        if actor and exc.status in (403, 409, 422, 429):
            from .ai_usage import note
            with store.transaction() as db:
                note(db, actor, store.clock(), request.scope["route"].name, "denied", exc.code)
        return error(request, exc.code, str(exc), exc.status)

    from ..backup_snapshot import BackupSnapshotError
    from ..backup_crypto import BackupCryptoError

    @app.exception_handler(BackupSnapshotError)
    @app.exception_handler(BackupCryptoError)
    async def backup_error(request, exc):
        return error(request, exc.code, str(exc), 409)

    @app.exception_handler(LockError)
    async def lock_error(request, exc):
        return JSONResponse(
            status_code=409,
            content={
                "code": exc.code,
                "message": str(exc),
                "request_id": request.state.request_id,
                "retryable": False,
            },
        )

    @app.exception_handler(ProjectError)
    async def project_error(request, exc):
        status = (
            409
            if exc.code
            in {
                "PROJECT_PENDING",
                "PROJECT_CONFLICT",
                "PROJECT_FILE_CONFLICT",
                "PROJECT_LOCKED",
                "PROJECT_LAB_RUNTIME_UNCONFIRMED",
            }
            else 422
        )
        return error(request, exc.code, str(exc), status)

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        code, message = {
            404: (
                "WEBUI_ENDPOINT_NOT_FOUND",
                "指定された API またはファイルがありません。更新後はサーバーを再起動し、画面を再読み込みしてください。",
            ),
            405: (
                "WEBUI_METHOD_NOT_ALLOWED",
                "この接続先では指定の操作を利用できません。",
            ),
        }.get(exc.status_code, ("WEBUI_HTTP_ERROR", "HTTP 要求を処理できません。"))
        response = error(request, code, message, exc.status_code)
        if exc.headers:
            response.headers.update(exc.headers)
        return response

    @app.exception_handler(RequestValidationError)
    async def bad_body(request, exc):
        if "/check-exceptions/" in request.url.path:
            fields = {"term", "reason", "ticket", "period", "devices", "condition", "examples", "mode", "scope_id", "draft", "generation"}
            field = next((k for e in exc.errors() for k in reversed(e["loc"]) if k in fields), "入力")
            return error(request, "WEBUI_CHECK_EXCEPTION_INPUT", f"{field} の形式・必須項目・上限を確認してください。", 422)
        # Pydantic error objects can contain submitted passwords. Never serialize them.
        return error(
            request, "WEBUI_INPUT_INVALID", "入力形式を確認してください。", 422
        )

    @app.exception_handler(sqlite3.Error)
    async def database_failure(request, exc):
        from .storage_error import busy_status, describe

        route = getattr(request.scope.get("route"), "path", None)
        response = error(
            request,
            "WEBUI_STORAGE_UNAVAILABLE",
            describe(exc, request.state.request_id, route),
            503,
        )
        if busy_status(exc, route, request.method):
            response.headers["Retry-After"] = "1"
        return response

    @app.middleware("http")
    async def security(request, call_next):
        request.state.request_id = secrets.token_hex(12)
        from .storage_error import REQUEST_ID, request_diagnostic
        started = time.monotonic()
        marker = REQUEST_ID.set(request.state.request_id)
        try:
            binary_upload = request.method == "POST" and request.url.path == recovery_api.UPLOAD_PATH
            if request.headers.get("host", "") not in allowed_hosts:
                response = error(
                    request,
                    "WEBUI_HOST_DENIED",
                    "許可されていない接続先です。SSH 等でブラウザー側の port を変更した場合は、起動時の --public-url にブラウザーで開く URL を指定してください。",
                    400,
                )
            elif request.scope["path"] == "/mcp":
                from .ai_mcp import endpoint
                response = await endpoint(jobs, request, settings.origins)
            elif (
                request.method in {"POST", "PUT", "PATCH", "DELETE"}
                and request.headers.get("origin") not in settings.origins
            ):
                response = error(
                    request, "WEBUI_ORIGIN_DENIED", "接続元を検証できません。", 403
                )
            elif (
                request.method in {"POST", "PUT", "PATCH", "DELETE"}
                and request.headers.get("content-type", "").split(";")[0].lower()
                != ("application/octet-stream" if binary_upload else "application/json")
            ):
                response = error(
                    request, "BACKUP_MEDIA" if binary_upload else "WEBUI_JSON_REQUIRED",
                    "暗号化ファイルを送信してください。" if binary_upload else "JSON を使用してください。", 415
                )
            elif request.headers.get("x-alred-ui-contract", UI_CONTRACT) != UI_CONTRACT:
                response = error(
                    request,
                    "WEBUI_UI_VERSION_MISMATCH",
                    "画面とサーバーの更新状態が一致しません。サーバーを再起動し、画面を再読み込みしてください。",
                    409,
                )
            elif (request.url.path.startswith('/api/') and
                  not re.fullmatch(r'/api/v1/admin/backups/jobs/[a-f0-9]{32}(?:/cancel)?', request.url.path) and
                  backup_maintenance.active(store)):
                response = error(request, 'WEBUI_BACKUP_MAINTENANCE', '整合バックアップの取得中です。更新を一時停止しています。バックアップ画面で進捗確認・中断ができます。', 503)
            elif binary_upload:
                # Recovery checks administrator + CSRF before streaming the bounded input.
                response = await call_next(request)
            elif request.method in {"POST", "PUT", "PATCH", "DELETE"}:
                exception_request = "/check-exceptions/" in request.url.path
                limit = (
                    1024 * 1024 if exception_request else
                    38 * 1024 * 1024
                    if re.fullmatch(r'/api/v1/projects/[^/]+/desired/[^/]+/(?:preview|candidates|adoption-candidates)', request.url.path)
                    else
                    1024 * 1024
                    if request.url.path in {'/api/v1/admin/runtime-locks/recover-batch', '/api/v1/admin/display-settings',
                                            '/api/v1/admin/lab-config-templates', '/api/v1/admin/lab-resources', '/api/v1/admin/lab-resources/preview'}
                    else 512 * 1024
                    if request.url.path == '/api/v1/admin/ssh-credentials'
                    else
                    13 * 1024 * 1024
                    if request.url.path == '/api/v1/admin/lab-templates'
                    else 38 * 1024 * 1024
                    if request.url.path.startswith('/api/v1/projects/') and request.url.path.endswith(
                        ('/lab-endpoint-csv', '/lab-endpoint-draft', '/lab-endpoint-generations'))
                    else 38 * 1024 * 1024
                    if request.url.path.startswith('/api/v1/projects/') and request.url.path.endswith(
                        ('/lab-generation-draft', '/lab-reproduction', '/lab-subnet-preview', '/lab-image-profile', '/lab-plan-cli', '/lab-plan-jobs', '/lab-composition-draft', '/lab-composition-attachments', '/lab-composition-device', '/source-files'))
                    else
                    26 * 1024 * 1024
                    if request.url.path.startswith("/api/v1/jobs/") and request.url.path.endswith("/cable-draft")
                    else
                    6 * 1024 * 1024
                    if request.url.path.startswith(("/api/v1/projects/", "/api/v1/temporary-analysis/")) and request.url.path.endswith(("/offline-preview", "/offline-jobs"))
                    else 2 * 1024 * 1024
                    if request.url.path.endswith("/chunk") and (request.url.path.startswith("/api/v1/admin/image-uploads/") or request.url.path.startswith("/api/v1/projects/") and "/evidence-uploads/" in request.url.path)
                    else 512 * 1024
                    if request.url.path.startswith("/api/v1/projects/") and request.url.path.endswith(("/overlay-plan-preview", "/ssh-keys/replace"))
                    else 70 * 1024 * 1024
                    if request.url.path.startswith("/api/v1/projects/") and request.url.path.endswith(("/direct-preview", "/direct-jobs"))
                    else 8 * 1024 * 1024
                    if request.url.path.startswith("/api/v1/projects/")
                    and request.url.path.endswith("/plan")
                    else 16384
                )
                body = bytearray()
                async for chunk in request.stream():
                    body.extend(chunk)
                    if len(body) > limit:
                        break
                if len(body) > limit:
                    response = error(
                        request,
                        "WEBUI_BODY_TOO_LARGE",
                        "入力サイズが上限を超えています。",
                        413,
                    )
                else:
                    request._body = bytes(body)
                    if exception_request:
                        from .large_files import strict_json
                        try:
                            strict_json(request._body)
                        except (ValueError, RecursionError):
                            response = error(request, "WEBUI_CHECK_EXCEPTION_INPUT", "重複のない JSON を指定してください。", 422)
                        else:
                            response = await call_next(request)
                    elif re.match(r"^/api/v1/(?:projects/[^/]+/|admin/)?ai/", request.url.path):
                        from .ai_disclosure import strict_json
                        try:
                            strict_json(request._body)
                        except (ValueError, RecursionError):
                            response = error(request, "AI_INVALID_INPUT", "JSON の形式を確認してください。", 422)
                        else:
                            response = await call_next(request)
                    else:
                        response = await call_next(request)
            else:
                response = await call_next(request)
            response.headers.update(
                {
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                    "Referrer-Policy": "no-referrer",
                    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
                    "X-Request-ID": request.state.request_id,
                    "X-Alred-UI-Contract": UI_CONTRACT,
                }
            )
            if request.url.path.endswith("/route-viewer") and response.status_code == 200:
                allowed = response.headers.get("X-Alred-Viewer-Downloads", "false") == "true"
                del response.headers["X-Alred-Viewer-Downloads"]
                response.headers["Content-Security-Policy"] = (
                    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; "
                    "connect-src 'none'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'; "
                    "sandbox allow-scripts" + (" allow-downloads" if allowed else "")
                )
            return response
        finally:
            if request.scope["path"].startswith("/api/v1/"):
                route = getattr(request.scope.get("route"), "path", None)
                request_diagnostic(route, time.monotonic() - started)
            REQUEST_ID.reset(marker)

    def token(request):
        return request.cookies.get("alred_session", "")

    def session(request, restricted=False, activity=False):
        result = store.session(token(request), restricted=restricted, activity=activity)
        if request.method == "POST" and not hmac.compare_digest(
            store.csrf(token(request)), request.headers.get("x-csrf-token", "")
        ):
            raise WebUIError(
                "WEBUI_CSRF_DENIED",
                "操作の検証に失敗しました。画面を再読み込みしてください。",
                403,
            )
        if "/ai/" in request.url.path:
            request.state.ai_actor = result["user_id"]
        return result

    def peer(request):
        try:
            address = ipaddress.ip_address(request.client.host)
            return str(getattr(address, "ipv4_mapped", None) or address)
        except ValueError:
            # ASGI TestClient only. Deployed clients are numeric socket peer addresses.
            return request.client.host

    def set_session(response, value):
        response.set_cookie(
            "alred_session",
            value,
            max_age=86400,
            httponly=True,
            secure=settings.https,
            samesite="strict",
            path="/",
        )

    @app.get("/api/v1/auth/csrf", response_model=LoginChallengeReply, response_model_exclude_unset=True)
    def challenge():
        cookie, csrf = store.login_challenge()
        response = JSONResponse(LoginChallengeReply(csrf_token=csrf).model_dump())
        response.set_cookie(
            "alred_login",
            cookie,
            max_age=600,
            httponly=True,
            secure=settings.https,
            samesite="strict",
            path="/api/v1/auth/login",
        )
        return response

    @app.post("/api/v1/auth/login", response_model=SessionReply)
    def login(body: LoginBody, request: Request):
        if not store.check_challenge(
            request.cookies.get("alred_login", ""),
            request.headers.get("x-csrf-token", ""),
        ):
            raise WebUIError(
                "WEBUI_CSRF_DENIED", "ログイン画面を再読み込みしてください。", 403
            )
        value = store.login(body.username, body.password, peer(request))
        response = JSONResponse(
            {
                "user": store.user_info(store.session(value, restricted=True)),
                "csrf_token": store.csrf(value),
            }
        )
        set_session(response, value)
        response.delete_cookie(
            "alred_login",
            path="/api/v1/auth/login",
            secure=settings.https,
            httponly=True,
            samesite="strict",
        )
        return response

    @app.get("/api/v1/auth/me", response_model=SessionReply)
    def me(request: Request):
        user = session(request, restricted=True)
        return {"user": store.user_info(user), "csrf_token": store.csrf(token(request))}

    @app.post("/api/v1/auth/logout", response_model=LogoutReply, response_model_exclude_unset=True)
    def logout(request: Request):
        session(request, restricted=True)
        store.logout(token(request))
        response = JSONResponse(LogoutReply(logged_out=True).model_dump())
        response.delete_cookie(
            "alred_session",
            path="/",
            secure=settings.https,
            httponly=True,
            samesite="strict",
        )
        return response

    @app.post("/api/v1/auth/activity", response_model=ActivityReply, response_model_exclude_unset=True)
    def activity(request: Request):
        current = session(request, restricted=True)
        return {"user": store.user_info(store.record_activity(token(request), current))}

    @app.post("/api/v1/auth/password", response_model=SessionReply)
    def password(body: PasswordBody, request: Request):
        session(request, restricted=True)
        value = store.change_password(
            token(request),
            body.current_password,
            body.new_password,
            body.confirm_password,
            peer(request),
        )
        response = JSONResponse(
            {
                "user": store.user_info(store.session(value)),
                "csrf_token": store.csrf(value),
            }
        )
        set_session(response, value)
        return response

    @app.get("/api/v1/admin/accounts", response_model=AccountListReply)
    def accounts(
        request: Request,
        q: str = Query(default="", max_length=64),
        offset: int = Query(default=0, ge=0, le=1000000),
        limit: int = Query(default=25, ge=1, le=100),
    ):
        session(request)
        return store.list_accounts(token(request), q, offset, limit)

    @app.post(
        "/api/v1/admin/accounts", response_model=CreateAccountReply, status_code=201
    )
    def create_account(body: CreateAccountBody, request: Request):
        session(request)
        if not body.account_only:
            raise WebUIError(
                "WEBUI_ACCOUNT_ONLY_REQUIRED",
                "アカウントのみ作成することを確認してください。",
                422,
            )
        value, created = store.create_account(
            token(request),
            body.username,
            body.temporary_password,
            body.confirm_password,
            body.current_password,
            body.reason,
            peer(request),
        )
        response = JSONResponse(
            {
                "account": created,
                "user": store.user_info(store.session(value)),
                "csrf_token": store.csrf(value),
            },
            status_code=201,
        )
        set_session(response, value)
        return response

    @app.post(
        "/api/v1/admin/accounts/{account_id}/actions", response_model=CreateAccountReply
    )
    def account_action(account_id: str, body: AccountActionBody, request: Request):
        session(request)
        value, updated = store.change_account(
            token(request),
            account_id,
            body.action,
            body.revision,
            body.current_password,
            body.reason,
            peer(request),
            body.temporary_password,
            body.confirm_password,
        )
        response = JSONResponse(
            {
                "account": updated,
                "user": store.user_info(store.session(value)),
                "csrf_token": store.csrf(value),
            }
        )
        set_session(response, value)
        return response

    @app.get("/api/v1/admin/ip-locks", response_model=IPLockListReply)
    def ip_locks(
        request: Request,
        offset: int = Query(default=0, ge=0, le=1000000),
        limit: int = Query(default=25, ge=1, le=100),
    ):
        session(request)
        return store.list_ip_locks(token(request), offset, limit)

    @app.post("/api/v1/admin/ip-locks/release", response_model=ReleaseIPReply)
    def release_ip(body: ReleaseIPBody, request: Request):
        session(request)
        value, released = store.release_ip_lock(
            token(request),
            body.ip,
            body.until_at,
            body.current_password,
            body.reason,
            peer(request),
        )
        response = JSONResponse(
            {
                **released,
                "user": store.user_info(store.session(value)),
                "csrf_token": store.csrf(value),
            }
        )
        set_session(response, value)
        return response

    def management_reply(result, *, model=None):
        value, changed = result
        payload = {
            "result": changed,
            "user": store.user_info(store.session(value)),
            "csrf_token": store.csrf(value),
        }
        if model is not None:
            payload = model.model_validate(payload).model_dump(exclude_unset=True)
        response = JSONResponse(payload)
        set_session(response, value)
        return response

    from .exception_rules import routes as exception_routes
    exception_routes(app, inventory, token, session, peer, management_reply)
    from .resource_allocation import register_routes as register_allocation_routes
    register_allocation_routes(app, inventory, jobs, token, session, peer, management_reply)
    from .vlan_policy import register_routes as register_vlan_policy_routes
    register_vlan_policy_routes(app, inventory, jobs, token, session, peer, management_reply)
    from .desired_state import register_routes as register_desired_routes
    register_desired_routes(app, inventory, jobs, token, session)
    from .work_policy import register_routes as register_work_policy_routes
    register_work_policy_routes(app, iam, token, session, peer, management_reply)
    from .overlay_requests import register_routes as register_overlay_request_routes
    register_overlay_request_routes(app, inventory, jobs, token, session, peer, management_reply)

    from .overlay_auto import register_routes as register_auto_routes
    register_auto_routes(app, inventory, jobs, token, session, peer, management_reply)
    from .overlay_completion import register_routes as register_completion_routes
    register_completion_routes(app, inventory, jobs, token, session, peer, management_reply)
    from .overlay_recovery import register_routes as register_recovery_routes
    register_recovery_routes(app, inventory, jobs, token, session, peer, management_reply)

    def match_revision(request, revision):
        header = request.headers.get("if-match")
        if header is None:
            raise WebUIError(
                "WEBUI_PRECONDITION_REQUIRED",
                "If-Match に確認した revision を指定してください。",
                428,
            )
        if header != f'"{revision}"':
            raise WebUIError(
                "WEBUI_CONFLICT", "確認した revision が一致しません。", 409
            )

    @app.get("/api/v1/admin/syslog", response_model=SyslogDestinationsReply, response_model_exclude_unset=True)
    def syslog_list(request: Request):
        session(request)
        from .syslog import list_destinations

        return list_destinations(store, token(request))

    @app.get('/api/v1/admin/lab-config-templates', response_model=dict)
    def config_templates_list(request: Request):
        session(request)
        from .lab_resources import config_catalog
        with store.transaction() as db:
            _,failure=store._administrator(db,token(request),"lab.config.templates.read")
            if failure:
                raise failure
            return config_catalog(db)

    @app.post('/api/v1/admin/lab-config-templates', response_model=ManagementReply)
    def config_templates_write(body: LabResourceBody, request: Request):
        session(request)
        match_revision(request, body.revision)
        from .lab_resources import save_catalog
        return management_reply(save_catalog(store,token(request),body,peer(request)))

    @app.get('/api/v1/admin/lab-resources', response_model=LabResourceReply)
    def lab_resources_get(request: Request):
        session(request)
        from .lab_resources import view
        return view(store, token(request))

    @app.post('/api/v1/admin/lab-resources/preview', response_model=LabResourceReply)
    def lab_resources_preview(body: LabResourcePreview, request: Request):
        session(request)
        from .lab_resources import view
        return view(store, token(request), body.document)

    @app.post('/api/v1/admin/lab-resources', response_model=ManagementReply)
    def lab_resources_post(body: LabResourceBody, request: Request):
        session(request)
        match_revision(request, body.revision)
        from .lab_resources import save
        return management_reply(save(store, token(request), body, peer(request)))

    @app.get('/api/v1/admin/lab-templates', response_model=LabTemplatesReply, response_model_exclude_unset=True)
    def lab_templates_list(request: Request, server_id: str = Query(pattern=r'^[a-z0-9][a-z0-9_-]{0,63}$')):
        session(request)
        from .lab_templates import view
        return view(store, token(request), server_id)

    @app.post('/api/v1/admin/lab-templates', response_model=ManagementReply)
    def lab_templates_save(body: LabTemplateBody, request: Request):
        session(request)
        match_revision(request, body.revision)
        from .lab_templates import save
        return management_reply(save(store, token(request), body, peer(request)))

    @app.get('/api/v1/admin/clab-images', response_model=ClabImagesReply)
    def clab_images_view(request: Request):
        session(request)
        from .clab_images import Images
        return Images(inventory,jobs).listing(token(request))

    @app.get("/api/v1/admin/clab-networks")
    def lab_networks(request: Request, server: str):
        session(request)
        from .lab_management import admin
        return admin(jobs, token(request), server)

    @app.post("/api/v1/admin/clab-networks", response_model=ManagementReply)
    def save_lab_network(body: NetworkProfileBody, request: Request):
        session(request)
        match_revision(request, body.revision)
        from .lab_management import save
        return management_reply(save(jobs, token(request), body, peer(request)))

    @app.post("/api/v1/admin/clab-images/defaults", response_model=ManagementReply)
    def image_defaults_save(body: ImageDefaultsBody, request: Request):
        session(request)
        match_revision(request, body.revision)
        from .image_defaults import save
        return management_reply(save(store, token(request), body, peer(request)))

    @app.get("/api/v1/admin/local-image-list")
    def local_image_list(request: Request, server: str, revision: int):
        session(request)
        from .clab_images import Images
        return Images(inventory,jobs).local_listing(token(request),server,revision)

    @app.get('/api/v1/admin/image-status', response_model=ImageStatusReply)
    def image_status(request: Request):
        session(request)
        from .clab_servers import view
        from .clab_images import Images
        from ..clab_image_import import status
        servers = view(jobs,token(request))["items"]
        catalog = Images(inventory,jobs).listing(token(request))["items"]
        return dict(items=[status(item,catalog) for item in servers])

    @app.post('/api/v1/admin/image-import-jobs',response_model=ManagementReply)
    def image_import_job(body: LocalImageBody,request: Request):
        session(request)
        if request.headers.get('idempotency-key') != body.request_key:
            raise WebUIError('WEBUI_JOB_INPUT','受付キーを確認してください。',422)
        from .clab_images import Images
        from ..clab_servers import ServerError
        try:
            return management_reply(Images(inventory,jobs).submit(token(request),None,body,peer(request)))
        except ServerError as exc:
            raise WebUIError(exc.code,str(exc),409) from exc

    @app.post('/api/v1/admin/image-preview-jobs',response_model=ManagementReply)
    def image_preview_job(body: ClabImagePreviewBody,request: Request):
        session(request)
        if request.headers.get('idempotency-key')!=body.request_key:
            raise WebUIError('WEBUI_JOB_INPUT','受付キーを確認してください。',422)
        from .clab_image_previews import submit
        from ..clab_servers import ServerError
        try: return management_reply(submit(jobs,token(request),body,peer(request)))
        except ServerError as exc:
            raise WebUIError(exc.code,str(exc),409) from exc

    @app.post('/api/v1/admin/image-load-jobs',response_model=ManagementReply)
    def image_load_job(body: ClabImageInstallBody,request: Request):
        session(request)
        if request.headers.get('idempotency-key')!=body.request_key:
            raise WebUIError('WEBUI_JOB_INPUT','受付キーを確認してください。',422)
        from .clab_image_installs import submit
        from ..clab_servers import ServerError
        try: return management_reply(submit(jobs,token(request),body,peer(request)))
        except ServerError as exc:
            raise WebUIError(exc.code,str(exc),409) from exc

    @app.post('/api/v1/admin/image-uploads', response_model=ImageUploadBeginReply)
    def image_upload_begin(body: ImageUploadBody, request: Request):
        session(request)
        from .clab_images import Images
        return Images(inventory,jobs).begin(token(request),'image-catalog',body)

    @app.post('/api/v1/admin/image-uploads/{upload_id}/chunk', response_model=UploadChunkReply)
    def image_upload_chunk(upload_id: str, body: EvidenceChunkBody, request: Request):
        session(request)
        from .clab_images import Images
        from .evidence_imports import valid_id
        valid_id(upload_id)
        return Images(inventory,jobs).chunk(token(request),'image-catalog',upload_id,body)

    @app.post('/api/v1/admin/image-uploads/{upload_id}/seal', response_model=ImageUploadSealReply)
    def image_upload_seal(upload_id: str, request: Request):
        session(request)
        from .clab_images import Images
        from .evidence_imports import valid_id
        valid_id(upload_id)
        return Images(inventory,jobs).seal(token(request),'image-catalog',upload_id)

    @app.post('/api/v1/admin/image-uploads/{upload_id}/jobs', response_model=ManagementReply)
    def image_upload_register(upload_id: str, body: ImageRegisterBody, request: Request):
        session(request)
        from .clab_images import Images
        from .evidence_imports import valid_id
        valid_id(upload_id)
        return management_reply(Images(inventory,jobs).submit(token(request),upload_id,body,peer(request)))

    @app.post("/api/v1/admin/clab-onboarding", response_model=ManagementReply)
    def clab_onboarding_submit(body: OnboardingBody, request: Request):
        session(request)
        match_revision(request, body.revision)
        if request.headers.get("idempotency-key") != body.request_key:
            raise WebUIError("WEBUI_JOB_INPUT", "受付キーを確認してください。", 422)
        from .clab_onboarding import submit
        return management_reply(submit(jobs, token(request), body, peer(request)))

    @app.get("/api/v1/admin/clab-onboarding/{ident}")
    def clab_onboarding_status(ident: str, request: Request):
        session(request)
        from .clab_onboarding import status
        return status(jobs, token(request), ident)

    @app.get("/api/v1/admin/clab-servers", response_model=ClabServersReply, response_model_exclude_unset=True)
    def clab_servers_list(request: Request):
        session(request)
        from .clab_servers import view
        return view(jobs, token(request))

    @app.get("/api/v1/admin/clab-trials")
    def clab_trial_view(request: Request, server: str, project: str, pattern: str="linux",
                        method: str|None=None, choice: str|None=None, linux_method: str|None=None,
                        linux_choice: str|None=None, external_network: str|None=None, cpu: int|None=None, memory_mib: int|None=None):
        session(request)
        from .clab_servers import trial_view
        return trial_view(jobs,token(request),server,project,pattern,method,choice, linux_method=linux_method,linux_choice=linux_choice,external_network=external_network,cpu=cpu,memory_mib=memory_mib)

    @app.post("/api/v1/admin/clab-servers", response_model=ManagementReply)
    def clab_servers_save(body: ClabServerBody, request: Request):
        session(request)
        match_revision(request, body.revision)
        from .clab_servers import save
        return management_reply(save(store, token(request), body.model_dump(), peer(request)))

    @app.post('/api/v1/admin/clab-probe-jobs', response_model=ManagementReply)
    def clab_probe_job(body: ClabProbeBody, request: Request):
        session(request)
        match_revision(request, body.revision)
        if request.headers.get('idempotency-key') != body.request_key:
            raise WebUIError('WEBUI_JOB_INPUT', '受付キーを確認してください。', 422)
        from .clab_servers import submit_probe
        return management_reply(submit_probe(jobs, token(request), body, peer(request)))

    @app.post('/api/v1/admin/clab-setup-jobs', response_model=ManagementReply)
    def clab_setup_job(body: ClabSetupBody, request: Request):
        session(request)
        match_revision(request, body.revision)
        if request.headers.get('idempotency-key') != body.request_key:
            raise WebUIError('WEBUI_JOB_INPUT', '受付キーを確認してください。', 422)
        from .clab_servers import submit_probe
        return management_reply(submit_probe(jobs, token(request), body, peer(request)))

    recovery_api.register(app,store,session,token,peer,management_reply,ManagementReply)
    from . import environment_api
    environment_api.register(app,settings,store,session,token,peer,management_reply,ManagementReply)

    @app.get('/api/v1/admin/backups',response_model=BackupListingReply,response_model_exclude_none=True)
    def backup_listing(request: Request, limit: int = Query(default=1000, ge=1, le=1000), offset: int = Query(default=0, ge=0), query: str = Query(default="", max_length=128), inspect: bool = False):
        session(request)
        from .backups import listing
        return listing(store,token(request),limit,offset,query,inspect)

    @app.post('/api/v1/admin/backups/policy', response_model=ManagementReply)
    def backup_policy(body: BackupPolicyBody, request: Request):
        session(request)
        match_revision(request,body.revision)
        from .backups import configure
        return management_reply(configure(store,token(request),body,peer(request)))

    @app.post('/api/v1/admin/backups/plan',response_model=BackupPlanReply)
    def backup_plan(body: BackupPlanBody, request: Request):
        session(request)
        from .backups import plan
        return plan(store,settings,token(request),body)

    @app.post('/api/v1/admin/backups/create', response_model=ManagementReply)
    def backup_create(body: BackupCreateBody, request: Request):
        session(request)
        if request.headers.get('idempotency-key')!=body.request_key:
            raise WebUIError('WEBUI_JOB_INPUT','受付キーを確認してください。',422)
        from .backups import submit
        return management_reply(submit(jobs,settings,token(request),body,peer(request)))

    @app.get('/api/v1/admin/backups/jobs/{ident}', response_model=JobReply)
    def backup_status(ident: str, request: Request):
        # This authentication uses the same session rules without a DB write
        # during the consistent snapshot's writer barrier.
        return backup_maintenance.status(jobs,token(request),ident)

    @app.post('/api/v1/admin/backups/jobs/{ident}/cancel',response_model=BackupCancelReply)
    def backup_cancel(ident: str, request: Request):
        return backup_maintenance.cancel(jobs,token(request),ident,request.headers.get('x-csrf-token',''))

    def verified_backup(ident: str, request: Request):
        session(request)
        from .backups import download
        with download(store, token(request), settings, ident) as verified:
            yield verified

    @app.get('/api/v1/admin/backups/{ident}/download', response_class=StreamingResponse, responses=ZIP_RESPONSES)
    def backup_download(verified=Depends(verified_backup, scope="request")):
        value, chunks = verified
        return StreamingResponse(chunks,media_type='application/zip',headers={'Content-Length':str(value.size),'Content-Disposition':'attachment; filename="'+value.path.name+'"'})

    @app.get('/api/v1/admin/clab-server-routes', response_model=ServerRoutesReply)
    def clab_server_routes(request: Request, server_id: str, project_id: str):
        session(request)
        from .clab_connection import choices
        from .clab_servers import translated
        from ..clab_servers import ServerError
        try:
            return choices(jobs, token(request), server_id, project_id)
        except ServerError as exc:
            raise translated(exc) from exc

    @app.post("/api/v1/admin/syslog", response_model=ManagementReply)
    def syslog_change(body: SyslogBody, request: Request):
        session(request)
        match_revision(request, body.revision)
        from .syslog import change

        return management_reply(
            change(store, token(request), body.model_dump(), peer(request))
        )

    @app.get("/api/v1/iam/scopes/{scope_id}/approval-policy", response_model=ApprovalPolicyReply, response_model_exclude_unset=True)
    def approval_policy_get(scope_id: str, request: Request):
        session(request)
        from .approval_policy import view
        return view(iam, token(request), scope_id)

    @app.post("/api/v1/iam/scopes/{scope_id}/approval-policy", response_model=ManagementReply)
    def approval_policy_post(scope_id: str, body: ApprovalPolicyBody, request: Request):
        session(request)
        from .approval_policy import update
        return management_reply(update(iam, token(request), scope_id, body, peer(request)))

    @app.get("/api/v1/iam/scopes/{scope_id}/policy", response_model=RolePolicyReply, response_model_exclude_unset=True)
    def role_policy_get(scope_id: str, request: Request):
        session(request)
        from .role_policy import view

        return view(iam, token(request), scope_id)

    @app.post("/api/v1/iam/scopes/{scope_id}/policy", response_model=ManagementReply)
    def role_policy_post(scope_id: str, body: RolePolicyBody, request: Request):
        session(request)
        match_revision(request, body.revision)
        from .role_policy import update

        return management_reply(
            update(
                iam,
                token(request),
                scope_id,
                body.revision,
                body.roles,
                body.current_password,
                body.reason,
                peer(request),
            )
        )

    @app.post("/api/v1/projects/{project_id}/health-observation", response_model=ObservationReply, response_model_exclude_unset=True)
    def health_observation(project_id: str, body: ObservationBody, request: Request):
        from .health_observation import select
        return select(inventory, jobs, token(request), project_id, body.scope_id,
                      body.targets, body.profiles, body.observation, inspection=body.inspection)

    @app.get("/api/v1/projects/{project_id}/device-groups", response_model=DeviceGroupsReply, response_model_exclude_unset=True)
    def device_groups_get(project_id: str, request: Request, scope_id: str | None = None):
        session(request)
        from .device_group_selection import catalog
        return catalog(inventory, jobs, token(request), project_id, scope_id)

    @app.get("/api/v1/projects/{project_id}/collection-policy", response_model=CollectionPolicyReply, response_model_exclude_unset=True)
    def collection_policy_get(project_id: str, request: Request):
        session(request)
        from .execution_policy import summary
        return summary(inventory, jobs, token(request), project_id)

    @app.get("/api/v1/projects/{project_id}/execution-policy", response_model=ExecutionPolicyReply, response_model_exclude_unset=True)
    def execution_policy_get(project_id: str, request: Request):
        session(request)
        from .execution_policy import view
        return view(inventory, jobs, token(request), project_id)

    @app.post("/api/v1/projects/{project_id}/execution-policy", response_model=ManagementReply)
    def execution_policy_set(project_id: str, body: ExecutionPolicyBody, request: Request):
        session(request)
        from .execution_policy import update
        return management_reply(update(inventory, jobs, token(request), project_id, body, peer(request)))

    from .waiting import register as register_waiting
    register_waiting(app, store, token, session, peer, management_reply, match_revision, ManagementReply)

    @app.get("/api/v1/preferences", response_model=PreferencesReply, response_model_exclude_unset=True)
    def preferences_get(request: Request):
        session(request)
        from .preferences import access

        return access(store, token(request))

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon_get():
        from .display_settings import image
        content, media_type = image(store)
        return Response(content, media_type=media_type)

    @app.get("/favicon-presets/{preset_id}", include_in_schema=False)
    def favicon_preset_get(preset_id: str):
        from .favicon import preset
        return Response(preset(preset_id), media_type="image/svg+xml")

    @app.get("/api/v1/branding", response_model=DisplaySettingsReply)
    def branding_get():
        from .display_settings import branding
        return branding(store)

    @app.get("/api/v1/display-settings", response_model=DisplaySettingsReply)
    def display_settings_get(request: Request):
        session(request)
        from .display_settings import view
        return view(store, token(request))

    @app.post("/api/v1/admin/display-settings", response_model=ManagementReply)
    def display_settings_post(body: DisplaySettingsBody, request: Request):
        session(request)
        match_revision(request, body.revision)
        from .display_settings import save
        return management_reply(save(store, token(request), body, peer(request)))

    @app.post("/api/v1/preferences", response_model=PreferencesReply, response_model_exclude_unset=True)
    def preferences_post(body: PreferencesBody, request: Request):
        session(request)
        match_revision(request, body.revision)
        from .preferences import access

        return access(store, token(request), body.model_dump())

    @app.get("/api/v1/iam/assignable-scopes", response_model=AssignableScopesReply, response_model_exclude_unset=True)
    def assignable(request: Request):
        session(request)
        return iam.manageable(token(request))

    @app.post("/api/v1/iam/members/batch", response_model=ManagementReply)
    def batch_members(body: BatchMemberBody, request: Request):
        session(request)
        if (body.temporary_password is None) != (body.confirm_password is None):
            raise WebUIError(
                "WEBUI_INPUT_INVALID",
                "仮パスワードと確認入力を両方指定してください。",
                422,
            )
        return management_reply(
            iam.batch_members(
                token(request),
                body.username,
                [a.model_dump() for a in body.assignments],
                body.revisions,
                body.current_password,
                body.reason,
                peer(request),
                (body.temporary_password, body.confirm_password)
                if body.temporary_password is not None
                else None,
            )
        )

    @app.get("/api/v1/admin/audit/usage", response_model=AuditUsageReply, response_model_exclude_unset=True)
    def audit_usage(request: Request):
        session(request)
        from .audit_usage import web_usage

        return web_usage(store, token(request))

    @app.get("/api/v1/admin/audit/settings", response_model=AuditSettingsReply, response_model_exclude_unset=True)
    def audit_settings_get(request: Request):
        session(request)
        from .audit_settings import view

        return view(store, token(request))

    @app.post("/api/v1/admin/audit/settings/preview", response_model=AuditRetentionPreviewReply, response_model_exclude_unset=True)
    def audit_settings_preview(body: RetentionPreviewBody, request: Request):
        session(request)
        from .audit_settings import preview

        return preview(store, token(request), body.retention_days)

    @app.post("/api/v1/admin/audit/settings", response_model=ManagementReply)
    def audit_settings_post(body: RetentionBody, request: Request):
        session(request)
        match_revision(request, body.revision)
        from .audit_settings import save

        return management_reply(
            save(
                store,
                token(request),
                body.revision,
                body.confirmation,
                body.signature,
                body.current_password,
                body.reason,
                peer(request),
            )
        )

    @app.get("/api/v1/admin/audit", response_model=AuditPageReply, response_model_exclude_unset=True)
    def audit_records(
        request: Request,
        start: str | None = Query(default=None, max_length=64),
        end: str | None = Query(default=None, max_length=64),
        actor: str = Query(default="", max_length=128),
        action: str = Query(default="", max_length=128),
        outcome: str = Query(default="", max_length=128),
        limit: int = Query(default=50, ge=1, le=200),
        snapshot_id: int | None = Query(default=None, ge=0, le=2**63 - 1),
        snapshot_hash: str | None = Query(default=None, pattern=r"^[a-f0-9]{64}$"),
        before_id: int | None = Query(default=None, ge=0, le=2**63 - 1),
    ):
        session(request)
        return read_audit(
            store,
            token(request),
            AuditFilters(start, end, actor, action, outcome),
            limit=limit,
            snapshot_id=snapshot_id,
            snapshot_hash=snapshot_hash,
            before_id=before_id,
        )

    @app.post("/api/v1/admin/audit/export", response_model=AuditExportReply, response_model_exclude_unset=True)
    def audit_export(body: AuditExportBody, request: Request):
        session(request)
        return read_audit(
            store,
            token(request),
            AuditFilters(body.start, body.end, body.actor, body.action, body.outcome),
            exporting=True,
            format=body.format,
            snapshot_id=body.snapshot_id,
            snapshot_hash=body.snapshot_hash,
        )

    @app.get("/api/v1/admin/projects", response_model=ProjectListReply)
    def projects(request: Request):
        session(request)
        return iam.projects(token(request))

    @app.post("/api/v1/admin/projects", response_model=ManagementReply)
    def register_project(body: ProjectBody, request: Request):
        session(request)
        return management_reply(
            iam.register(
                token(request),
                body.directory,
                body.name,
                body.environment,
                body.owner_username,
                body.current_password,
                body.reason,
                peer(request),
                mode=body.mode,
                expected_root=body.expected_root,
            )
        )

    @app.get("/api/v1/admin/projects/directory", response_model=ProjectDirectoryReply)
    def project_directory(
        request: Request,
        directory: str = Query(min_length=1, max_length=512),
        mode: Literal["register", "create"] = "register",
    ):
        session(request)
        return iam.directory(token(request), directory, mode)

    @app.get("/api/v1/projects/{project_id}/inventory", response_model=ProjectInventoryReply, response_model_exclude_unset=True)
    def project_inventory(
        project_id: str, request: Request, scope_id: str | None = None
    ):
        session(request)
        return inventory.read(token(request), project_id, scope_id)

    @app.get("/api/v1/projects/{project_id}/inspection-maintenance", response_model=InspectionWindowListing, response_model_exclude_unset=True)
    def inspection_windows(project_id: str, request: Request):
        from .inspection_maintenance import listing
        session(request)
        return {"items": listing(inventory, token(request), project_id)}

    @app.post("/api/v1/projects/{project_id}/inspection-maintenance", response_model=ManagementReply)
    def create_inspection_window(project_id: str, body: InspectionMaintenanceBody, request: Request):
        from .inspection_maintenance import mutate
        session(request)
        return management_reply(mutate(inventory, token(request), project_id, body, peer(request)))

    @app.post("/api/v1/projects/{project_id}/inspection-maintenance/{window_id}/end", response_model=ManagementReply)
    def end_inspection_window(project_id: str, window_id: str, body: ManagementBody, request: Request):
        from .inspection_maintenance import mutate
        session(request)
        return management_reply(mutate(inventory, token(request), project_id, body, peer(request), window_id))

    @app.get("/api/v1/projects/{project_id}/device-saved-status", response_model=SavedStatusReply)
    def device_saved_status(project_id: str, request: Request, hostnames: str, scope_id: str | None = None):
        session(request)
        from .device_saved_status import listing
        return listing(inventory, jobs, token(request), project_id, scope_id, hostnames)

    @app.post("/api/v1/projects/{project_id}/config-search", response_model=ConfigSearchReply)
    def saved_config_search(project_id: str, request: Request, body: ConfigSearchBody):
        session(request)
        from ..config_search import ConfigSearch
        from .device_configs import search_configs
        query = ConfigSearch(body.term, body.mode, body.case_sensitive)
        return search_configs(inventory, jobs, token(request), project_id, body.scope_id, query)

    @app.get("/api/v1/projects/{project_id}/config-checks", response_model=ConfigCheckReply, deprecated=True)
    def saved_config_checks(project_id: str, request: Request, scope_id: str, check: Literal["stp"]):
        session(request)
        from ..config_search import ConfigSearch
        from .device_configs import search_configs
        result = search_configs(inventory, jobs, token(request), project_id, scope_id, ConfigSearch("spanning-tree"))
        return {**result, "version": "stp-lines-1"}

    @app.get("/api/v1/projects/{project_id}/devices/{hostname}/config", response_model=ConfigView | ConfigUnavailable,
             responses={200: {"content": {"text/plain": {"schema": {"type": "string"}}}}})
    def device_config(project_id: str, hostname: str, request: Request,
                      scope_id: str | None = None, mode: Literal["sanitized", "verbatim"] = "sanitized",
                      download: bool = False, before: str | None = None, after: str | None = None, record_id: str | None = None, comparison: Literal["git", "collection"] = "git"):
        session(request)
        from .device_configs import read_config
        result = read_config(inventory, jobs, token(request), project_id, hostname, scope_id, mode,
                             download=download, before=before, after=after, record_id=record_id, comparison=comparison)
        if download and result['available']:
            from fastapi.responses import Response
            return Response(result['content'], media_type="text/plain; charset=utf-8",
                            headers={"Content-Disposition": f'attachment; filename="{hostname}.{mode}.cfg"', "Cache-Control": "no-store"})
        return result

    @app.get("/api/v1/projects/{project_id}/devices/{hostname}/log", response_model=LogView | LogUnavailable | LogCandidates,
             responses={200: {"content": {"text/plain": {"schema": {"type": "string"}}}}})
    def device_log(project_id: str, hostname: str, request: Request,
                   scope_id: str | None = None, mode: Literal["sanitized", "verbatim"] = "sanitized",
                   download: bool = False, record_id: str | None = None, before: str | None = None, after: str | None = None, command_id: str | None = Query(default=None, min_length=1, max_length=256), presentation: Literal["readable", "technical"] = "readable", selection_only: bool = False, comparison_offset: int = Query(default=0, ge=0)):
        session(request)
        from .device_logs import read_log
        return read_log(inventory, jobs, token(request), project_id, hostname, scope_id, mode,
                        download=download, record_id=record_id, before=before, after=after, command_id=command_id, presentation=presentation, selection_only=selection_only, comparison_offset=comparison_offset)

    @app.post("/api/v1/projects/{project_id}/support-create-preview", response_model=SupportCreatePreviewReply, response_model_exclude_unset=True)
    def support_preview(project_id: str, body: SupportCreateBody, request: Request):
        session(request)
        from .support_packages import SupportPackages
        from ..collection_catalog import CatalogError
        from ..operation import OperationError
        try:
            return SupportPackages(inventory, jobs).prepare(token(request), project_id, body)
        except (CatalogError, ProjectError, OperationError) as exc:
            raise WebUIError(getattr(exc, "code", "BUNDLE_CREATE_FAILED"), str(exc), 409) from exc

    @app.post("/api/v1/projects/{project_id}/support-create-jobs", status_code=202, response_model=JobReply)
    def support_job(project_id: str, body: CollectionExportJobBody, request: Request):
        session(request)
        from .support_packages import SupportPackages
        return SupportPackages(inventory, jobs).enqueue(token(request), project_id, body)

    from .generation_preview_models import LabSelectionReply

    @app.post("/api/v1/projects/{project_id}/lab-selection", response_model=LabSelectionReply, response_model_exclude_unset=True)
    def lab_selection(project_id: str, body: EvidenceCreateBody, request: Request):
        session(request)
        from .evidence_packages import EvidencePackages
        from ..collection_catalog import CatalogError
        from ..portable_evidence import EvidencePackageError
        try:
            return EvidencePackages(inventory, jobs).diagram(token(request), project_id, body, settings)
        except (CatalogError, ProjectError, EvidencePackageError, UnicodeError, OSError) as exc:
            raise WebUIError("WEBUI_LAB_SELECTION", "固定資料の構成図を生成できません。一覧から対象を確認してください。", 409) from exc

    @app.post("/api/v1/projects/{project_id}/evidence-create-preview", response_model=EvidenceCreatePreviewReply, response_model_exclude_unset=True)
    def evidence_preview(project_id: str, body: EvidenceCreateBody, request: Request):
        session(request)
        from .evidence_packages import EvidencePackages
        from ..collection_catalog import CatalogError
        try:
            return EvidencePackages(inventory, jobs).prepare(token(request), project_id, body)
        except (CatalogError, ProjectError) as exc:
            raise WebUIError(getattr(exc, "code", "EVIDENCE_CATALOG_INPUT"), str(exc), 409) from exc

    @app.post("/api/v1/projects/{project_id}/evidence-create-jobs", status_code=202, response_model=JobReply)
    def evidence_job(project_id: str, body: CollectionExportJobBody, request: Request):
        session(request)
        from .evidence_packages import EvidencePackages
        return EvidencePackages(inventory, jobs).enqueue(token(request), project_id, body)

    from .topology_models import SavedTopologyReply

    @app.get("/api/v1/projects/{project_id}/topology-view", response_model=SavedTopologyReply, response_model_exclude_unset=True)
    def topology_saved_view(project_id: str, request: Request, scope_id: str | None = None, generation: str | None = Query(default=None, pattern=r"^[a-f0-9]{32}$")):
        session(request)
        from .topology_read import saved_view
        return saved_view(inventory, jobs, token(request), project_id, scope_id, generation)

    @app.post("/api/v1/projects/{project_id}/topology-preview", response_model=TopologyPreviewReply, response_model_exclude_unset=True)
    def topology_preview(project_id: str, body: TopologyGenerateBody, request: Request):
        session(request)
        from .topology_generation import TopologyGenerations
        from ..collection_catalog import CatalogError
        from ..portable_evidence import EvidencePackageError
        try:
            return TopologyGenerations(inventory, jobs, settings).prepare(token(request), project_id, body)
        except (CatalogError, ProjectError, EvidencePackageError) as exc:
            raise WebUIError(getattr(exc, "code", "WEBUI_TOPOLOGY_INPUT"), str(exc), 409) from exc

    @app.post("/api/v1/projects/{project_id}/topology-jobs", status_code=202, response_model=JobReply)
    def topology_job(project_id: str, body: CollectionExportJobBody, request: Request):
        session(request)
        from .topology_generation import TopologyGenerations
        return TopologyGenerations(inventory, jobs).enqueue(token(request), project_id, body)

    @app.get("/api/v1/jobs/{ident}/cable-draft", response_model=CableDraftReply, response_model_exclude_unset=True)
    def cable_draft_read(ident: str, request: Request, artifact_id: str = Query(min_length=1, max_length=128)):
        session(request)
        from .cable_drafts import manage
        from ..collection_catalog import CatalogError
        try:
            return manage(inventory, jobs, token(request), ident, artifact_id)
        except (CatalogError, ProjectError) as exc:
            raise WebUIError(exc.code, str(exc), 409 if exc.code == 'PROJECT_CONFLICT' else 422) from exc

    @app.post("/api/v1/jobs/{ident}/cable-draft", response_model=CableDraftReply, response_model_exclude_unset=True)
    def cable_draft_save(ident: str, body: CableDraftBody, request: Request):
        session(request)
        from .cable_drafts import manage
        from ..collection_catalog import CatalogError
        try:
            return manage(inventory, jobs, token(request), ident, body.artifact_id, body)
        except (CatalogError, ProjectError) as exc:
            raise WebUIError(exc.code, str(exc), 409 if exc.code == 'PROJECT_CONFLICT' else 422) from exc

    @app.post("/api/v1/projects/{project_id}/location-plan-preview", response_model=LocationPlanPreviewReply, response_model_exclude_unset=True)
    def location_plan_preview(project_id: str, body: LocationPlanBody, request: Request):
        session(request)
        from .location_plans import LocationPlans
        from ..collection_catalog import CatalogError
        try:
            return LocationPlans(inventory, jobs).prepare(token(request), project_id, body)
        except (CatalogError, ProjectError) as exc:
            raise WebUIError(getattr(exc, "code", "LOCATION_PLAN_INVALID"), str(exc), 422) from exc

    @app.post("/api/v1/projects/{project_id}/location-plan-jobs", status_code=202, response_model=JobReply)
    def location_plan_job(project_id: str, body: CollectionExportJobBody, request: Request):
        session(request)
        from .location_plans import LocationPlans
        return LocationPlans(inventory, jobs).enqueue(token(request), project_id, body)

    @app.get("/api/v1/jobs/{ident}/overlay-operation", response_model=OverlayOperationReply, response_model_exclude_unset=True)
    def overlay_operation_get(ident: str, request: Request, approval_hours: int | None = Query(default=None, ge=1, le=720), approval_expires_at: str | None = Query(default=None, max_length=64)):
        session(request)
        from .overlay_operations import OverlayOperations
        from ..operation import OperationError
        try:
            return OverlayOperations(inventory, jobs).view(token(request), ident, approval_hours, approval_expires_at)
        except OperationError as exc:
            raise WebUIError(getattr(exc, "code", "WEBUI_OVERLAY_OPERATION"), "Operation の保存状態を確認してください。", 409) from exc

    @app.post("/api/v1/jobs/{ident}/managed-preflight-recovery", response_model=ManagementReply)
    def managed_preflight_recovery(ident: str, body: ManagementBody, request: Request):
        session(request)
        from .managed_preflight import recover
        return management_reply(recover(jobs, token(request), ident, body, peer(request)))

    @app.get("/api/v1/jobs/{ident}/after-review")
    def after_review_get(ident: str, request: Request) -> dict:
        session(request)
        from .after_health_review import view
        return view(inventory, jobs, token(request), ident)

    @app.post("/api/v1/jobs/{ident}/after-review-accept", response_model=ManagementReply)
    def after_review_accept(ident: str, body: AfterHealthAcceptBody, request: Request):
        session(request)
        from .after_health_review import accept
        return management_reply(accept(inventory, jobs, token(request), ident, body, peer(request)))

    @app.get("/api/v1/jobs/{ident}/rollback-review")
    def rollback_review_get(ident: str, request: Request) -> dict:
        session(request)
        from .rollback_review import view
        return view(inventory, jobs, token(request), ident)

    @app.get("/api/v1/jobs/{ident}/rollback-log-comparison")
    def rollback_logs_get(ident: str, request: Request, host: str, command: str, offset: int = Query(default=0, ge=0)) -> dict:
        session(request)
        from .rollback_review import logs
        return logs(inventory, jobs, token(request), ident, host, command, offset=offset)

    @app.post("/api/v1/jobs/{ident}/rollback-close", response_model=ManagementReply)
    def rollback_close_post(ident: str, body: AfterHealthAcceptBody, request: Request):
        session(request)
        from .rollback_review import close
        return management_reply(close(inventory, jobs, token(request), ident, body, peer(request)))

    @app.post("/api/v1/jobs/{ident}/rollback-observation-accept", response_model=ManagementReply)
    def rollback_observation_accept(ident: str, body: AfterHealthAcceptBody, request: Request):
        session(request)
        from .rollback_review import accept_observation
        return management_reply(accept_observation(inventory, jobs, token(request), ident, body, peer(request)))


    @app.get("/api/v1/overlay-work-history", response_model=HistoryReply)
    def overlay_history_get(request: Request, project_id: str | None = None, scope_id: str | None = None, before: int | None = Query(None, ge=1, le=2**63-1)):
        session(request)
        from .overlay_history import listing
        return listing(inventory, jobs, token(request), project_id, scope_id, before)

    @app.get("/api/v1/admin/overlay-history-policy", response_model=PolicyReply)
    def overlay_history_policy_get(request: Request):
        session(request)
        from .overlay_history import read_policy
        return read_policy(store, token(request))

    @app.post("/api/v1/admin/overlay-history-policy", response_model=ManagementReply)
    def overlay_history_policy_post(body: HistoryPolicyBody, request: Request):
        session(request)
        from .overlay_history import save_policy
        return management_reply(save_policy(store, token(request), body, peer(request)))

    @app.get("/api/v1/jobs/{ident}/overlay-workspace", response_model=OverlayWorkspaceReply)
    def overlay_workspace(ident: str, request: Request):
        session(request)
        from .overlay_workspace import view
        from ..operation import OperationError
        try:
            return view(inventory, jobs, token(request), ident)
        except OperationError as exc:
            raise WebUIError(getattr(exc, "code", "WEBUI_OVERLAY_OPERATION"), "作業の保存状態を確認してください。", 409) from exc

    @app.post("/api/v1/jobs/{ident}/overlay-start-work", response_model=OverlayWorkReply)
    def overlay_start_work(ident: str, request: Request):
        session(request)
        from .overlay_operations import OverlayOperations
        from .overlay_advance import start_work
        from ..approval import ApprovalError
        from ..operation import OperationError
        from ..resource_allocation import AllocationError
        try:
            return start_work(OverlayOperations(inventory, jobs), token(request), ident)
        except (ApprovalError, OperationError) as exc:
            raise WebUIError("WEBUI_OVERLAY_VERIFICATION", str(exc), 409) from exc
        except AllocationError as exc:
            raise WebUIError(exc.code, str(exc), 409) from exc

    @app.get("/api/v1/jobs/{ident}/overlay-withdrawal", response_model=OverlayWithdrawalReply)
    def overlay_withdrawal_preview(ident: str, request: Request):
        session(request)
        from .overlay_operations import OverlayOperations
        from .overlay_withdrawal import preview
        from ..operation import OperationError
        try:
            return preview(OverlayOperations(inventory, jobs), token(request), ident)
        except OperationError as exc:
            raise WebUIError("WEBUI_OVERLAY_OPERATION", "計画の保存状態または投入状態を確認してください。取り下げを判定できません。 [" + exc.code + "]", 409) from exc

    @app.get("/api/v1/jobs/{ident}/overlay-replan")
    def overlay_replan(ident: str, request: Request):
        session(request)
        from .overlay_operations import OverlayOperations
        from .overlay_withdrawal import replan
        from ..operation import OperationError
        try:
            return replan(OverlayOperations(inventory, jobs), token(request), ident)[0]
        except OperationError as exc:
            raise WebUIError("WEBUI_OVERLAY_OPERATION", "再計画元の保存状態を確認してください。 [" + exc.code + "]", 409) from exc

    @app.post("/api/v1/jobs/{ident}/overlay-withdrawal", response_model=ManagementReply)
    def overlay_withdrawal(ident: str, body: OverlayWithdrawBody, request: Request):
        session(request)
        from .overlay_operations import OverlayOperations
        from .overlay_withdrawal import withdraw
        return management_reply(withdraw(OverlayOperations(inventory, jobs), token(request), ident, body, peer(request)))

    @app.post("/api/v1/jobs/{ident}/overlay-restart-before", response_model=ManagementReply)
    def overlay_restart_before(ident: str, body: OverlayWithdrawBody, request: Request):
        session(request)
        from .overlay_operations import OverlayOperations
        from .overlay_withdrawal import withdraw
        return management_reply(withdraw(OverlayOperations(inventory, jobs), token(request), ident, body, peer(request), restart_before=True))

    @app.get("/api/v1/jobs/{ident}/overlay-restart-before", response_model=OverlayWithdrawalReply)
    def overlay_restart_before_preview(ident: str, request: Request):
        session(request)
        from .overlay_operations import OverlayOperations
        from .overlay_withdrawal import preview
        from ..operation import OperationError
        try:
            return preview(OverlayOperations(inventory, jobs), token(request), ident, restart_before=True)
        except OperationError as exc:
            raise WebUIError("WEBUI_OVERLAY_OPERATION", "再実行できる状態か確認してください。 [" + exc.code + "]", 409) from exc

    @app.post("/api/v1/jobs/{ident}/overlay-resume-after", response_model=ManagementReply)
    @app.post("/api/v1/jobs/{ident}/overlay-resume-restoration", response_model=ManagementReply)
    def overlay_resume_restoration(ident: str, body: ManagementBody, request: Request):
        session(request)
        from .overlay_operations import OverlayOperations
        from .overlay_route_restoration import resume_manual_after, resume_route_restoration
        from ..operation import OperationError, OperationLockedError
        from ..approval import ApprovalError
        from ..desired_state import DesiredError
        from ..resource_allocation import AllocationError
        from ..runtime_locks import LockError
        from ..schema import DocumentValidationError
        try:
            resume = resume_manual_after if request.url.path.endswith("/overlay-resume-after") else resume_route_restoration
            return management_reply(resume(OverlayOperations(inventory, jobs), token(request), ident, body, peer(request)))
        except OperationLockedError as exc:
            raise WebUIError("WEBUI_OVERLAY_OPERATION",
                "この作業の原本を別の処理が使用中です。処理完了後に作業状態を更新し、復元確認を再開してください。 [OPERATION_LOCKED]", 409) from exc
        except (OperationError, LockError, ApprovalError, DesiredError, AllocationError, DocumentValidationError) as exc:
            raise WebUIError("WEBUI_OVERLAY_OPERATION", "作業原本と保持中の変更予約を照合できません。", 409) from exc

    @app.post("/api/v1/jobs/{ident}/overlay-release-work", response_model=ManagementReply)
    def overlay_release_work(ident: str, body: ManagementBody, request: Request):
        session(request)
        from .overlay_operations import OverlayOperations
        from .overlay_work_release import release
        from ..operation import OperationError
        try:
            return management_reply(release(OverlayOperations(inventory, jobs), token(request), ident, body, peer(request)))
        except OperationError as exc:
            raise WebUIError("WEBUI_OVERLAY_OPERATION", "作業の保存状態を検証できないため排他を返却できません。Operation とロック管理を確認してください。", 409) from exc

    @app.post("/api/v1/jobs/{ident}/overlay-warning-accept", response_model=ManagementReply)
    def overlay_warning_accept(ident: str, request: Request, body: OverlayWarningBody):
        session(request)
        from .overlay_operations import OverlayOperations
        from .overlay_advance import accept_capability
        from ..approval import ApprovalError
        from ..operation import OperationError
        try:
            return management_reply(accept_capability(OverlayOperations(inventory, jobs), token(request), ident, body, peer(request)))
        except (ApprovalError, OperationError) as exc:
            raise WebUIError("WEBUI_OVERLAY_VERIFICATION", str(exc), 409) from exc

    @app.post("/api/v1/jobs/{ident}/overlay-preparation-verify", response_model=OverlayVerificationReply)
    def overlay_preparation_verify(ident: str, request: Request, body: OverlayVerificationBody):
        session(request)
        from .overlay_operations import OverlayOperations
        from .overlay_advance import verify
        from ..approval import ApprovalError
        from ..operation import OperationError
        try:
            return verify(OverlayOperations(inventory, jobs), token(request), ident, body.confirmation)
        except (ApprovalError, OperationError) as exc:
            raise WebUIError("WEBUI_OVERLAY_VERIFICATION", str(exc), 409) from exc

    @app.post("/api/v1/jobs/{ident}/overlay-approve", response_model=ManagementReply)
    def overlay_operation_approve(ident: str, body: OverlayApprovalBody, request: Request):
        session(request)
        from .overlay_operations import OverlayOperations
        from ..operation import OperationError
        try:
            return management_reply(OverlayOperations(inventory, jobs).approve(token(request), ident, body, peer(request), request.state.request_id))
        except OperationError as exc:
            raise WebUIError(getattr(exc, "code", "WEBUI_OVERLAY_OPERATION"), "Operation の保存状態を確認してください。", 409) from exc

    @app.post("/api/v1/jobs/{ident}/overlay-approval-reconcile", response_model=ManagementReply)
    def overlay_approval_reconcile(ident: str, body: OverlayApprovalBody, request: Request):
        session(request)
        from .overlay_operations import OverlayOperations
        from ..operation import OperationError
        from ..approval import ApprovalError
        try:
            return management_reply(OverlayOperations(inventory, jobs).reconcile(token(request), ident, body, peer(request)))
        except (OperationError, ApprovalError) as exc:
            raise WebUIError("WEBUI_OVERLAY_OPERATION", "承認の期限・成果物・Operation の状態を確認してください。照合できません。", 409) from exc

    @app.get("/api/v1/projects/{project_id}/overlay-reference-candidates", response_model=OverlayReferenceCandidatesReply, response_model_exclude_unset=True)
    def overlay_reference_candidates(project_id: str, request: Request, scope_id: str):
        from .overlay_reference import candidates
        from .overlay_plans import OverlayPlans
        return candidates(OverlayPlans(inventory, jobs), token(request), project_id, scope_id)

    from .change_preview_models import PreparationHandoffReply, PreparationCandidatesReply

    @app.get("/api/v1/projects/{project_id}/overlay-preparation-candidates", response_model=PreparationCandidatesReply)
    def overlay_preparation_candidates(project_id: str, request: Request, scope_id: str):
        session(request)
        from .overlay_plans import OverlayPlans
        from .overlay_replan import candidates
        return candidates(OverlayPlans(inventory, jobs), token(request), project_id, scope_id)

    @app.get("/api/v1/projects/{project_id}/overlay-preparations/{ident}", response_model=PreparationHandoffReply)
    def overlay_preparation_handoff(project_id: str, ident: str, request: Request, scope_id: str):
        session(request)
        from .overlay_plans import OverlayPlans
        from .overlay_replan import reply
        return reply(OverlayPlans(inventory, jobs), token(request), project_id, scope_id, ident)

    @app.post("/api/v1/projects/{project_id}/overlay-plan-preview", response_model=OverlayPlanPreviewReply | OverlayPreparationPreviewReply, response_model_exclude_unset=True)
    def overlay_plan_preview(project_id: str, body: OverlayPlanBody, request: Request):
        session(request)
        from .overlay_plans import OverlayPlans
        from ..schema import DocumentValidationError
        from ..overlay_render import OverlayRenderError
        from ..desired_state import DesiredError
        try:
            if body.prohibit_save and not body.desired_candidate_id:
                raise WebUIError("WEBUI_OVERLAY_PLAN_INPUT", "保存禁止を指定する場合は希望状態の候補を選択してください。", 422)
            if body.desired_candidate_id and body.reference_mode != "before":
                raise WebUIError("DESIRED_INCOMPLETE", "希望状態の実行計画には新規収集した Before を指定してください。", 409)
            if body.reference_mode != "before":
                from .overlay_reference import ReferencePlans
                return ReferencePlans(inventory, jobs).prepare(token(request), project_id, body)
            return OverlayPlans(inventory, jobs).prepare(token(request), project_id, body)
        except DesiredError as exc:
            raise WebUIError(exc.code, str(exc), 409) from exc
        except (ProjectError, DocumentValidationError, OverlayRenderError) as exc:
            raise WebUIError("WEBUI_OVERLAY_PLAN_INPUT", "ChangeSet の型・対象・before を確認してください。", 422) from exc

    @app.post("/api/v1/projects/{project_id}/overlay-plan-jobs", status_code=202, response_model=JobReply)
    def overlay_plan_job(project_id: str, body: CollectionExportJobBody, request: Request):
        session(request)
        from .overlay_plans import OverlayPlans
        return OverlayPlans(inventory, jobs).enqueue(token(request), project_id, body)

    @app.get("/api/v1/projects/{project_id}/overlay-convergence-candidates", response_model=ConvergenceCandidatesReply, response_model_exclude_unset=True)
    def overlay_convergence_candidates(project_id: str, request: Request, scope_id: str | None = None):
        from .overlay_convergence import OverlayConvergence
        return OverlayConvergence(inventory, jobs).candidates(token(request), project_id, scope_id)

    @app.post("/api/v1/projects/{project_id}/overlay-convergence-preview", response_model=ConvergencePreviewReply, response_model_exclude_unset=True)
    def overlay_convergence_preview(project_id: str, body: OverlayConvergenceBody, request: Request):
        session(request)
        from .overlay_convergence import OverlayConvergence
        from ..schema import DocumentValidationError, UnsupportedSchemaError
        from ..collection_catalog import CatalogError
        try:
            return OverlayConvergence(inventory, jobs).prepare(token(request), project_id, body)
        except (CatalogError, ProjectError, DocumentValidationError, UnsupportedSchemaError, ValueError) as exc:
            raise WebUIError("WEBUI_OVERLAY_INPUT", "収束系列の保存結果・Snapshot・期待値の形式を確認してください。", 409) from exc

    @app.post("/api/v1/projects/{project_id}/overlay-convergence-jobs", status_code=202, response_model=JobReply)
    def overlay_convergence_job(project_id: str, body: CollectionExportJobBody, request: Request):
        session(request)
        from .overlay_convergence import OverlayConvergence
        return OverlayConvergence(inventory, jobs).enqueue(token(request), project_id, body)

    @app.post("/api/v1/projects/{project_id}/overlay-diagnostics-preview", response_model=OverlayDiagnosticPreviewReply, response_model_exclude_unset=True)
    def overlay_diagnostics_preview(project_id: str, body: OverlayDiagnosticBody, request: Request):
        session(request)
        from .overlay_diagnostics import OverlayDiagnostics
        from ..schema import DocumentValidationError, UnsupportedSchemaError
        from ..collection_catalog import CatalogError
        try:
            return OverlayDiagnostics(inventory, jobs).prepare(token(request), project_id, body)
        except (CatalogError, ProjectError, DocumentValidationError, UnsupportedSchemaError, ValueError) as exc:
            raise WebUIError("WEBUI_OVERLAY_INPUT", "Snapshot の形式・公開台帳との対応を確認してください。", 409) from exc

    @app.post("/api/v1/projects/{project_id}/overlay-diagnostics-jobs", status_code=202, response_model=JobReply)
    def overlay_diagnostics_job(project_id: str, body: CollectionExportJobBody, request: Request):
        session(request)
        from .overlay_diagnostics import OverlayDiagnostics
        return OverlayDiagnostics(inventory, jobs).enqueue(token(request), project_id, body)

    @app.post("/api/v1/projects/{project_id}/log-diagnostics-preview", response_model=LogDiagnosticPreviewReply, response_model_exclude_unset=True)
    def log_diagnostics_preview(project_id: str, body: LogDiagnosticBody, request: Request):
        session(request)
        from .log_diagnostics import LogDiagnostics
        from ..collection_catalog import CatalogError
        from ..project import ProjectError
        try:
            return LogDiagnostics(inventory, jobs).prepare(token(request), project_id, body)
        except (CatalogError, ProjectError) as exc:
            raise WebUIError(exc.code, str(exc), 409) from exc

    @app.post("/api/v1/projects/{project_id}/log-diagnostics-jobs", status_code=202, response_model=JobReply)
    def log_diagnostics_job(project_id: str, body: CollectionExportJobBody, request: Request):
        session(request)
        from .log_diagnostics import LogDiagnostics
        return LogDiagnostics(inventory, jobs).enqueue(token(request), project_id, body)

    @app.post("/api/v1/projects/{project_id}/collection-export-preview", response_model=CollectionExportPreviewReply, response_model_exclude_unset=True)
    def collection_export_preview(project_id: str, body: CollectionExportPreviewBody, request: Request):
        session(request)
        from .collection_exports import CollectionExports
        from ..collection_catalog import CatalogError
        from ..project import ProjectError
        try:
            return CollectionExports(inventory, jobs).prepare(token(request), project_id, body)
        except (CatalogError, ProjectError) as exc:
            raise WebUIError(exc.code, str(exc), 409) from exc
        except OSError as exc:
            raise WebUIError("WEBUI_COLLECTION_EXPORT", "確認データの保存先・容量を確認してください。", 409) from exc

    @app.post("/api/v1/projects/{project_id}/collection-export-jobs", status_code=202, response_model=JobReply)
    def collection_export_job(project_id: str, body: CollectionExportJobBody, request: Request):
        session(request)
        from .collection_exports import CollectionExports
        return CollectionExports(inventory, jobs).enqueue(token(request), project_id, body)

    @app.post(
        "/api/v1/projects/{project_id}/inventory-export-jobs",
        status_code=202,
        response_model=JobReply,
    )
    def create_export_job(project_id: str, body: JobExportBody, request: Request):
        session(request)
        if request.headers.get("Idempotency-Key") != body.request_key:
            raise WebUIError(
                "WEBUI_JOB_INPUT",
                "Idempotency-Key と受付キーを一致させてください。",
                422,
            )
        result = jobs.existing(
            token(request),
            project_id,
            body.request_key,
            body.confirmation,
            body.scope_id,
        ) or inventory.read(
            token(request),
            project_id,
            body.scope_id,
            export_format="zip",
            confirmation=body.confirmation,
            job_request=body.request_key,
        )
        return JSONResponse(
            JobReply(**result).model_dump(),
            status_code=202,
            headers={"Location": "/api/v1/jobs/" + result["id"]},
        )

    @app.get("/api/v1/projects/{project_id}/health-before-candidates", response_model=HealthBeforeCandidatesReply, response_model_exclude_unset=True)
    def health_before_candidates(project_id: str, request: Request, scope_id: str | None = None):
        session(request)
        from .offline_analysis import OfflineAnalysis
        from .health_followup import candidates
        return candidates(OfflineAnalysis(inventory, jobs), token(request), project_id, scope_id)

    @app.get("/api/v1/temporary-analysis/health-before-candidates", response_model=HealthBeforeCandidatesReply, response_model_exclude_unset=True)
    def temporary_health_before_candidates(request: Request):
        session(request)
        from .offline_analysis import OfflineAnalysis
        from .health_followup import candidates
        return candidates(OfflineAnalysis(inventory, jobs), token(request), None, None)

    @app.post("/api/v1/projects/{project_id}/evidence-uploads", response_model=EvidenceUploadReply)
    def evidence_upload_begin(project_id: str, body: EvidenceUploadBody, request: Request):
        session(request)
        from .evidence_imports import EvidenceImports
        return EvidenceImports(inventory,jobs).begin(token(request),project_id,body)

    @app.post("/api/v1/projects/{project_id}/evidence-uploads/{upload_id}/chunk", response_model=EvidenceChunkReply)
    def evidence_upload_chunk(project_id: str, upload_id: str, body: EvidenceChunkBody, request: Request):
        session(request)
        from .evidence_imports import EvidenceImports, valid_id
        valid_id(upload_id)
        return EvidenceImports(inventory,jobs).chunk(token(request),project_id,upload_id,body)

    @app.post("/api/v1/projects/{project_id}/evidence-uploads/{upload_id}/seal", response_model=EvidenceReceivedReply)
    def evidence_upload_seal(project_id: str, upload_id: str, request: Request):
        session(request)
        from .evidence_imports import EvidenceImports, valid_id
        valid_id(upload_id)
        return EvidenceImports(inventory,jobs).seal(token(request),project_id,upload_id)

    @app.post("/api/v1/projects/{project_id}/evidence-uploads/{upload_id}/jobs", response_model=EvidenceImportManagementReply)
    def evidence_upload_submit(project_id: str, upload_id: str, body: EvidenceImportBody, request: Request):
        session(request)
        if request.headers.get("Idempotency-Key") != body.request_key:
            raise WebUIError("WEBUI_JOB_INPUT", "受付キーを確認してください。", 422)
        from .evidence_imports import EvidenceImports, valid_id
        valid_id(upload_id)
        return management_reply(EvidenceImports(inventory,jobs).submit(token(request),project_id,upload_id,body,peer(request)), model=EvidenceImportManagementReply)

    @app.post("/api/v1/projects/{project_id}/direct-preview", response_model=ChangePreviewReply, response_model_exclude_unset=True)
    def direct_preview(project_id: str, body: DirectChangeBody, request: Request):
        session(request)
        from .direct_changes import DirectChanges
        return DirectChanges(inventory, jobs).prepare(token(request), project_id, body)

    @app.post("/api/v1/projects/{project_id}/managed-preview", response_model=ChangePreviewReply, response_model_exclude_unset=True)
    def managed_preview(project_id: str, body: ManagedChangeBody, request: Request):
        session(request)
        from .managed_changes import ManagedChanges
        return ManagedChanges(inventory, jobs).prepare(token(request), project_id, body)

    @app.post("/api/v1/projects/{project_id}/managed-health-preview", response_model=ChangePreviewReply, response_model_exclude_unset=True)
    def managed_health_preview(project_id: str, body: ManagedHealthBody, request: Request):
        session(request)
        from .managed_health import ManagedHealthChanges
        return ManagedHealthChanges(inventory, jobs).prepare(token(request), project_id, body)

    @app.post("/api/v1/projects/{project_id}/managed-health-jobs", status_code=202, response_model=JobReply)
    def managed_health_submit(project_id: str, body: ManagedHealthSubmit, request: Request):
        session(request)
        if request.headers.get("Idempotency-Key") != body.request_key:
            raise WebUIError("WEBUI_JOB_INPUT", "受付キーを確認してください。", 422)
        from .managed_health import ManagedHealthChanges
        return ManagedHealthChanges(inventory, jobs).submit(token(request), project_id, body)

    @app.post("/api/v1/projects/{project_id}/managed-jobs", status_code=202, response_model=JobReply)
    def managed_submit(project_id: str, body: ManagedChangeSubmit, request: Request):
        session(request)
        if request.headers.get("Idempotency-Key") != body.request_key:
            raise WebUIError("WEBUI_JOB_INPUT", "受付キーを確認してください。", 422)
        from .managed_changes import ManagedChanges
        return ManagedChanges(inventory, jobs).submit(token(request), project_id, body)

    @app.post("/api/v1/projects/{project_id}/direct-jobs", status_code=202, response_model=JobReply)
    def direct_submit(project_id: str, body: DirectChangeSubmit, request: Request):
        session(request)
        if request.headers.get("Idempotency-Key") != body.request_key:
            raise WebUIError("WEBUI_JOB_INPUT", "受付キーを確認してください。", 422)
        from .direct_changes import DirectChanges
        return DirectChanges(inventory, jobs).submit(token(request), project_id, body)

    @app.get("/api/v1/projects/{project_id}/change-reservation-preview", response_model=ChangeReservationPreviewReply)
    def change_reservation_preview(project_id: str, request: Request, scope_id: str = Query(min_length=1, max_length=128)):
        session(request)
        from .change_reservations import ChangeReservations
        return ChangeReservations(inventory,jobs).preview(token(request),project_id,scope_id)

    @app.post("/api/v1/projects/{project_id}/change-reservations", response_model=ChangeReservationManagementReply)
    def change_reservation_update(project_id: str, body: ChangeReservationBody, request: Request):
        session(request)
        from .change_reservations import ChangeReservations
        return management_reply(ChangeReservations(inventory,jobs).mutate(token(request),project_id,body,peer(request)), model=ChangeReservationManagementReply)

    @app.get("/api/v1/projects/{project_id}/device-access", response_model=DeviceAccessReply)
    def device_access_get(project_id: str, request: Request, scope_id: str | None = None):
        session(request)
        from .device_access import get
        return get(jobs, token(request), project_id, scope_id)

    @app.post("/api/v1/projects/{project_id}/device-access", response_model=DeviceAccessReply)
    def device_access_set(project_id: str, body: DeviceAccessBody, request: Request):
        session(request)
        from .device_access import get
        return get(jobs, token(request), project_id, body.scope_id, body.mode)

    @app.get("/api/v1/projects/{project_id}/ssh-bastion-routes", response_model=BastionRoutesReply)
    def collection_bastion_routes(project_id: str, request: Request, scope_id: str | None = None):
        session(request)
        from .bastion_execution import listing
        return listing(inventory, jobs, token(request), project_id, scope_id)

    @app.post("/api/v1/projects/{project_id}/ssh-keys/scan", response_model=DeviceKeyScanReply, response_model_exclude_unset=True)
    def ssh_keys_scan(project_id: str, body: SSHKeyScanBody, request: Request):
        session(request)
        from .ssh_keys import scan
        return scan(inventory, jobs, token(request), project_id, body)

    @app.post("/api/v1/projects/{project_id}/ssh-keys/enroll", response_model=ManagementReply)
    def ssh_keys_enroll(project_id: str, body: SSHKeyEnrollBody, request: Request):
        session(request)
        from .ssh_keys import approve
        return management_reply(approve(inventory, jobs, token(request), project_id, body, peer(request)))

    @app.post("/api/v1/projects/{project_id}/ssh-keys/replace", response_model=ManagementReply)
    def ssh_keys_replace(project_id: str, body: SSHKeyReplaceBody, request: Request):
        session(request)
        from .ssh_keys import approve
        return management_reply(approve(inventory, jobs, token(request), project_id, body, peer(request), replace=True))

    @app.post("/api/v1/projects/{project_id}/collection-commands", response_model=CollectionCommandsReply)
    def collection_commands(project_id: str, body: CollectionCommandsBody, request: Request):
        session(request)
        from .collection_commands import preview
        return preview(inventory, jobs, token(request), project_id, body)

    @app.post("/api/v1/projects/{project_id}/collection-cli", response_model=CollectionCLIReply)
    def collection_cli(project_id: str, body: CollectionCLIRequest, request: Request):
        session(request)
        from .device_collection import cli_draft
        return cli_draft(inventory, jobs, token(request), project_id, body)

    @app.post("/api/v1/projects/{project_id}/collection-preview", response_model=CollectionPreviewReply, response_model_exclude_unset=True)
    def collection_preview(project_id: str, body: DeviceCollectionBody, request: Request):
        session(request)
        from .device_collection import DeviceCollection
        return DeviceCollection(inventory, jobs).preview(token(request), project_id, body)

    @app.post("/api/v1/projects/{project_id}/collection-jobs", status_code=202, response_model=JobReply)
    def collection_submit(project_id: str, body: DeviceCollectionSubmit, request: Request):
        session(request)
        if request.headers.get("Idempotency-Key") != body.request_key:
            raise WebUIError("WEBUI_JOB_INPUT", "受付キーを確認してください。", 422)
        from .device_collection import DeviceCollection
        result = DeviceCollection(inventory, jobs).submit(token(request), project_id, body)
        return JSONResponse(JobReply(**result).model_dump(), status_code=202, headers={"Location": f"/api/v1/jobs/{result['id']}"})

    @app.post("/api/v1/projects/{project_id}/offline-preview", response_model=OfflinePreviewReply, response_model_exclude_unset=True)
    def offline_preview(project_id: str, body: OfflineBody, request: Request):
        session(request)
        from .offline_analysis import OfflineAnalysis
        return OfflineAnalysis(inventory, jobs).preview(token(request), project_id, body)

    @app.post("/api/v1/projects/{project_id}/offline-jobs", status_code=202, response_model=JobReply)
    def offline_submit(project_id: str, body: OfflineSubmit, request: Request):
        session(request)
        if request.headers.get("Idempotency-Key") != body.request_key:
            raise WebUIError("WEBUI_JOB_INPUT", "Idempotency-Key と受付キーを一致させてください。", 422)
        from .offline_analysis import OfflineAnalysis
        result = OfflineAnalysis(inventory, jobs).submit(token(request), project_id, body)
        return JSONResponse(JobReply(**result).model_dump(), status_code=202,
                            headers={"Location": "/api/v1/jobs/" + result["id"]})

    @app.post("/api/v1/temporary-analysis/offline-preview", response_model=OfflinePreviewReply, response_model_exclude_unset=True)
    def temporary_preview(body: OfflineBody, request: Request):
        session(request)
        from .offline_analysis import OfflineAnalysis
        return OfflineAnalysis(inventory, jobs).preview(token(request), None, body)

    @app.post("/api/v1/temporary-analysis/offline-jobs", status_code=202, response_model=JobReply)
    def temporary_submit(body: OfflineSubmit, request: Request):
        session(request)
        if request.headers.get("Idempotency-Key") != body.request_key:
            raise WebUIError("WEBUI_JOB_INPUT", "Idempotency-Key と受付キーを一致させてください。", 422)
        from .offline_analysis import OfflineAnalysis
        result = OfflineAnalysis(inventory, jobs).submit(token(request), None, body)
        return JSONResponse(JobReply(**result).model_dump(), status_code=202,
                            headers={"Location": "/api/v1/jobs/" + result["id"]})

    @app.post("/api/v1/temporary-analysis/jobs/{ident}/purge", response_model=TemporaryPurgeReply, response_model_exclude_unset=True)
    def temporary_purge(ident: str, body: TemporaryPurgeBody, request: Request):
        session(request)
        from .temporary_analysis import purge
        from ..runtime_locks import LockError
        try:
            return purge(jobs, ident, token(request), body.confirm_job)
        except LockError as exc:
            raise WebUIError("WEBUI_TEMPORARY_BUSY", "実行 lock があるため削除を保留します。", 409) from exc

    from .console_stream import StreamLimits
    console_stream_limits = StreamLimits()

    @app.get(
        "/api/v1/jobs/{ident}/events", response_class=StreamingResponse,
        responses=SSE_RESPONSES, openapi_extra=JOB_EVENT_OPENAPI,
    )
    def job_events(ident: str, request: Request):
        from .job_stream import stream
        import re
        session(request)
        cursor = request.headers.get("last-event-id", "")
        if cursor and not re.fullmatch(r"[0-9a-f]{64}", cursor):
            raise WebUIError("WEBUI_JOB_CURSOR", "状態配信の再開位置が不正です。", 422)
        with store.transaction() as db:
            actor, _ = jobs.access(db, token(request), ident)
            user_id = actor["user_id"]
            store.audit(db, user_id, "job.stream.open", "success", ident)
        return StreamingResponse(
            stream(jobs, token(request), ident, cursor, user_id, console_stream_limits, request.is_disconnected),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.get(
        "/api/v1/jobs/{ident}/console-stream", response_class=StreamingResponse,
        responses=SSE_RESPONSES, openapi_extra=CONSOLE_EVENT_OPENAPI,
    )
    def job_console_stream(ident: str, request: Request, offset: int = Query(default=0, ge=0)):
        from .console_stream import stream, read
        from .console_journal import MAX_JOURNAL
        session(request)
        last = request.headers.get("last-event-id")
        if last is not None:
            if not last.isascii() or not last.isdigit() or len(last) > 12:
                raise WebUIError("WEBUI_CONSOLE_CURSOR", "コンソールの再開位置が不正です。", 422)
            offset = int(last)
        if offset > MAX_JOURNAL:
            raise WebUIError("WEBUI_CONSOLE_CURSOR", "コンソールの再開位置が不正です。", 422)
        with store.transaction() as db:
            actor, _ = jobs.access(db, token(request), ident)
            user_id = actor["user_id"]
        read(jobs, token(request), ident, offset)  # Return an HTTP error before streaming.
        return StreamingResponse(
            stream(jobs, token(request), ident, offset, user_id, console_stream_limits, request.is_disconnected),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/v1/jobs/{ident}/console", response_model=ConsolePageReply, response_model_exclude_unset=True)
    def job_console(ident: str, request: Request, offset: int = Query(default=0,ge=0)):
        session(request)
        from .console_journal import page
        return page(jobs,token(request),ident,offset)

    @app.get("/api/v1/jobs/{ident}/route-viewer-access", response_model=ViewerAccessReply, response_model_exclude_unset=True)
    def offline_route_viewer_access(ident: str, request: Request):
        session(request)
        from .offline_analysis import viewer_permission
        return viewer_permission(jobs, token(request), ident)

    @app.get("/api/v1/jobs/{ident}/route-viewer", response_class=HTMLResponse)
    def offline_route_viewer(ident: str, request: Request):
        session(request)
        from .offline_analysis import artifacts
        html, allowed = artifacts(jobs, token(request), ident, viewer=True)
        # Only the trusted, hash-checked renderer output is wrapped, never uploaded HTML.
        style = "<style>body>header{display:none}:root{background:transparent}main{max-width:none;padding:0}.panel{box-shadow:none}body{overflow:hidden}</style>"
        script = "<script>new ResizeObserver(()=>parent.postMessage({type:'alred-route-height',height:document.documentElement.scrollHeight},'*')).observe(document.body);</script>"
        html = html.replace("</head>", style + "</head>").replace("</body>", script + "</body>")
        return HTMLResponse(html, headers={"X-Alred-Viewer-Downloads": str(allowed).lower()})

    @app.get("/api/v1/projects/{project_id}/saved-results", response_model=SavedResultsReply, response_model_exclude_unset=True)
    def saved_result_list(project_id: str, request: Request, scope_id: str | None = None, before: int | None = Query(default=None, ge=1), query: str = Query(default="", max_length=256), profile: str = Query(default="", max_length=256), state: Literal["", "queued", "running", "cancel_requested", "cancelled", "failed", "succeeded", "unknown"] = "", input_source: Literal["", "device", "upload", "cli"] = "", since: str = Query(default="", max_length=64), until: str = Query(default="", max_length=64), exception_targets: bool = False):
        session(request)
        from .saved_results import ScopedResults
        reader = (check_exceptions.InspectionResults(jobs, project_id, scope_id, sensitive=True)
                  if exception_targets else ScopedResults(jobs, project_id, scope_id))
        return reader.listing(token(request), before, query=query, profile=profile, state=state, input_source=input_source, since=since, until=until)

    @app.post("/api/v1/projects/{project_id}/cli-result-preview", response_model=CLIHealthPreviewReply, response_model_exclude_unset=True)
    @app.post("/api/v1/projects/{project_id}/cli-result-jobs", status_code=202, response_model=JobReply)
    def cli_result_import(project_id: str, body: CLIResultBody, request: Request):
        session(request)
        from .cli_health_results import CLIResults
        from ..collection_catalog import CatalogError
        from ..operation import OperationError
        from ..schema import DocumentValidationError, UnsupportedSchemaError
        import yaml
        try:
            service = CLIResults(inventory, jobs)
            if request.url.path.endswith("-preview"):
                return service.preview(token(request), project_id, body)
            if not body.request_key or not body.confirmation:
                raise WebUIError("WEBUI_CLI_RESULT", "取込内容を確認してください。", 422)
            return service.submit(token(request), project_id, body)
        except (CatalogError, OperationError, DocumentValidationError, UnsupportedSchemaError) as exc:
            raise WebUIError("WEBUI_CLI_RESULT", str(exc), 409) from exc
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            raise WebUIError("WEBUI_CLI_RESULT", "CLI 結果のファイル・権限・形式を確認してください。", 409) from exc

    @app.get('/api/v1/projects/{project_id}/lab-templates', response_model=LabTemplatesReply, response_model_exclude_unset=True)
    def project_lab_templates(project_id: str, request: Request):
        session(request)
        from .lab_projects import LabProjects
        from .lab_templates import available
        with store.transaction() as db:
            LabProjects(inventory, jobs).authorize(db, token(request), project_id)
            return available(db, project_id)

    @app.get('/api/v1/projects/{project_id}/lab-transfer-servers', response_model=LabTransferServersReply)
    def lab_transfer_servers(project_id: str, request: Request, progress: bool = False):
        session(request)
        from .lab_projects import LabProjects
        from .lab_transfers import servers
        return servers(LabProjects(inventory, jobs), token(request), project_id, include_progress=progress)

    @app.get('/api/v1/projects/{project_id}/lab-transfer-routes', response_model=ServerRoutesReply)
    def lab_transfer_routes(project_id: str, server_id: str, request: Request):
        session(request)
        from .lab_projects import LabProjects
        from .clab_connection import choices
        from ..clab_servers import ServerError
        from .clab_servers import translated
        try:
            return choices(jobs, token(request), server_id, project_id,
                           project_authorizer=LabProjects(inventory, jobs).authorize)
        except ServerError as exc:
            raise translated(exc) from exc

    @app.post('/api/v1/projects/{project_id}/lab-transfers', response_model=JobReply, status_code=202)
    def lab_transfer(project_id: str, body: LabTransferBody, request: Request):
        session(request)
        if request.headers.get('idempotency-key') != body.request_key:
            raise WebUIError('WEBUI_JOB_INPUT', '受付キーを確認してください。', 422)
        from .lab_projects import LabProjects
        from .lab_transfers import submit
        from ..clab_servers import ServerError
        from .clab_servers import translated
        try:
            return submit(LabProjects(inventory, jobs), token(request), project_id, body)
        except ServerError as exc:
            raise translated(exc) from exc

    @app.post('/api/v1/projects/{project_id}/lab-runtime-actions', response_model=LabTransferRecoveryReply, status_code=202)
    def lab_runtime_action(project_id: str, body: LabRuntimeActionBody, request: Request):
        session(request)
        if request.headers.get('idempotency-key') != body.request_key:
            raise WebUIError('WEBUI_JOB_INPUT', '受付キーを確認してください。', 422)
        from .lab_projects import LabProjects
        from .lab_transfers import submit_action
        value, reply=submit_action(LabProjects(inventory,jobs),token(request),project_id,body,peer(request))
        if value:
            response=JSONResponse(dict(reply,user=store.user_info(store.session(value)),csrf_token=store.csrf(value)),status_code=202)
            set_session(response,value)
            return response
        return reply

    @app.post('/api/v1/projects/{project_id}/lab-transfer-recoveries', response_model=LabTransferRecoveryReply, status_code=202)
    def lab_transfer_recovery(project_id: str, body: LabTransferRecoveryBody, request: Request):
        session(request)
        if request.headers.get('idempotency-key') != body.request_key:
            raise WebUIError('WEBUI_JOB_INPUT', '受付キーを確認してください。', 422)
        from .lab_projects import LabProjects
        from .lab_transfers import submit_recovery
        value, reply=submit_recovery(LabProjects(inventory,jobs),token(request),project_id,body,peer(request))
        if value:
            response=JSONResponse(dict(reply,user=store.user_info(store.session(value)),csrf_token=store.csrf(value)),status_code=202)
            set_session(response,value)
            return response
        return reply

    def lab_service(request, body=None):
        session(request)
        if body and request.headers.get('idempotency-key') != body.request_key:
            raise WebUIError('WEBUI_JOB_INPUT', 'Idempotency-Key と受付キーを一致させてください。', 422)
        from .lab_projects import LabProjects
        return LabProjects(inventory, jobs)

    @app.get("/api/v1/projects/{project_id}/lab-networks")
    def project_networks(project_id: str, request: Request, lab: str = Query(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")):
        return lab_service(request).network_options(token(request), project_id, lab)

    @app.post("/api/v1/projects/{project_id}/lab-subnet-preview")
    def isolated_subnet(project_id: str, body: LabSubnetBody, request: Request) -> dict[str, str]:
        return lab_service(request).isolated_subnet(token(request), project_id, body.lab_parameters)

    @app.post('/api/v1/jobs/{ident}/lab-start-guidance',response_model=virtual_lab.StartGuide)
    def start_guidance(ident: str, request: Request, body: virtual_lab.GuideRequest | None = None):
        return virtual_lab.start_guide(lab_service(request), token(request), ident,
                                       confirm_manual_kind=bool(body and body.confirm_manual_kind))

    @app.post('/api/v1/projects/{project_id}/lab-compare',response_model=virtual_lab.Comparison)
    def lab_compare(project_id: str, body: virtual_lab.CompareBody, request: Request):
        from ..collection_catalog import CatalogError
        try:
            return virtual_lab.comparison(lab_service(request),token(request),project_id,body)
        except (CatalogError,OSError,UnicodeError) as exc:
            raise WebUIError("PROJECT_LAB_INSPECTION","固定した点検結果と共通保存の整合を確認してください。",422) from exc

    @app.get('/api/v1/virtual-labs', response_model=virtual_lab.LabList)
    def virtual_labs(request: Request):
        return virtual_lab.catalog(lab_service(request), token(request))

    @app.get('/api/v1/lab-sources', response_model=dict[str,list[virtual_lab.ReferenceProject]])
    def lab_sources(request: Request):
        return dict(items=virtual_lab.reference_projects(lab_service(request), token(request)))

    @app.get('/api/v1/projects/{project_id}/source-material', response_model=virtual_lab.ReferenceList)
    def lab_material(project_id: str, request: Request):
        return virtual_lab.materials(lab_service(request), token(request), project_id)

    @app.post('/api/v1/projects/{project_id}/lab-source-status')
    def lab_source_status(project_id: str, body: virtual_lab.SourceStatusBody, request: Request):
        return virtual_lab.source_status(lab_service(request, body), token(request), project_id, body, EvidenceCreateBody)

    @app.post('/api/v1/projects/{project_id}/lab-material-diff', response_model=virtual_lab.FilesResult)
    def material_diff(project_id: str, body: virtual_lab.MaterialDiffBody, request: Request):
        return virtual_lab.material_difference(lab_service(request, body), token(request), project_id, body)

    @app.post('/api/v1/projects/{project_id}/lab-policy', response_model=virtual_lab.FilesResult)
    def lab_policy(project_id: str, body: virtual_lab.PolicyBody, request: Request):
        return virtual_lab.update_policy(lab_service(request, body), token(request), project_id, body)

    @app.post('/api/v1/projects/{project_id}/source-files', response_model=virtual_lab.FilesResult)
    def external_files(project_id: str, body: virtual_lab.SourceFiles, request: Request):
        return virtual_lab.external_files(lab_service(request, body), token(request), project_id, body)

    @app.post('/api/v1/projects/{project_id}/source-use-jobs', response_model=JobReply, status_code=202)
    def use_material(project_id: str, body: virtual_lab.SourceUse, request: Request):
        return virtual_lab.use_material(lab_service(request, body), token(request), project_id, body)

    @app.get('/api/v1/projects/{project_id}/lab-update', response_model=virtual_lab.UpdateInputs)
    def lab_update(project_id: str, request: Request, restore: bool = False, plan_id: str | None = Query(None, pattern=r'^[a-f0-9]{32}$')):
        return virtual_lab.update_options(lab_service(request), token(request), project_id, plan_id, restore)

    @app.get('/api/v1/projects/{project_id}/lab-generation-comparison')
    def lab_generation_comparison(project_id: str, request: Request,
                                  before: str = Query(pattern=r'^[a-f0-9]{32}$'),
                                  after: str = Query(pattern=r'^[a-f0-9]{32}$')):
        return virtual_lab.compare_plans(lab_service(request), token(request), project_id, before, after)

    @app.get('/api/v1/projects/{project_id}/lab-activity', response_model=virtual_lab.Activities)
    def lab_activity(project_id: str, request: Request, kind: Literal["evidence-create", "evidence-import"] | None = None,
                     q: str = Query("", max_length=253), before: str | None = Query(None, pattern=r"^[a-f0-9]{32}$")):
        return virtual_lab.activities(lab_service(request), token(request), project_id, kind, q.strip(), before)

    @app.post('/api/v1/projects/{project_id}/lab-receipt', response_model=JobReply)
    def lab_receipt(project_id: str, request: Request, body: virtual_lab.ReceiptRequest):
        return virtual_lab.receipt_job(lab_service(request), token(request), project_id, body)

    @app.post("/api/v1/projects/{project_id}/lab-reset-resume",response_model=ManagementReply)
    def lab_reset_resume(project_id: str, request: Request, body: lab_reset.Resume):
        return management_reply(lab_reset.resume(lab_service(request), token(request), project_id, body, peer(request)))

    @app.get("/api/v1/projects/{project_id}/lab-reset")
    def lab_reset_preview(project_id: str, request: Request, action: lab_reset.Action, lab: str = Query("",max_length=64)):
        return lab_reset.preview(lab_service(request),token(request),project_id,action,lab)

    @app.post("/api/v1/projects/{project_id}/lab-reset",response_model=ManagementReply)
    def lab_reset_apply(project_id: str, request: Request, body: lab_reset.Confirm):
        service=lab_service(request)
        match_revision(request,body.revision)
        return management_reply(lab_reset.apply(service,token(request),project_id,body,peer(request)))

    @app.get('/api/v1/projects/{project_id}/lab-history', response_model=virtual_lab.LabHistory)
    def lab_history(project_id: str, request: Request, offset: int = Query(0,ge=0,le=2147483647), limit: int = Query(50,ge=1,le=100)):
        return virtual_lab.read(lab_service(request), token(request), project_id,offset=offset,limit=limit)

    @app.get('/api/v1/projects/{project_id}/lab-plan', response_model=virtual_lab.LabDetail)
    def saved_lab_plan(project_id: str, request: Request, plan_id: str = Query(pattern=r'^[a-f0-9]{32}$')):
        return virtual_lab.read(lab_service(request), token(request), project_id,plan_id=plan_id)

    @app.post('/api/v1/projects/{project_id}/lab-clone-cli', response_model=LabCommandReply)
    def lab_clone_cli(project_id: str, body: virtual_lab.CloneBody, request: Request):
        return virtual_lab.clone(lab_service(request), token(request), project_id,body,preview=True)

    @app.post('/api/v1/projects/{project_id}/lab-clone-jobs', response_model=JobReply,status_code=202)
    def lab_clone(project_id: str, body: virtual_lab.CloneBody, request: Request):
        return virtual_lab.clone(lab_service(request,body), token(request), project_id,body)

    @app.post('/api/v1/projects/{project_id}/lab-copy-jobs', response_model=JobReply,status_code=202)
    def lab_copy(project_id: str, body: virtual_lab.ImportBody, request: Request):
        return virtual_lab.copy_package(lab_service(request,body), token(request), project_id,body)

    @app.get('/api/v1/projects/{project_id}/lab-generated-topology', response_model=LabTopologyReply)
    def lab_generated_topology(project_id: str, request: Request, include_kind: bool = False,
                               plan_id: str = Query(pattern=r'^[a-f0-9]{32}$'),
                               generation_id: str = Query(pattern=r'^[a-f0-9]{32}$')):
        session(request)
        from .lab_projects import LabProjects
        return LabProjects(inventory, jobs).device_comparison(token(request), project_id, plan_id, generation_id, None, include_kind=include_kind)

    @app.get('/api/v1/projects/{project_id}/lab-device-comparison', response_model=DeviceComparisonReply)
    def lab_device_comparison(project_id: str, request: Request, ports_only: bool = False,
                              plan_id: str = Query(pattern=r'^[a-f0-9]{32}$'),
                              generation_id: str = Query(pattern=r'^[a-f0-9]{32}$'),
                              hostname: str = Query(min_length=1, max_length=255)):
        session(request)
        from .lab_projects import LabProjects
        return LabProjects(inventory, jobs).device_comparison(token(request), project_id, plan_id, generation_id, hostname, ports_only=ports_only)

    @app.post('/api/v1/projects/{project_id}/lab-image-profile', response_model=LabImageProfileReply)
    def lab_image_profile(project_id: str, body: LabImageProfileBody, request: Request):
        session(request)
        from .lab_projects import LabProjects
        from ..lab_images import profile
        with store.read_snapshot() as db:
            LabProjects(inventory, jobs)._project_access(db, token(request), project_id, readonly=True)
        # Only normalize the supplied form. Generation validates ownership against the actual CSV.
        return profile(body.image_profile, body.nodes, ())

    @app.post('/api/v1/projects/{project_id}/lab-composition-device', response_model=CompositionDeviceReply)
    def composition_device(project_id: str, body: CompositionDeviceBody, request: Request):
        session(request)
        from .lab_projects import LabProjects
        return LabProjects(inventory, jobs).composition_attachments(token(request), project_id, body, device=True)

    @app.post('/api/v1/projects/{project_id}/lab-composition-attachments', response_model=CompositionAttachmentReply)
    def composition_attachments(project_id: str, body: CompositionAttachmentBody, request: Request):
        session(request)
        from .lab_projects import LabProjects
        return LabProjects(inventory, jobs).composition_attachments(token(request), project_id, body)

    @app.post('/api/v1/projects/{project_id}/lab-composition-draft', response_model=CompositionDraftReply | CompositionExportReply)
    def composition_draft(project_id: str, body: CompositionDraftBody, request: Request):
        session(request)
        from .lab_projects import LabProjects
        return LabProjects(inventory, jobs).composition_draft(token(request), project_id, body)

    @app.get('/api/v1/projects/{project_id}/lab-generation-draft', response_model=DraftReply)
    def generation_summary(project_id: str, request: Request):
        from .lab_generation_draft import draft
        from .lab_projects import LabProjects
        return draft(LabProjects(inventory, jobs), token(request), project_id)

    @app.post('/api/v1/projects/{project_id}/lab-generation-draft', response_model=DraftReply)
    def generation_draft(project_id: str, body: DraftRequest, request: Request):
        session(request)
        from .lab_generation_draft import draft
        from .lab_projects import LabProjects
        return draft(LabProjects(inventory, jobs), token(request), project_id, body)

    @app.post("/api/v1/projects/{project_id}/lab-reproduction", response_model=ReproductionReply)
    def lab_reproduction(project_id: str, body: ReproductionBody, request: Request):
        session(request)
        from .lab_projects import LabProjects, reproduction_preview
        return reproduction_preview(LabProjects(inventory, jobs), token(request), project_id, body)

    @app.post('/api/v1/projects/{project_id}/lab-plan-cli', response_model=LabCommandReply)
    def lab_plan_cli(project_id: str, body: LabProjectPlanBody, request: Request):
        session(request)
        from .lab_projects import LabProjects
        return LabProjects(inventory, jobs).command(token(request), project_id, body)

    @app.get('/api/v1/projects/{project_id}/lab-endpoint-diagram', response_model=LabEndpointDiagramReply, response_model_exclude_unset=True)
    @app.get('/api/v1/projects/{project_id}/lab-endpoints', response_model=LabEndpointCatalogReply, response_model_exclude_unset=True)
    def lab_endpoints(project_id: str, request: Request,
                      lab_id: str = Query(pattern=r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$'),
                      generation_id: str = Query(pattern=r'^[a-f0-9]{32}$'),
             diagram_hosts: str | None = Query(default=None, max_length=65536), diagram_neighbors: bool = False):
        session(request)
        from .lab_projects import LabProjects
        return LabProjects(inventory, jobs).endpoint_catalog(token(request), project_id, lab_id, generation_id,
            diagram=request.url.path.endswith('/lab-endpoint-diagram'),
            diagram_hosts=diagram_hosts.split(',') if diagram_hosts is not None else None, diagram_neighbors=diagram_neighbors)

    @app.post('/api/v1/projects/{project_id}/lab-endpoint-candidates', response_model=LabCandidatesReply)
    def lab_endpoint_candidates(project_id: str, body: LabEndpointSelectionBody, request: Request):
        session(request)
        from .lab_projects import LabProjects
        return LabProjects(inventory, jobs).endpoint_catalog(token(request), project_id, body.lab_id, body.generation_id, body)

    @app.post('/api/v1/projects/{project_id}/lab-endpoint-csv', response_model=LabCsvReply)
    def lab_endpoint_csv(project_id: str, body: LabEndpointCsvBody, request: Request):
        session(request)
        from .lab_projects import LabProjects
        return LabProjects(inventory, jobs).endpoint_csv(token(request), project_id, body)

    @app.post('/api/v1/projects/{project_id}/lab-endpoint-generations', response_model=JobReply, status_code=202)
    def lab_endpoint_generation(project_id: str, body: LabEndpointGenerationBody, request: Request):
        session(request)
        if request.headers.get('idempotency-key') != body.request_key:
            raise WebUIError('WEBUI_JOB_INPUT', '受付キーを確認してください。', 422)
        from .lab_endpoint_jobs import submit
        from .lab_projects import LabProjects
        return submit(LabProjects(inventory, jobs), token(request), project_id, body)

    @app.get('/api/v1/projects/{project_id}/lab-endpoint-draft', response_model=LabDraftReply, response_model_exclude_unset=True)
    def lab_endpoint_draft_get(project_id: str, request: Request,
                               lab_id: str = Query(pattern=r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$')):
        session(request)
        from .lab_projects import LabProjects
        return LabProjects(inventory, jobs).endpoint_draft(token(request), project_id, lab_id)

    @app.post('/api/v1/projects/{project_id}/lab-endpoint-draft', response_model=LabDraftReply, response_model_exclude_unset=True)
    def lab_endpoint_draft_save(project_id: str, body: LabEndpointDraftBody, request: Request):
        session(request)
        from .lab_projects import LabProjects
        return LabProjects(inventory, jobs).endpoint_draft(token(request), project_id, body.lab_id, body)

    @app.post('/api/v1/projects/{project_id}/lab-plan-jobs', response_model=JobReply, status_code=202)
    def lab_plan_job(project_id: str, body: LabProjectPlanBody, request: Request):
        session(request)
        if request.headers.get('idempotency-key') != body.request_key:
            raise WebUIError('WEBUI_JOB_INPUT', 'Idempotency-Key と受付キーを一致させてください。', 422)
        from .lab_projects import LabProjects
        return LabProjects(inventory, jobs).submit(token(request), project_id, body)

    @app.post('/api/v1/lab-estimate', response_model=EstimateReply)
    def lab_estimate(body: dict, request: Request):
        session(request)
        from ..lab_sizing import estimate
        import shlex
        if body.get("use_defaults") is True and "resources" not in body:
            from .lab_resources import read
            with store.read_snapshot() as db:
                config = read(db)["resources"]
            del body["use_defaults"]
            counts = body.get("role_counts")
            config["images"] = {}
            config["roles"] = {k:v for k,v in config["roles"].items() if isinstance(counts, dict) and k in counts}
            body["resources"] = config
        result = estimate(body)
        data = shlex.quote(json.dumps(body, ensure_ascii=False))
        return dict(result, cli=f"printf '%s\n' {data} | alred project lab-estimate --lab-design -")

    @app.get('/api/v1/projects/{project_id}/lab-capacity', response_model=list[SavedCapacity])
    def lab_capacity(project_id: str, request: Request):
        session(request)
        from .lab_projects import LabProjects, saved_capacity
        return saved_capacity(LabProjects(inventory, jobs), token(request), project_id)

    @app.get('/api/v1/projects/{project_id}/lab-package', response_model=LabPackageReply, response_model_exclude_unset=True)
    def lab_package_options(project_id: str, request: Request, background: BackgroundTasks, design: bool = False, package_job: str = Query(pattern=r'^[a-f0-9]{32}$'), acknowledge_sensitive_config: bool = False):
        session(request)
        from .lab_projects import LabProjects
        service = LabProjects(inventory, jobs)
        with store.transaction() as db:
            service.authorize(db, token(request), project_id)
        from .lab_projects import select_package
        resolved = {}
        selected = select_package(jobs, token(request), project_id, package_job, acknowledge_sensitive_config, resolved=resolved)
        if design:
            from .lab_projects import package_view
            from .lab_resources import read, PRESETS
            from .lab_inspection import Inspection, scope as inspection_scope
            inspection = Inspection(selected, resolved)
            selected["material_sha256"] = inspection.files["package-manifest.yaml"]["sha256"]
            if inspection.cacheable:
                key = inspection_scope(token(request), project_id, package_job,
                                       acknowledge_sensitive_config, selected["root"], selected)
                selected.update(package_view(selected, inspection=inspection, prepare=inspection.remember))
                background.add_task(jobs.lab_inspections.prepare, key, inspection)
            else:
                selected.update(package_view(selected, inspection=inspection))
            with store.read_snapshot() as db:
                from ..clab_image_defaults import lab_values
                service._project_access(db, token(request), project_id, readonly=True)
                selected["resource_defaults"] = read(db)["resources"]
                selected["image_defaults"] = lab_values(db, project_id, selected["resource_defaults"])
                from ..project import digest, encoded as serialize_profile
                profiles = selected["image_defaults"]["profiles"]
                selected["image_defaults"]["stamps"] = {key:digest(serialize_profile(profile)) for key,profile in profiles.items()}
                selected["image_defaults"]["unknown_stamp"] = digest(serialize_profile(None))
                from .lab_resources import config_catalog
                selected["config_templates"]=config_catalog(db)["templates"]
            selected["presets"] = PRESETS
        return {key: selected[key] for key in LabPackageReply.model_fields if key in selected}

    @app.get("/api/v1/jobs/{ident}/log-comparison", response_model=HealthLogComparisonReply)
    def job_health_log_comparison(ident: str, request: Request, fabric_id: str | None = None):
        session(request)
        with store.transaction() as db:
            _, row = jobs.access(db, token(request), ident)
            payload = json.loads(row["payload"])
        if not row["project"]:
            raise WebUIError("HEALTH_LOG_COMPARISON", "一時解析の統合ログ比較は未対応です。原本は raw から参照できます。", 409)
        return health_log_comparison(row["project"], ident, request, payload.get("scope_id"), fabric_id)

    @app.get("/api/v1/projects/{project_id}/saved-results/{ident}/log-comparison", response_model=HealthLogComparisonReply)
    def health_log_comparison(project_id: str, ident: str, request: Request, scope_id: str | None = None, fabric_id: str | None = None):
        session(request)
        from .health_log_comparison import selection
        from ..collection_catalog import CatalogError
        try:
            return selection(inventory, jobs, token(request), project_id, ident, scope_id, fabric_id)
        except (CatalogError, ProjectError) as exc:
            raise WebUIError(getattr(exc, "code", "HEALTH_LOG_COMPARISON"), str(exc), 409) from exc

    @app.get("/api/v1/projects/{project_id}/saved-results/{ident}/artifacts", response_model=ArtifactSummary, response_model_exclude_unset=True)
    def saved_result_summary(project_id: str, ident: str, request: Request, scope_id: str | None = None):
        session(request)
        from .saved_results import ScopedResults
        return ScopedResults(jobs, project_id, scope_id).summary(token(request), ident)

    @app.post("/api/v1/projects/{project_id}/check-exceptions/test", response_model=ExampleReply)
    def exception_test(project_id: str, request: Request, body: Examples):
        session(request)
        return check_exceptions.test_examples(jobs, token(request), project_id, body)

    @app.post("/api/v1/projects/{project_id}/saved-results/{ident}/artifacts/{artifact_id}/check-exceptions/preview",
              response_model=check_exceptions.PreviewReply)
    def exception_preview(project_id: str, ident: str, artifact_id: str, request: Request, body: ExceptionPreview):
        session(request)
        return check_exceptions.preview(inventory, token(request), project_id, ident, artifact_id, body)

    @app.get("/api/v1/projects/{project_id}/saved-results/{ident}/artifacts/{artifact_id}/findings")
    def checklist_findings(
        project_id: str, ident: str, artifact_id: str, request: Request,
        generation: str = Query(pattern=r"^[a-f0-9]{64}$"),
        scope_id: str | None = None,
        position: int | None = Query(None, ge=0, lt=50000),
        triage: bool = False,
    ) -> dict:
        session(request)
        from .saved_results import ScopedResults
        from .checklist_findings import findings
        return findings(ScopedResults(jobs, project_id, scope_id), token(request), ident,
                        artifact_id, generation, position, triage)

    @app.get("/api/v1/projects/{project_id}/saved-results/{ident}/artifacts/{artifact_id}/insights")
    def saved_insights(
        project_id: str, ident: str, artifact_id: str, request: Request,
        scope_id: str | None = None,
        metric: Literal["percent", "mbps", "cpu", "memory", "errors", "health"] = "percent",
        direction: Literal["peak", "input", "output"] = "peak",
        comparison: Literal["ge", "le"] = "ge",
        threshold: float | None = Query(None, ge=0, allow_inf_nan=False),
        top: int = Query(10, ge=1, le=100),
    ) -> dict:
        session(request)
        from .saved_results import ScopedResults
        from .saved_insights import insights
        return insights(ScopedResults(jobs, project_id, scope_id), token(request), ident,
                        artifact_id, metric=metric, direction=direction, comparison=comparison,
                        threshold=threshold, top=top)

    @app.get("/api/v1/projects/{project_id}/saved-results/{ident}/artifacts/{artifact_id}/report/{format}", response_model=ReportDownloadInfo, response_model_exclude_unset=True, responses=REPORT_RESPONSES)
    def saved_report(project_id: str, ident: str, artifact_id: str, format: str, request: Request, scope_id: str | None = None, info: bool = False):
        session(request)
        from .saved_results import ScopedResults
        from .saved_reports import report
        return report(ScopedResults(jobs, project_id, scope_id), token(request), ident, artifact_id, format, info=info)

    @app.get("/api/v1/projects/{project_id}/saved-results/{ident}/download", response_model=DownloadInfo, response_model_exclude_unset=True, responses=BINARY_RESPONSES)
    def saved_result_download(project_id: str, ident: str, request: Request, scope_id: str | None = None, info: bool = False):
        session(request)
        from .saved_results import SavedResults
        from .downloads import download
        reader = SavedResults(jobs, project_id, scope_id).require_raw(token(request), ident)
        return download(reader, token(request), ident, info=info)

    @app.get("/api/v1/projects/{project_id}/saved-results/{ident}/artifacts/{artifact_id}", response_model=ArtifactReply, response_model_exclude_unset=True,
             responses={200: {"content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}})
    def saved_result_artifact(project_id: str, ident: str, artifact_id: str, request: Request, scope_id: str | None = None, table: bool = False, info: bool = False, text: bool = False, page: int = Query(default=0, ge=0, le=10000000), query: str = Query(default="", max_length=200), offset: int = Query(default=0, ge=0), host: str = Query(default="", max_length=256), profile: str = Query(default="", max_length=256), status: str = Query(default="", max_length=64), evidence_check: int | None = Query(default=None, ge=0), evidence_source: int | None = Query(default=None, ge=0, le=63), vni_resources: bool = False, vni_resource: int | None = Query(default=None, ge=0, le=10000000), vni_canonical: bool = False, generation: str | None = Query(None, pattern=r"^[a-f0-9]{64}$")):
        session(request)
        from .saved_results import ScopedResults
        reader = ScopedResults(jobs, project_id, scope_id)
        if vni_canonical and vni_resource is None:
            raise WebUIError("WEBUI_ARTIFACT_VIEW", "Canonical 詳細は VNI resource の機器別詳細で選択してください。", 422)
        if vni_resources or vni_resource is not None:
            if table or text or info or evidence_check is not None:
                raise WebUIError("WEBUI_ARTIFACT_VIEW", "VNI resource 表と他の取得方式は同時指定できません。", 422)
            from .vni_resources import projection
            if vni_canonical:
                reader.require_raw(token(request), ident)
            return projection(reader, token(request), ident, artifact_id, page=page, query=query, host=host, status=status, resource=vni_resource, canonical=vni_canonical)
        if evidence_check is not None:
            reader.require_raw(token(request), ident)
            from .check_evidence import sources, body as evidence_body
            if evidence_source is not None:
                return evidence_body(reader, token(request), ident, artifact_id, evidence_check, evidence_source, offset, generation)
            return sources(reader, token(request), ident, artifact_id, evidence_check, generation)
        if table:
            return reader.table(token(request), ident, artifact_id, page=page, query=query, host=host, profile=profile, status=status)
        reader.require_raw(token(request), ident)
        if text:
            from .artifact_views import text_view
            return text_view(reader, token(request), ident, artifact_id, offset)
        from .downloads import download
        return download(reader, token(request), ident, artifact_id, info=info)

    @app.get("/api/v1/jobs/{ident}/artifacts", response_model=ArtifactSummary, response_model_exclude_unset=True)
    def offline_artifacts(ident: str, request: Request, paged: bool = False):
        session(request)
        if paged:
            from .artifact_views import summary
            return summary(jobs, token(request), ident)
        from .offline_analysis import artifacts
        result = artifacts(jobs, token(request), ident)
        if result["kind"] == "lab-transfer" and result["data"].get("phase") == "START_INSPECTED":
            from ..lab_start_resources import inspection_window
            result["lab_start_valid_seconds"], _ = inspection_window(result["data"], manual=True)
        return result

    @app.get("/api/v1/jobs/{ident}/artifacts/{artifact_id}", response_model=ArtifactReply, response_model_exclude_unset=True,
             responses={200: {"content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}})
    def offline_artifact(ident: str, artifact_id: str, request: Request, download: bool = False, table: bool = False, stream: bool = False, info: bool = False, text: bool = False, page: int | None = Query(default=None, ge=0, le=10000000), query: str = Query(default="", max_length=200), offset: int = Query(default=0, ge=0), host: str = Query(default="", max_length=256), profile: str = Query(default="", max_length=256), status: str = Query(default="", max_length=64), evidence_check: int | None = Query(default=None, ge=0), evidence_source: int | None = Query(default=None, ge=0, le=63), column: int | None = Query(default=None, ge=0, le=255), value: str = Query(default="", max_length=200), sort_column: int | None = Query(default=None, ge=0, le=255), descending: bool = False, cable_group: Literal["confirmed", "candidates"] | None = None, vni_resources: bool = False, vni_resource: int | None = Query(default=None, ge=0, le=10000000), vni_canonical: bool = False):
        session(request)
        from .offline_analysis import artifacts
        if vni_canonical and vni_resource is None:
            raise WebUIError("WEBUI_ARTIFACT_VIEW", "Canonical 詳細は VNI resource の機器別詳細で選択してください。", 422)
        if vni_resources or vni_resource is not None:
            if table or text or info or stream or download or evidence_check is not None:
                raise WebUIError("WEBUI_ARTIFACT_VIEW", "VNI resource 表と他の取得方式は同時指定できません。", 422)
            from .vni_resources import projection
            return projection(jobs, token(request), ident, artifact_id, page=page or 0, query=query, host=host, status=status, resource=vni_resource, canonical=vni_canonical)
        if evidence_check is not None:
            from .check_evidence import sources, body as evidence_body
            if evidence_source is not None:
                return evidence_body(jobs, token(request), ident, artifact_id, evidence_check, evidence_source, offset)
            return sources(jobs, token(request), ident, artifact_id, evidence_check)
        if stream or info:
            from .downloads import download as attachment
            return attachment(jobs, token(request), ident, artifact_id, info=info)
        if text and not download and not table:
            from .artifact_views import text_view
            return text_view(jobs, token(request), ident, artifact_id, offset)
        if table and page is not None and not download and not text:
            from .artifact_views import table_view
            return table_view(jobs, token(request), ident, artifact_id, page, query, host, profile, status, column=column, value=value, sort_column=sort_column, descending=descending, cable_group=cable_group)
        return artifacts(jobs, token(request), ident, artifact_id, download=download, table=table)

    @app.get("/api/v1/jobs", response_model=JobListReply)
    def list_jobs(
        request: Request,
        temporary_only: bool = False,
        project_id: str | None = None,
        scope_id: str | None = Query(default=None, max_length=128),
        kind: Literal["overlay-plan", "topology-generate", "location-plan", "evidence-import", "evidence-create"] | None = None,
        before: int | None = Query(default=None, ge=1, le=2**63 - 1),
    ):
        session(request)
        return jobs.listing(token(request), project_id, before, temporary_only, kind, scope_id)

    @app.get("/api/v1/jobs/{ident}", response_model=JobReply)
    def get_job(ident: str, request: Request, image_progress: bool = False):
        session(request)
        if image_progress:
            return jobs.image_status(token(request), ident)
        return jobs.detail(token(request), ident)

    @app.post("/api/v1/jobs/{ident}/cancel", response_model=JobCancelReply, response_model_exclude_unset=True)
    def cancel_job(ident: str, body: JobCancelBody, request: Request):
        session(request)
        return jobs.cancel(token(request), ident, body.reason)

    @app.get("/api/v1/jobs/{ident}/download", response_model=DownloadInfo | ArchiveDownloadReply, response_model_exclude_unset=True, responses=BINARY_RESPONSES)
    def download_job(ident: str, request: Request, stream: bool = False, info: bool = False):
        session(request)
        if stream or info:
            from .downloads import download as attachment
            return attachment(jobs, token(request), ident, info=info)
        return jobs.download(token(request), ident)

    from .definition_editor import Definitions, probe
    definitions = Definitions(settings, store, inventory, jobs)

    @app.post("/api/v1/admin/ssh-credentials", response_model=ManagementReply)
    def ssh_credentials_post(body: SSHCredentialBody, request: Request):
        session(request)
        from .ssh_credentials import save
        return management_reply(save(definitions, token(request), body, peer(request)))

    @app.get("/api/v1/admin/ssh-bastion/keys/status", response_model=ServerKeyStatusReply)
    def server_key_status(request: Request, profile: str = Query(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")):
        session(request)
        from .bastion_keys import server_status
        return server_status(definitions, token(request), profile)

    @app.post("/api/v1/admin/ssh-bastion/keys/scan", response_model=BastionKeyScanReply)
    def bastion_key_scan(body: BastionKeyScanBody, request: Request):
        session(request)
        from .bastion_keys import scan
        return scan(definitions, token(request), body)

    @app.post("/api/v1/admin/ssh-bastion/keys/enroll", response_model=ManagementReply)
    def bastion_key_enroll(body: BastionKeyEnrollBody, request: Request):
        session(request)
        from .bastion_keys import enroll
        return management_reply(enroll(definitions, token(request), body, peer(request)))

    @app.get("/api/v1/admin/definitions", response_model=DefinitionSourcesReply, response_model_exclude_unset=True)
    def definitions_list(request: Request, project: str | None = None):
        session(request)
        return {"items": definitions.sources(token(request), project)}

    @app.get("/api/v1/admin/definitions/{ident}", response_model=DefinitionReply, response_model_exclude_unset=True)
    def definitions_read(ident: str, request: Request, project: str | None = None):
        session(request)
        return definitions.read(token(request), ident, project)

    @app.get("/api/v1/admin/definitions/{ident}/history/{revision}", response_model=DefinitionHistoryReply, response_model_exclude_unset=True)
    def definitions_history(ident: str, revision: str, request: Request, project: str | None = None):
        session(request)
        return definitions.history(token(request), ident, revision, project)

    @app.post("/api/v1/admin/definitions/{ident}/preview", response_model=DefinitionPreviewReply, response_model_exclude_unset=True)
    def definitions_preview(ident: str, body: DefinitionBody, request: Request):
        session(request)
        return definitions.preview(token(request), ident, body)

    @app.post("/api/v1/admin/definitions/{ident}/probe", response_model=DefinitionProbeReply, response_model_exclude_unset=True)
    def definitions_probe(ident: str, body: DefinitionBody, request: Request):
        session(request)
        source = definitions.source(token(request), ident, body.project)
        if source["kind"] == "location_rules":
            from ..location_codec import evaluate
            from ..collection_catalog import CatalogError
            try:
                return {"matches": evaluate(body.document, [body.sample])}
            except CatalogError as exc:
                raise WebUIError(exc.code, str(exc), 422) from exc
        if source["kind"] != "description_rules":
            raise WebUIError("WEBUI_DEFINITION_INVALID", "description-rules を選択してください。", 422)
        return {"matches": probe(body.document, body.sample)}

    @app.post("/api/v1/admin/definitions/{ident}/save", response_model=ManagementReply)
    def definitions_save(ident: str, body: DefinitionBody, request: Request):
        session(request)
        return management_reply(definitions.save(token(request), ident, body, peer(request)))

    @app.get("/api/v1/admin/download-policy", response_model=DownloadPolicyReply, response_model_exclude_unset=True)
    def download_policy_get(request: Request):
        session(request)
        from .download_policy import view
        return view(store, token(request))

    @app.post("/api/v1/admin/download-policy", response_model=ManagementReply, response_model_exclude_unset=True)
    def download_policy_post(body: DownloadPolicyBody, request: Request):
        session(request)
        from .download_policy import save
        return management_reply(save(store, token(request), body, peer(request)))

    @app.get("/api/v1/admin/storage-retention", response_model=StorageRootsReply | StorageRetentionReply, response_model_exclude_unset=True)
    def storage_retention_get(request: Request, root_id: str | None = Query(default=None, max_length=64)):
        session(request)
        from .storage_management import listing
        return listing(store, token(request), root_id)

    @app.post("/api/v1/admin/storage-retention", response_model=ManagementReply, response_model_exclude_unset=True)
    def storage_retention_post(body: StorageRetentionBody, request: Request):
        session(request)
        from .storage_management import mutate
        return management_reply(mutate(store, token(request), body, peer(request)))

    @app.get("/api/v1/admin/job-artifacts", response_model=JobArtifactsReply, response_model_exclude_unset=True)
    def job_artifacts(
        request: Request,
        older_than_days: int = Query(default=30, ge=0, le=3650),
        before: int | None = Query(default=None, ge=1, le=2**63 - 1),
    ):
        from .job_retention import web_listing

        session(request)
        return web_listing(jobs, token(request), older_than_days, before)

    @app.post("/api/v1/admin/job-artifacts/purge", response_model=ManagementReply, response_model_exclude_unset=True)
    def purge_job_artifact(body: JobPurgeBody, request: Request):
        from .job_retention import web_purge

        session(request)
        return management_reply(web_purge(jobs, token(request), body, peer(request)))

    @app.get("/api/v1/admin/runtime-locks", response_model=RuntimeLocksReply, response_model_exclude_unset=True)
    def list_runtime_locks(request: Request):
        session(request)
        return jobs.locks(token(request))

    @app.post("/api/v1/admin/runtime-locks/recover", response_model=LockRecoveryManagementReply, response_model_exclude_unset=True)
    def recover_runtime_lock(body: LockRecoveryBody, request: Request):
        session(request)
        return management_reply(jobs.recover_lock(token(request), body, peer(request)), model=LockRecoveryManagementReply)

    @app.post("/api/v1/admin/runtime-locks/recover-batch", response_model=ManagementReply)
    def recover_runtime_locks(body: LockRecoveryBatchBody, request: Request):
        session(request)
        return management_reply(jobs.recover_locks(token(request), body, peer(request)))

    @app.get("/api/v1/projects/{project_id}/inventory-export", response_model=InventoryExportPreviewReply, response_model_exclude_unset=True)
    def preview_inventory_export(
        project_id: str,
        request: Request,
        format: Literal["txt", "yaml", "tf", "zip"] = "zip",
        scope_id: str | None = Query(default=None, max_length=128),
    ):
        session(request)
        return inventory.read(
            token(request), project_id, scope_id, export_format=format
        )

    @app.post("/api/v1/projects/{project_id}/inventory-export", response_model=InventoryExportDownloadReply, response_model_exclude_unset=True)
    def download_inventory_export(
        project_id: str, body: InventoryExportBody, request: Request
    ):
        session(request)
        return inventory.read(
            token(request),
            project_id,
            body.scope_id,
            export_format=body.format,
            confirmation=body.confirmation,
        )

    def inventory_change(project_id, action, body, request):
        session(request)
        match_revision(request, body.revision)
        return management_reply(
            inventory.mutate(token(request), project_id, action, body, peer(request))
        )

    @app.get("/api/v1/projects/{project_id}/reference-changes", response_model=ReferenceChangesReply | ReferencePreviewReply, response_model_exclude_unset=True)
    def reference_changes(
        project_id: str,
        request: Request,
        source: str | None = Query(default=None, max_length=128),
    ):
        session(request)
        return inventory.reference_changes(token(request), project_id, source)

    @app.post(
        "/api/v1/projects/{project_id}/reference-plan", response_model=ManagementReply
    )
    def reference_plan(project_id: str, body: ReferencePlanBody, request: Request):
        return inventory_change(project_id, "reference-plan", body, request)

    @app.post(
        "/api/v1/projects/{project_id}/initialize", response_model=ManagementReply
    )
    def initialize_inventory(
        project_id: str, body: InventoryInitializeBody, request: Request
    ):
        return inventory_change(project_id, "initialize", body, request)

    @app.post(
        "/api/v1/projects/{project_id}/link-identity", response_model=ManagementReply
    )
    def link_inventory_identity(
        project_id: str, body: InventoryIdentityBody, request: Request
    ):
        return inventory_change(project_id, "link-identity", body, request)

    @app.post("/api/v1/projects/{project_id}/plan", response_model=ManagementReply)
    def plan_inventory(project_id: str, body: InventoryPlanBody, request: Request):
        return inventory_change(project_id, "plan", body, request)

    @app.post("/api/v1/projects/{project_id}/host-plan", response_model=ManagementReply)
    def plan_host(project_id: str, body: HostPlanBody, request: Request):
        return inventory_change(project_id, "host-plan", body, request)

    @app.post("/api/v1/projects/{project_id}/publish", response_model=ManagementReply)
    def publish_inventory(
        project_id: str, body: InventoryPublishBody, request: Request
    ):
        return inventory_change(project_id, "publish", body, request)

    @app.post("/api/v1/projects/{project_id}/sync", response_model=ManagementReply)
    def sync_inventory(project_id: str, body: InventoryActionBody, request: Request):
        return inventory_change(project_id, "sync", body, request)

    @app.get("/api/v1/iam/scopes/{scope_id}", response_model=IAMViewReply)
    def iam_scope(scope_id: str, request: Request):
        session(request)
        return iam.view(token(request), scope_id)

    @app.post("/api/v1/iam/scopes/{scope_id}/children", response_model=ManagementReply)
    def add_scope(scope_id: str, body: ChildBody, request: Request):
        session(request)
        match_revision(request, body.revision)
        return management_reply(
            iam.child(
                token(request),
                scope_id,
                body.name,
                body.kind,
                body.revision,
                body.current_password,
                body.reason,
                peer(request),
            )
        )

    @app.get(
        "/api/v1/iam/scopes/{scope_id}/member-candidates",
        response_model=MemberCandidatesReply,
    )
    def member_candidates(
        scope_id: str, request: Request, q: str = Query(default="", max_length=64)
    ):
        session(request)
        return iam.member_candidates(token(request), scope_id, q)

    @app.post("/api/v1/iam/scopes/{scope_id}/members", response_model=ManagementReply)
    def member_scope(scope_id: str, body: MemberBody, request: Request):
        session(request)
        match_revision(request, body.revision)
        return management_reply(
            iam.member(
                token(request),
                scope_id,
                body.username,
                body.roles,
                body.revision,
                body.current_password,
                body.reason,
                peer(request),
            )
        )

    @app.get("/api/v1/scopes", response_model=ScopeReply)
    def scopes(request: Request):
        user = session(request)
        from .role_policy import reference_only
        with store.read_snapshot() as db:
            items = store.scopes(user["user_id"],db=db)
            for item in items:
                if item["kind"]=="project":
                    env=db.execute("SELECT environment FROM project_registry WHERE scope_id=?",(item["id"],)).fetchone()
                    item.update(environment=env[0] if env else None,reference_only=reference_only(db,item["id"]))
            return {"items": items}

    @app.get("/api/v1/info", response_model=InfoReply)
    def info(request: Request):
        session(request)
        return {
            "name": "alred",
            "full_name": "Automated Laboratory Resource & Environment Deployment",
            "version": __version__,
            "capabilities": [
                "account.self",
                "scope.list",
                "account.admin.list",
                "account.admin.create",
                "account.admin.manage",
                "account.admin.ip-locks",
                "project.register",
                "iam.manage",
            ],
            "implementation_stage": "P2-offline-analysis",
            "ui_contract": UI_CONTRACT,
            "runtime_kind": "binary" if getattr(sys, "frozen", False) else "source",
        }

    from .activity import install as install_activity
    install_activity(app, jobs, session)
    from .ai_api import install as install_ai
    install_ai(app, jobs, session)
    from .ai_management import install as install_ai_management
    install_ai_management(app, jobs, session, peer, set_session)

    @app.get("/api/v1/openapi.json")
    def openapi(request: Request):
        session(request)
        spec = deepcopy(app.openapi())
        spec.setdefault("components", {})["securitySchemes"] = {
            "sessionCookie": {"type": "apiKey", "in": "cookie", "name": "alred_session"}
        }
        for path, methods in spec["paths"].items():
            for method, operation in methods.items():
                operation["security"] = (
                    []
                    if path in {"/", "/api/v1/auth/csrf", "/api/v1/auth/login", "/api/v1/branding"}
                    else [{"sessionCookie": []}]
                )
                parameters = operation.setdefault("parameters", [])
                parameters.append(
                    {
                        "in": "header",
                        "name": "X-Alred-UI-Contract",
                        "required": False,
                        "description": "WebUI の API 契約 ID。指定した場合は実行中のサーバーとの一致が必要。",
                        "schema": {"type": "string", "example": UI_CONTRACT},
                    }
                )
                revision_path = path in {
                    "/api/v1/iam/scopes/{scope_id}/children",
                    "/api/v1/iam/scopes/{scope_id}/members",
                    "/api/v1/iam/scopes/{scope_id}/policy",
                    "/api/v1/preferences",
                    "/api/v1/waiting", "/api/v1/admin/waiting", "/api/v1/admin/waiting/remove",
                    "/api/v1/admin/display-settings",
                    "/api/v1/admin/syslog",
                    "/api/v1/admin/audit/settings",
                    "/api/v1/admin/lab-templates",
                    "/api/v1/admin/lab-config-templates",
                    "/api/v1/admin/lab-resources",
                    "/api/v1/admin/clab-networks",
                    "/api/v1/admin/clab-images/defaults",
                    "/api/v1/admin/clab-servers",
                    "/api/v1/admin/clab-onboarding",
                    "/api/v1/admin/clab-probe-jobs",
                    "/api/v1/admin/clab-setup-jobs",
                    "/api/v1/admin/backups/policy",
                    *{
                        f"/api/v1/projects/{{project_id}}/{action}"
                        for action in (
                            "plan",
                            "publish",
                            "sync",
                            "reference-plan",
                            "host-plan",
                            "initialize",
                            "link-identity",
                        )
                    },
                }
                if method == "post" and revision_path:
                    parameters.append(
                        {
                            "in": "header",
                            "name": "If-Match",
                            "required": True,
                            "schema": {"type": "string"},
                            "description": "要求 body の確認済み revision を引用符で囲む。",
                        }
                    )
                if method == "post":
                    parameters.extend(
                        [
                            {
                                "in": "header",
                                "name": name,
                                "required": True,
                                "schema": {"type": "string"},
                            }
                            for name in ["X-CSRF-Token", "Origin"]
                        ]
                    )
        return spec

    @app.get(
        "/api/v1/openapi.yaml",
        response_class=Response,
        responses={200: {"description": "Authenticated OpenAPI YAML download", "content": {"application/yaml": {"schema": {"type": "string"}}}}},
    )
    def openapi_yaml(request: Request):
        import yaml

        # Use exactly the JSON contract, including auth, CSRF and error schemas.
        # This endpoint does not read deployment configuration or credentials.
        class PlainDumper(yaml.SafeDumper):
            def ignore_aliases(self, data):
                return True

        return Response(
            yaml.dump(openapi(request), Dumper=PlainDumper, allow_unicode=True, sort_keys=False),
            media_type="application/yaml",
            headers={"Content-Disposition": 'attachment; filename="alred-openapi.yaml"'},
        )

    assets = Path(__file__).parent / "static"
    if not (assets / "index.html").is_file():
        raise WebUIError(
            "WEBUI_ASSETS_MISSING",
            "WebUI asset がありません。frontend を build してください。",
        )
    try:
        compatible = (
            json.loads((assets / "ui-contract.json").read_text())["id"] == UI_CONTRACT
        )
    except (OSError, ValueError, KeyError, TypeError):
        compatible = False
    if not compatible:
        raise WebUIError(
            "WEBUI_ASSETS_INCOMPATIBLE",
            "画面と API の契約が一致しません。対応する frontend を build してから再起動してください。",
        )
    app.mount(
        "/assets",
        StaticFiles(directory=assets / "assets", check_dir=True),
        name="assets",
    )

    @app.get("/")
    def index():
        return FileResponse(assets / "index.html")

    @app.get("/api-reference", include_in_schema=False)
    def api_reference(request: Request):
        session(request)
        return FileResponse(assets / "api-reference.html")

    return app
