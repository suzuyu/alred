"""Explicit API responses for offline Lab editing and input validation."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from .topology_models import TopologyModel


class Reply(BaseModel):
    model_config = ConfigDict(extra='forbid')


class LabCommandReply(Reply):
    cli: str
    executed: Literal[False]


class LabPackageReply(Reply):
    package_id: str
    hostnames: list[str]
    sensitive: bool


class LabDraftReply(Reply):
    schema_version: Literal[1]
    revision: int = Field(ge=0)
    lab_id: str
    draft_id: str
    generation_id: str | None = None
    updated_at: float | None = None
    validated: Literal[False] | None = None
    config_hashes: dict[str, str] | None = None
    linux_csv: str | None = None
    kind_cluster_csv: str | None = None
    image_profile: str | None = None


class LabAttachmentReply(Reply):
    host: str
    interface: str


class LabGatewayReply(Reply):
    vrf: str
    ipv4: list[str]
    ipv6: list[str]
    l2vni: int | None
    l3vni: int | None


class LabVlanCandidateReply(Reply):
    vlan: int
    selectable: bool
    reasons: list[str]
    gateway: LabGatewayReply | None


class LabCandidatesReply(Reply):
    generation_id: str
    status: Literal['BLOCKED', 'AVAILABLE']
    reasons: list[str]
    vlans: list[LabVlanCandidateReply]
    attachments: list[LabAttachmentReply]


class LabImageReply(Reply):
    image: str


class LabImageTopologyReply(Reply):
    kinds: dict[str, LabImageReply]
    nodes: dict[str, LabImageReply]


class LabImageProfileReply(Reply):
    topology: LabImageTopologyReply


class LabCsvFilesReply(Reply):
    linux: str
    kind: str


class LabCsvReply(Reply):
    generation_id: str
    runtime_verified: Literal[False]
    csv: LabCsvFilesReply
    config_hashes: dict[str, str]
    image_profile: LabImageProfileReply


class LabPortAttributesReply(Reply):
    switchport: bool | None = None
    mode: Literal['access', 'trunk'] | None = None
    access_vlan: int | None = None
    native_vlan: int | None = None
    allowed_vlans: list[int] | None = None
    port_channel: str | None = None
    lacp_mode: Literal['active', 'passive', 'on'] | None = None
    vpc_id: int | None = None
    vpc_peer_link: bool | None = None


class LabPortReply(Reply):
    interface: str
    errors: list[str]
    provenance: list[str]
    explicit: LabPortAttributesReply
    effective: LabPortAttributesReply
    observed_admin: Literal['unspecified', 'enabled', 'disabled']
    status: Literal['PARSED', 'UNKNOWN']
    description: str | None = None


class LabHostPortsReply(Reply):
    status: Literal['PARSED', 'UNKNOWN']
    errors: list[str]
    ports: dict[str, LabPortReply]
    source_sha256: str


class LabEndpointCatalogReply(Reply):
    lab_id: str
    generation_id: str
    runtime_verified: Literal[False]
    image_defaults: dict[str, str]
    # Canonical endpoint intent belongs to the shared generator schema.
    endpoint_intent: JsonValue
    hosts: dict[str, LabHostPortsReply]


class LabEndpointDiagramReply(Reply):
    lab_id: str
    generation_id: str
    runtime_verified: Literal[False]
    source: str
    node_count: int = Field(ge=0)
    link_count: int = Field(ge=0)
    model: TopologyModel | None
    total_nodes: int = Field(ge=0)
    total_links: int = Field(ge=0)
    omitted_nodes: int = Field(ge=0)
    omitted_links: int = Field(ge=0)
    available_hosts: list[str]
    selected_hosts: list[str]
    include_neighbors: bool
    message: str | None = None
