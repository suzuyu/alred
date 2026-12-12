"""Control state is diagnostic, never an implicit grant or recovery action."""
from typing import Literal

from pydantic import Field, JsonValue

from .generation_preview_models import Reply
from .input_lifecycle_models import HealthBeforeCandidate, PublicReservation
from .change_preview_models import BeforeFailAcknowledgement
from .project_inventory_models import InventoryRow
from .settings_models import ApprovalSource


class ApprovalConstraints(Reply):
    max_devices: int = Field(ge=1, le=50)
    save_on_success: bool
    rollback_policy: Literal['manual']


class ApprovalSummary(Reply):
    change_id: str
    paths: dict[str, str]
    artifacts: dict[str, str]
    device_count: int = Field(ge=0, le=50)
    capability_level: Literal['APPLY_VERIFIED', 'PLAN_ONLY']
    capability_warning: dict | None = None
    constraints: ApprovalConstraints


class EffectiveApprovalPolicy(Reply):
    sources: list[ApprovalSource]
    revision: str
    require_separate_approver: bool


class ApprovalReceipt(Reply):
    path: str
    sha256: str
    size: int = Field(ge=1)
    confirmation: str
    approver: str
    approval_id: str
    expires_at: str
    work_policy: dict | None = None
    purpose: Literal["rollback_only"] | None = None


class ExecutionCLIBase(Reply):
    cwd: str
    arguments: list[str]
    health_arguments: list[str]


class CompletedOverlayExecution(Reply):
    id: str
    change_id: str
    state: Literal['completed', 'rollback_closed']


class ApprovalRequestStatus(Reply):
    state: Literal['requested', 'rework']
    actor_name: str
    reason: str
    at: float


class OverlayOperationReply(Reply):
    maintenance_notice: str | None = None
    approval_request: ApprovalRequestStatus | None = None
    is_plan_creator: bool = False
    can_request_approval: bool = False
    can_rework_request: bool = False
    warning_acceptance: dict[str, str] | None = None
    scope_name: str | None = None
    id: str
    project_id: str
    scope_id: str
    can_apply: bool
    available_actions: list[Literal['apply', 'save', 'rollback', 'save-rollback', 'after', 'verify-rollback']]
    has_after_result: bool = False
    execution_cli_base: ExecutionCLIBase | None
    change_id: str
    state: str | None
    before_fail_ack: BeforeFailAcknowledgement | None
    summary: ApprovalSummary | None
    confirmation: str | None
    policy: EffectiveApprovalPolicy | None
    approval_hours: int | None = Field(default=None, ge=1, le=720)
    approval_expires_at: str | None = None
    approval_now: str
    proposed_expiry: str
    approval_lifetime: dict[str, int]
    can_approve: bool
    blocked_reason: str
    approval: ApprovalReceipt | None
    approval_valid: bool
    can_reconcile: bool
    reconciliation_confirmation: str | None
    cli: str
    targets: list[str]
    before: HealthBeforeCandidate | None
    preparation_only: bool = False
    linked_execution: CompletedOverlayExecution | None = None
    verification_confirmation: str | None = None
    work_started_at: str | None = None
    can_start_work: bool = False
    can_verify: bool = False
    verification_state: str = "before_verified"
    verification_reason: str = ""
    bastion_route: str | None


class LockReadRecord(Reply):
    # Legacy/incomplete owner records must remain inspectable by an administrator.
    # LockRoot owns validation; Jobs removes the private owner token before reply.
    document: dict[str, JsonValue] = Field(description='診断用の共通 lock 記録。所有者 token は非公開。')
    identity: list[int] = Field(min_length=2, max_length=2)
    hash: str


class LockInspectionReply(Reply):
    resource: str
    lock: LockReadRecord | None
    hold: LockReadRecord | None
    confirmation: str
    owner_alive: bool | None


class DiagnosticReservation(PublicReservation):
    owner: str
    resources: list[str]
    owner_label: str


class RuntimeLocksReply(Reply):
    root: str
    invalid_files: list[str]
    items: list[LockInspectionReply]
    reservations: list[DiagnosticReservation]


class ReferenceAttributeChange(Reply):
    hostname: str
    field: str
    before: JsonValue
    after: JsonValue


class ReferenceMembership(Reply):
    infrastructure: str
    fabric_ids: list[str]


class ReferenceClassificationChange(Reply):
    hostname: str
    before: ReferenceMembership
    after: ReferenceMembership


class ReferenceDefinitionUpdate(Reply):
    fabric_id: str
    added_members: list[str]


class DefinitionFunctionChange(Reply):
    hostname: str
    before: dict[str, JsonValue]
    after: dict[str, JsonValue]
    added_commands: list[str]
    removed_commands: list[str]


class ReferencePreviewReply(Reply):
    definition_files: list[str] | None = None
    definition_hashes: dict[str, str] | None = None
    definition_diff: str | None = None
    function_changes: list[DefinitionFunctionChange] | None = None
    source: str
    path: str
    current: str
    changed: bool
    sha256: str
    confirmation: str
    changes: list[ReferenceAttributeChange]
    added: list[InventoryRow]
    updated: list[str]
    classification_changes: list[ReferenceClassificationChange]
    blockers: list[str]
    definition_updates: list[ReferenceDefinitionUpdate]
    omitted: list[str]
    count: int = Field(ge=0)
    other_changes: list[str]
    cli: str
    iam_revision: int | None = None


class ReferenceError(Reply):
    path: str
    source: str | None
    error: str
    code: str | None = None


class ReferenceChangesReply(Reply):
    current: str | None
    pending: str | None
    entries: list[ReferencePreviewReply | ReferenceError]
    iam_revision: int
