"""Nonsecret template and ordinary bastion selections preserve IAM filtering."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Reply(BaseModel):
    model_config = ConfigDict(extra='forbid')


class LabTemplateReply(Reply):
    id: str
    revision: int = Field(ge=1)
    enabled: bool
    document: str
    sha256: str


class LabTemplatesReply(Reply):
    server_id: str
    revision: int = Field(ge=0)
    default_id: str | None
    items: list[LabTemplateReply]
    store_path: str | None = None


class BastionRouteReply(Reply):
    id: str
    profile_id: str
    methods: list[Literal['stored-key', 'runtime-password']]
    default_method: Literal['stored-key', 'runtime-password']


class BastionRoutesReply(Reply):
    items: list[BastionRouteReply]
