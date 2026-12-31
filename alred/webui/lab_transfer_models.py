"""Nonsecret server and route selections shared by transfer/probe OpenAPI."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class Reply(BaseModel):
    model_config=ConfigDict(extra='forbid')


class ReservedNetwork(Reply):
    lab_id: str
    network: str
    revision: int
    server_revision: int


class LabTransferServerReply(Reply):
    cpu_ratio: str = "2"
    id: str
    name: str
    revision: int = Field(ge=1)
    transport: Literal['local','ssh']
    reserved_networks: list[ReservedNetwork] = Field(default_factory=list)
    kind_access_required: bool = False
    kind_profiles: list[dict[str,str]] = Field(default_factory=list)


class Placement(Reply):
    id: str
    server_id: str
    lab_id: str
    generation_id: str
    workspace_id: str
    instance_id: str


class PreviousPlacement(Placement):
    server_revision: int
    destination_changed: bool


class LaunchProgress(Reply):
    job_id: str
    stage: Literal["launch", "observe", "matched", "expired"]
    valid_seconds: int = Field(ge=0, le=86400)


class LabTransferServersReply(Reply):
    progress: dict[str, LaunchProgress] = Field(default_factory=dict)
    project_name: str
    placements: list[Placement] = Field(default_factory=list)
    previous_placements: list[PreviousPlacement] = Field(default_factory=list)
    items: list[LabTransferServerReply]
    recovery_allowed: bool = False


class ServerRouteReply(Reply):
    id: str
    profile_id: str
    methods: list[Literal['stored-key','runtime-password']]
    default_method: Literal['stored-key','runtime-password']
    cli_base: str | None


class ServerRoutesReply(Reply):
    items: list[ServerRouteReply]
