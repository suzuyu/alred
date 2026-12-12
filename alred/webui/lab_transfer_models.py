"""Nonsecret server and route selections shared by transfer/probe OpenAPI."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class Reply(BaseModel):
    model_config=ConfigDict(extra='forbid')


class LabTransferServerReply(Reply):
    id: str
    name: str
    revision: int = Field(ge=1)
    transport: Literal['local','ssh']


class LabTransferServersReply(Reply):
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
