"""Access ceilings and first-trust candidates never contain authentication data."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Reply(BaseModel):
    model_config = ConfigDict(extra='forbid')


class ReservationClockReply(Reply):
    status: Literal['active', 'protected', 'finishing', 'expired', 'released']
    expires_at: float
    absolute_expires_at: float


class DeviceAccessReply(Reply):
    mode: Literal['none', 'read', 'write']
    can_read: bool
    can_write: bool
    pending: int = Field(ge=0)
    server_time: float
    reservation: ReservationClockReply | None = None


class CollectionCLIReply(Reply):
    cli: str | None
    message: str


class DeviceKeyCandidateReply(Reply):
    hostname: str
    ip: str
    port: int = Field(ge=1, le=65535)
    status: Literal['failed', 'new', 'match', 'changed']
    algorithm: str | None
    fingerprint: str | None
    registered_fingerprints: list[str]
    message: str | None = None


class DeviceKeyScanReply(Reply):
    skipped: list[str] = Field(default_factory=list)
    id: str
    expires_at: float
    items: list[DeviceKeyCandidateReply]
