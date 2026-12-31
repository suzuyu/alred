"""Nonsecret inventory responses preserve omission of owner-only metadata."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InventoryRow(Reply):
    hostname: str
    ip: str
    device_type: str
    fabric_ids: list[str]
    evidence: dict[str, str]
    role: str
    site: str
    infrastructure: str
    fabric_type: str
    dci_route_server: bool = False
    server_trunks: list[str] = Field(default_factory=list)


class InventoryFabric(Reply):
    id: str
    name: str
    infrastructure: str
    infrastructure_name: str
    fabric_type: str
    members: list[str]


class DciEndpoint(Reply):
    id: str
    site: str
    fabric_id: str
    members: list[str]


class DciRouteServers(Reply):
    id: str
    members: list[str]
    client_endpoints: list[str]


class DciPeReference(Reply):
    hostname: str
    display_name: str
    site: str


class DciCircuit(Reply):
    local_hostname: str
    local_interface: str
    pe_reference: str
    remote_interface: str | None


class DciTransport(Reply):
    provider: str
    service_id: str
    display_name: str
    pe_references: dict[str,DciPeReference]
    circuits: dict[str,DciCircuit]


class InventoryDci(Reply):
    id: str
    name: str
    endpoints: list[DciEndpoint]
    route_servers: list[DciRouteServers]
    members: list[str]
    bgws: list[str]
    rs: list[str]
    fabric_ids: list[str]
    transport: DciTransport | None = None


class LabPublication(Reply):
    lab_id: str
    generation_id: str
    source_sha256: str
    generation_sha256: str
    server_id: str
    route_id: str
    runtime_state: Literal["NOT_STARTED"]
    instance_id: str | None


class RegistrationChange(Reply):
    field: Literal["name", "environment"]
    before: str
    after: str


class IdentityCandidate(Reply):
    registry_id: str
    metadata_id: str
    root: str
    name: str
    environment: str
    current: str | None
    collections_id: str
    registered_name: str
    registered_environment: str
    registration_changes: list[RegistrationChange]
    confirmation: str


class ProjectInventoryReply(Reply):
    initialized: bool
    reference_only: bool = False
    current: str | None
    pending: str | bool | None
    can_manage: bool
    rows: list[InventoryRow]
    identity_issues: dict[str, str] = Field(default_factory=dict)
    device_ids: dict[str, str] | None = None
    device_types: list[str] | None = None
    fabrics: list[InventoryFabric]
    dci_domains: list[InventoryDci] = Field(default_factory=list)
    # Optional values are serialized only when supplied by server-side IAM.
    backend: Literal["containerlab"] | None = None
    lab: LabPublication | None = None
    root: str | None = None
    name: str | None = None
    environment: str | None = None
    needs_sync: bool | None = None
    source: str | None = None
    drift: list[str] | None = None
    revision: int | None = Field(default=None, ge=1)
    identity_link: IdentityCandidate | None = None
    identity_can_update_registration: bool | None = None
