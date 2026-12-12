"""Typed saved topology projection; raw artifact endpoints have separate contracts."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, JsonValue


TOPOLOGY_VIEW_BYTES = 64 * 1024**2


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Point(Reply):
    x: float | int
    y: float | int


class BoundaryReference(Reply):
    kind: Literal['pe','cloud']
    label: str
    domain_id: str
    authorization_hosts: list[str]
    display_hosts: list[str]
    managed: Literal[False]


class NodeData(Reply):
    label: str
    hostname: str | None
    interface: str | None
    kind: Literal["interface", "device", "label", "group"]
    stroke: str
    fill: str
    border: bool
    reference: BoundaryReference | None = None
    logical_resource: Literal[True] | None = None


class Node(Reply):
    id: str
    type: Literal["alredTopology"]
    position: Point
    width: float | int
    height: float | int
    data: NodeData
    parentId: str | None = None


class EdgeData(Reply):
    source_host: str | None
    target_host: str | None
    source_interface: str | None
    target_interface: str | None
    stroke: str
    dashed: bool
    width: int
    dash_pattern: str | None
    source_anchor: Point
    target_anchor: Point
    directed: bool


class Edge(Reply):
    id: str
    source: str
    target: str
    label: str
    sourceHandle: Literal["left", "right", "top", "bottom"]
    targetHandle: Literal["left", "right", "top", "bottom"]
    data: EdgeData


class TopologyModel(Reply):
    logical_scope_hosts: list[str] | None = None
    logical_display_hosts: list[str] | None = None
    schema_version: Literal[1]
    kind: Literal["TopologyView"]
    title: str
    nodes: list[Node]
    edges: list[Edge]


class DeviceInterface(Reply):
    interface: str
    ipv4: list[str]
    ipv6: list[str]


class DeviceNeighbor(Reply):
    address: str
    remote_as: str | None
    update_source: str | None
    evpn: bool
    rr_client: bool
    resolution: str


class DeviceBGP(Reply):
    local_as: str
    router_id: str | None
    cluster_id: str | None
    neighbors: list[DeviceNeighbor]


class DeviceDetails(Reply):
    source: str
    parser_version: str
    vrf: Literal["default"]
    interfaces: list[DeviceInterface]
    bgp: list[DeviceBGP]
    operational_state: str


class ProjectedTopology(Reply):
    logical_catalog: dict[str, dict[str, JsonValue]] = {}
    operational: dict[str, dict[str, JsonValue]] = {}
    bgp_sessions: list[dict[str, JsonValue]] = []
    ip_links: list[dict[str, JsonValue]] = []
    device_details: dict[str, DeviceDetails] = {}
    model: TopologyModel
    models: dict[Literal["physical", "underlay", "evpn", "overlay-service", "logical-l3", "logical-l2"], TopologyModel]
    overlay_service_details: dict[str, TopologyModel] = {}
    overlay_detail_omitted: int = 0
    connections: list[dict[str, JsonValue]]
    external_available: bool
    external_connections: list[dict[str, JsonValue]]
    limitations: list[str]
    diagnostics: dict[str, JsonValue]
    diagnostic_reviews: list[dict[str, JsonValue]]
    selection: dict[str, JsonValue]


class TopologyHost(Reply):
    hostname: str
    fabric_ids: list[str]


class SavedTopologyReply(Reply):
    id: str | None
    message: str | None = None
    created_at: str | None = None
    can_full: bool | None = None
    kind: Literal["topology-generate"] | None = None
    data: ProjectedTopology | None = None
    files: list[JsonValue] | None = None
    view_only: Literal[True] | None = None
    hosts: list[TopologyHost] | None = None
