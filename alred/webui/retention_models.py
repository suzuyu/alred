"""Retention candidates distinguish compressed evidence and disposable ZIPs."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .backup_models import CapacityReply


class Reply(BaseModel):
    model_config = ConfigDict(extra='forbid')


class StorageCategoryReply(Reply):
    bytes: int = Field(ge=0)
    allocated_bytes: int = Field(ge=0)
    files: int = Field(ge=0)


StorageCategory = Literal['operations', 'archives', 'collections', 'config_git',
                          'download_zip', 'read_cache', 'web_management', 'project_other']


class StorageUsageReply(Reply):
    categories: dict[StorageCategory, StorageCategoryReply]
    complete: bool
    warnings: list[str]


class StorageRootReply(Reply):
    id: str
    project_id: str
    project: str
    fabric: str
    label: str
    path: str


class StorageRootsReply(Reply):
    roots: list[StorageRootReply]
    storage_usage: StorageUsageReply


class RetentionPolicyReply(Reply):
    schema_version: Literal[1]
    auto_archive: bool
    auto_delete: bool
    archive_after_days: int = Field(ge=0, le=3650)
    delete_after_days: int = Field(ge=0, le=3650)
    keep_latest: int = Field(ge=0, le=3650)


class RetentionCandidateReply(Reply):
    change_id: str
    status: Literal['protected', 'eligible']
    bytes: int = Field(ge=0)
    action: Literal['archive', 'delete'] | None
    reason: str
    signature: str | None = None
    location: str | None = None
    additional_bytes: int | None = None
    capacity: CapacityReply | None = None
    date: str | None = None
    referenced: Literal[True] | None = None
    confirmation: str | None = None


class RetentionRunReply(Reply):
    # Empty history and partial legacy intent are valid; excluded unset fields
    # keep their existing HTTP representation.
    status: Literal['pending', 'completed', 'acknowledged'] | None = None
    change_id: str | None = None
    action: Literal['archive', 'delete'] | None = None
    actor: str | None = None
    reason: str | None = None
    at: float | None = None
    completed_at: float | None = None
    reviewed_by: str | None = None
    review_reason: str | None = None
    reviewed_at: float | None = None


class StorageRetentionReply(Reply):
    policy: RetentionPolicyReply
    revision: str
    policy_path: str
    items: list[RetentionCandidateReply]
    last_run: RetentionRunReply
    recovery_confirmation: str
    deletable_bytes: int = Field(ge=0)
    cli: str


class JobArtifactCandidateReply(Reply):
    job_id: str
    project_id: str
    completed_at: str
    status: Literal['protected', 'deleted', 'pending', 'available', 'zip_absent']
    bytes: int = Field(ge=0)
    reason: str | None = None
    confirmation: str | None = None
    purge_cli: str | None = None
    regenerate_cli: str | None = None
    kind: Literal['collection-zip'] | None = None
    maintenance_action: Literal['purge', 'regenerate'] | None = None
    source_bytes: int | None = None


class JobArtifactsReply(Reply):
    items: list[JobArtifactCandidateReply]
    older_than_days: int = Field(ge=0, le=3650)
    candidate_bytes: int = Field(ge=0)
    next_before: int | None
    cli: str
    storage_usage: StorageUsageReply
