"""Input reception is not verification; public reservations carry no capabilities."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class Reply(BaseModel):
    model_config = ConfigDict(extra='forbid')


class EvidenceImportLimits(Reply):
    schema_version: Literal[1]
    archive_bytes: int = Field(ge=1)
    total_bytes: int = Field(ge=1)
    member_bytes: int = Field(ge=1)
    members: int = Field(ge=1)
    depth: int = Field(ge=1)
    ratio: int = Field(ge=1)
    seconds: int = Field(ge=1)


class EvidenceUploadReply(Reply):
    id: str
    offset: int = Field(ge=0)
    warning: bool
    chunk_bytes: int = Field(ge=1)
    expires: float
    limits: EvidenceImportLimits


class EvidenceChunkReply(Reply):
    offset: int = Field(ge=0)


class EvidenceReceivedReply(Reply):
    id: str
    filename: str
    size: int = Field(ge=1)
    sha256: str
    sensitive: bool
    expires: float
    state: Literal['received']


class BeforeFabric(Reply):
    change_id: str
    operation: str
    name: str


class HealthBeforeCandidate(Reply):
    input_source: Literal['upload', 'device', 'cli']
    id: str
    completed_at: str
    expires_at: str | None
    workers: int | None
    ssh_port: int | None
    hosts: list[str]
    profiles: list[str]
    before_prefix: Literal['none', 'teraterm-default', 'leading-bracket']
    assessment: Literal['PASS', 'WARN', 'FAIL', 'UNKNOWN', 'Fabric 別']
    artifacts_sha256: str
    change_id: str | None = None
    operation: str | None = None
    fabrics: dict[str, BeforeFabric] | None = None


class BeforeExclusion(Reply):
    code: Literal['INVENTORY_CHANGED', 'EXPIRED', 'UNAVAILABLE']
    count: int = Field(ge=1)
    message: str


class HealthBeforeCandidatesReply(Reply):
    items: list[HealthBeforeCandidate]
    exclusions: list[BeforeExclusion] = Field(default_factory=list)


class PublicReservation(Reply):
    work_active: bool = False
    lease_schema: int | None = None
    mutation_at: float | None = None
    protection: Literal['preflight', 'mutation_pending'] = 'preflight'
    generation: str = ''
    id: str
    mode: Literal['write', 'all']
    created_at: float
    expires_at: float
    last_activity: float
    version: int = Field(ge=1)
    released: bool
    active: bool
    busy: bool


class OwnReservation(PublicReservation):
    confirmation: str
    scope_changed: bool


class ReservationConflict(Reply):
    same_user: bool = False
    work_active: bool = False
    work_job_id: str | None = None
    work_change_id: str | None = None
    id: str
    active: bool
    busy: bool
    expires_at: float
    owner_name: str


class ChangeReservationPreviewReply(Reply):
    scope: str
    confirmation: str
    hostnames: list[str]
    count: int = Field(ge=0)
    conflicts: list[ReservationConflict]
    own: OwnReservation | None
