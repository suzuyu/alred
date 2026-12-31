"""Explicit API responses for offline Lab editing and input validation."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from .topology_models import TopologyModel
from .generation_preview_models import LabSelectionReply


class Reply(BaseModel):
    model_config = ConfigDict(extra='forbid')


class LabCommandReply(Reply):
    cli: str
    executed: Literal[False]


class LabHost(Reply):
    fabric_ids: list[str]
    hostname: str
    role: str
    site: str


class EstimateReply(Reply):
    required: dict[str, int]
    remaining: dict[str, int]
    below_default: bool
    cli: str


class SavedCapacity(Reply):
    name: str
    id: str
    observed_at: str
    limits: dict[str, int]


class LabResourceReply(Reply):
    revision: int
    document: str
    resources: dict[str, JsonValue]
    presets: dict[str, dict[str, int]]


class LabPackageReply(Reply):
    l3vni: dict[str,list[dict[str,JsonValue]]] | None = None
    material_sha256: str | None = None
    image_defaults: dict[str, JsonValue] | None = None
    config_templates: list[dict[str, JsonValue]] | None = None
    candidates: list[dict[str, JsonValue]] | None = None
    cables: list[dict[str, JsonValue]] | None = None
    role_functions: dict[str, dict[str,str]] | None = None
    role_names: list[str] | None = None
    configured_ports: dict[str, dict[str, str]] | None = None
    has_lab_groups: bool | None = None
    resource_defaults: dict[str, JsonValue] | None = None
    presets: dict[str, dict[str, int]] | None = None
    diagram: LabSelectionReply | None = None
    rows: list[LabHost] | None = None
    archive_sha256: str
    external_checksum_verified: bool
    package_id: str
    hostnames: list[str]
    lldp_hosts: list[str]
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


class AttachmentAddress(Reply):
    prefix: str
    gateway: str
    ip: str


class AttachmentVlan(Reply):
    vlan: int
    vrf: str
    ipv4: list[AttachmentAddress]
    ipv6: list[AttachmentAddress]


class AttachmentPair(Reply):
    left: str
    right: str
    vpc: int
    vlans: list[AttachmentVlan]


class CompositionAttachmentReply(Reply):
    pairs: list[AttachmentPair]
    reasons: list[str]


class PhysicalPortReply(Reply):
    speed: str | None
    mtu: str | None
    addresses: list[str]
    allowed: str | None
    native: int | None
    access: int | None
    port: str
    channel: str | None
    vpc: int | None
    peer_link: bool
    mode: str | None
    lacp: str | None
    admin: str
    errors: list[str]


class DevicePortReply(PhysicalPortReply):
    occupied: bool


class DeviceConfigView(Reply):
    sha256: str | None
    text: str | None
    ports: list[PhysicalPortReply]
    status: Literal["PARSED", "UNKNOWN"]


class DeviceComparisonReply(Reply):
    generation_id: str
    hostname: str
    source: DeviceConfigView | None
    generated: DeviceConfigView
    diff: str | None
    parser_version: str
    source_ip: str | None
    lab_ip: str | None


class DeviceMemberReply(Reply):
    left: str
    right: str
    vpc: int


class DeviceNetworkReply(Reply):
    has_svi: bool
    vlan: int
    name: str | None
    state: str
    vrf: str | None
    ipv4: list[str]
    ipv6: list[str]
    anycast: bool
    pairs: list[DeviceMemberReply]
    reasons: list[str]


class CompositionDeviceReply(Reply):
    status: Literal["PARSED", "UNKNOWN"]
    domain: str | None
    peer: str | None
    virtual: bool
    ports: list[DevicePortReply]
    vlans: list[DeviceNetworkReply]
    reasons: list[str]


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
    estimate_input: dict[str, JsonValue]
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


class LabInitScript(Reply):
    text: str
    sha256: str
    legacy: bool


class LabKindConfig(Reply):
    cluster: str
    path: str
    text: str
    sha256: str
    diff: str | None


class LabTopologyReply(Reply):
    kind_configs: list[LabKindConfig]
    init_script: LabInitScript | None
    script_diff: str | None
    generation_id: str
    previous: str | None
    text: str
    sha256: str
    diff: str | None
    cli: str
    delivery: dict[str, str | bool]
