"""Concrete response contracts for backup administration and progress actions."""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Reply(BaseModel):
    model_config = ConfigDict(extra='forbid')


class BackupOptionsReply(Reply):
    profile: Literal['management','management-config','management-latest','full']
    config_history: Literal['latest','all']
    include_config_git: bool
    include_operations: bool
    include_images: bool


class BackupPolicyReply(Reply):
    revision: int = Field(ge=1)
    directory: str
    auto_delete: Literal[False]


class CapacityThresholdsReply(Reply):
    warning_bytes: int
    warning_percent: float
    hold_bytes: int
    hold_percent: float
    critical_bytes: int
    warning_inode_percent: float
    hold_inode_percent: float


class CapacityReply(Reply):
    status: Literal['ok','warning','hold','critical','read_only','unknown']
    additional_bytes: int = Field(ge=0)
    policy: CapacityThresholdsReply
    total_bytes: int | None
    available_bytes: int | None
    available_percent: float | None
    inode_available_percent: float | None
    hold_reserve_bytes: int | None
    shortfall_bytes: int | None


class BackupCategoryReply(Reply):
    files: int = Field(ge=0)
    logical_bytes: int = Field(ge=0)


class BackupEstimateReply(BackupCategoryReply):
    categories: dict[str,BackupCategoryReply]
    compressed_bytes: None
    peak_additional_bytes: int = Field(ge=0)
    capacity: CapacityReply
    estimate_only: Literal[True]


class BackupPlanReply(Reply):
    schema_version: Literal[1]
    id: str = Field(pattern=r'^[a-f0-9]{32}$')
    created_at: str
    options: BackupOptionsReply
    config_file: str | None
    output_directory: str
    fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')
    estimate: BackupEstimateReply
    metadata: dict[str,Any]
    project_count: int = Field(ge=0)
    cli_plan: str
    cli_create: str
    observations: list[dict[str,Any]]
    executed: Literal[False]
    destination_revision: int = Field(ge=1)
    blocker: Literal["lock","hold","both"] | None = None


class BackupReceiptReply(Reply):
    plan_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    phase: Literal['STARTED','COMPLETED','FAILED','UNKNOWN']
    output: str
    schema_version: Literal[1] | None = None
    snapshot_at: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    files: int | None = None
    logical_bytes: int | None = None
    encrypted_bytes: int | None = None
    sha256: str | None = None
    format: str | None = None
    verified_files: bool | None = None
    activated: Literal[False] | None = None
    error: str | None = Field(default=None,pattern=r'^[A-Z0-9_]{1,80}$')
    blocker: Literal["lock","hold","both"] | None = None
    options: BackupOptionsReply | None = None
    planned_at: float | None = Field(default=None,allow_inf_nan=False)
    product_version: str | None = Field(default=None,pattern=r'^[a-zA-Z0-9.+-]{1,64}$')
    availability: Literal["matched","unchecked","invalid","unavailable","missing","changed"] | None = None


class BackupListingReply(Reply):
    policy: BackupPolicyReply
    items: list[BackupReceiptReply]
    all_projects: Literal[True]
    total: int
    offset: int


class BackupCancelReply(Reply):
    requested: Literal[True]
    message: str
