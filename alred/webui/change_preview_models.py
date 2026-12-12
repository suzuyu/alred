"""Change admission replies describe fixed plans, never grant execution rights."""
from typing import Literal

from pydantic import Field

from .generation_preview_models import Reply, CollectionExportPreviewReply
from .input_lifecycle_models import HealthBeforeCandidate
from .settings_models import DeviceGroup


class ConnectionProtection(Reply):
    rule_id: str
    line_count: int = Field(ge=1)
    sample: str


class ChangeHost(Reply):
    hostname: str
    usage: Literal['configuration', 'dependency-read'] | None = None
    address: str | None = None
    source_sha256: str | None = None
    commands_sha256: str | None = None
    count: int | None = Field(default=None, ge=0)
    status: Literal['READY', 'NO_CHANGE'] | None = None
    connection_protection: list[ConnectionProtection] | None = None
    excluded_prefix_lines: int | None = Field(default=None, ge=0)
    display_commands: list[str] | None = None


class ChangePreviewReply(Reply):
    confirmation: str
    action: Literal['push', 'save', 'apply', 'rollback', 'save-rollback', 'after', 'verify-rollback']
    hosts: list[ChangeHost]
    cli: str
    serial: Literal[1]
    automatic_save: bool
    automatic_rollback: Literal[False]


class BeforeFailAcknowledgement(Reply):
    reason: str
    actor: str
    confirmed_at: str
    before: HealthBeforeCandidate
    desired_sha256: str
    targets: list[str]


class OverlayPlanPreviewReply(CollectionExportPreviewReply):
    maintenance_notice: str | None = None
    group_selection: list[DeviceGroup]
    before_fail_ack: BeforeFailAcknowledgement | None
    change_id: str
    targets: list[str]
    observers: list[str]
    before: HealthBeforeCandidate


class SavedOverlayReference(Reply):
    id: str
    change_id: str
    phase: Literal['inspection', 'after', 'rollback']
    assessment: Literal['PASS', 'WARN', 'FAIL', 'UNKNOWN']
    completed_at: str
    hosts: list[str]
    profiles: list[str]
    input_source: Literal['upload', 'device', 'cli']


class OverlayReferenceCandidatesReply(Reply):
    items: list[SavedOverlayReference]


class PreparationHandoffReply(Reply):
    id: str
    change_set: dict
    targets: list[str]
    created_at: str
    allocation_id: str | None


class PreparationCandidate(Reply):
    id: str
    created_at: str
    change_id: str


class PreparationCandidatesReply(Reply):
    items: list[PreparationCandidate]


class SavedConfigProvenance(Reply):
    source: str
    phase: Literal['inspection', 'after', 'rollback']
    collected_at: str
    snapshot_sha256: str
    artifacts_sha256: str


class LatestConfigProvenance(Reply):
    source: str
    phase: Literal['latest-config']
    collected_at: str
    config_sha256: str
    version_source: str
    version_collected_at: str


class OverlayPreparationPreviewReply(CollectionExportPreviewReply):
    maintenance_notice: str | None = None
    group_selection: list[DeviceGroup]
    change_id: str
    targets: list[str]
    observers: list[str]
    preparation_only: Literal[True]
    provenance: dict[str, SavedConfigProvenance | LatestConfigProvenance]


class ConvergenceCandidate(Reply):
    id: str
    change_id: str
    created_at: float
    assessment: Literal['VERIFIED', 'OBSERVED_HEALTHY', 'WARN', 'FAIL', 'UNKNOWN', 'PLAN_ERROR']


class ConvergenceCandidatesReply(Reply):
    items: list[ConvergenceCandidate]


class ConvergenceAttempt(Reply):
    job: str
    observed_at: str
    assessment: Literal['VERIFIED', 'OBSERVED_HEALTHY', 'WARN', 'FAIL', 'UNKNOWN', 'PLAN_ERROR']


class ConvergencePreviewReply(CollectionExportPreviewReply):
    attempts: list[ConvergenceAttempt]
    consecutive_passes: int = Field(ge=1, le=100)
