"""Exact, nonsecret settings contracts; canonical definition content stays JSON."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue


class Reply(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


Permission = Literal['collect', 'collect_multi_fabric', 'inventory_write', 'plan', 'approve',
                     'accept_health_fail', 'accept_capability_warning', 'allocation_manage', 'iam_manage', 'work_policy_manage', 'configure', 'secret_read', 'secret_export', 'evidence_import', 'evidence_import_sensitive']
Role = Literal['owner', 'administrator', 'editor', 'viewer', 'browser']


class RolePermissions(Reply):
    owner: list[Permission]
    administrator: list[Permission]
    editor: list[Permission]
    viewer: list[Permission]
    browser: list[Permission]


class RolePolicyReply(Reply):
    revision: int = Field(ge=1)
    roles: RolePermissions
    limits: RolePermissions


class ApprovalSource(Reply):
    scope_id: str
    name: str
    kind: Literal['project', 'infrastructure']
    require_separate_approver: bool


class ApprovalPolicyReply(Reply):
    sources: list[ApprovalSource]
    revision: str
    require_separate_approver: bool
    editable: bool
    scope_id: str


class ExecutionPolicyReply(Reply):
    schema_version: Literal[1]
    allow_multi_fabric_collection: bool
    revision: str


class CollectionPolicyReply(Reply):
    allowed_fabric_ids: list[str]


class PreferencesReply(Reply):
    revision: int = Field(ge=1)
    scheme: Literal['system', 'light', 'dark']
    contrast: Literal['system', 'default', 'high', 'glass']


class AssignableScope(Reply):
    id: str
    name: str
    kind: Literal['project', 'infrastructure', 'fabric', 'rs']
    path: str
    project_id: str
    revision: int = Field(ge=1)
    allowed_roles: list[Role]


class AssignableScopesReply(Reply):
    items: list[AssignableScope]


class DeviceGroup(Reply):
    id: str
    name: str
    source: str
    revision: str
    hosts: list[str]


class DeviceGroupsReply(Reply):
    items: list[DeviceGroup]
    warnings: list[str]


class DownloadPolicyReply(Reply):
    schema_version: Literal[1]
    warning_bytes: int = Field(ge=1)
    max_archive_bytes: int | None
    max_artifact_bytes: int | None
    revision: str
    path: str
    state: str


DefinitionKind = Literal['ssh_bastion', 'evidence_import', 'transceiver_catalog', 'cable_colors',
                         'location_rules', 'roles', 'sites', 'fabrics', 'mappings', 'description_rules',
                         'device_groups', 'health_observation', 'config_storage']


class DefinitionSource(Reply):
    id: str
    kind: DefinitionKind
    path: str
    scope: str
    hosts: list[str] | None


class DefinitionSourcesReply(Reply):
    items: list[DefinitionSource]


class DefinitionRecord(Reply):
    update_id: str
    before: str
    after: str
    at: float | None = None
    actor: str | None = None
    outcome: Literal['saved', 'rolled-back'] | None = None


class DefinitionReply(DefinitionSource):
    csv: str | None
    csv_error: str | None
    revision: str
    document: JsonValue
    yaml: str
    error: str
    history: list[DefinitionRecord]


class DefinitionHistoryReply(Reply):
    yaml: str
    document: JsonValue


class ClassificationValues(Reply):
    role: str | None
    site: str | None
    infrastructure: str | None
    fabric_type: str | None
    fabric_ids: list[str] | None


class ClassificationChange(Reply):
    hostname: str
    before: ClassificationValues
    after: ClassificationValues


class DefinitionImpact(Reply):
    revision: str | None
    changes: list[ClassificationChange]


class DefinitionPreviewReply(Reply):
    confirmation: str
    document: JsonValue
    yaml: str
    expanded: dict[str, JsonValue]
    diff: str
    revision: str
    new_revision: str
    source: DefinitionSource
    impact: DefinitionImpact


class DescriptionMatch(Reply):
    remote_host: str
    remote_if: str
    rule_name: str


class LocationFields(Reply):
    region: str
    dc: str
    floor: str
    room: str
    rack: str
    start: int = Field(ge=1, le=999)
    end: int = Field(ge=1, le=999)
    powerA: str
    powerB: str


class LocationMatch(Reply):
    status: Literal['unstructured', 'invalid_format', 'ambiguous', 'parsed']
    fields: LocationFields | None
    rule_id: str | None
    parser_version: str


class DefinitionProbeReply(Reply):
    matches: list[DescriptionMatch] | list[LocationMatch]
