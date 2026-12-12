"""Admin server observations and upload acknowledgements are separate claims."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue


class Reply(BaseModel):
    model_config = ConfigDict(extra='forbid')


class ProjectChoiceReply(Reply):
    id: str
    name: str


class ClabServerReply(Reply):
    id: str
    revision: int = Field(ge=1)
    name: str
    transport: Literal['local', 'ssh']
    ssh_profile: str | None
    runtime_root: str
    docker_endpoint: str
    allowed_projects: list[str]
    enabled: bool


class ProbeCommandReply(Reply):
    exit_code: int | None
    status: Literal['SUCCESS', 'UNAVAILABLE', 'UNCONFIRMED', 'PARSE_UNSUPPORTED']


class DockerImageReply(Reply):
    repository: str
    tag: str
    image_id: str
    repo_digests: list[str]


class ClabProbeResultReply(Reply):
    schema_version: Literal[1]
    probe_version: Literal[1] | None = None
    server_id: str
    revision: int = Field(ge=1)
    state: Literal['CONFIRMED', 'INCOMPLETE']
    image_inventory_complete: bool
    images: list[DockerImageReply] | None = None
    runtime_ready: Literal[False]
    endpoint: str | None = None
    started_at: str | None = None
    completed_at: str | None = None
    commands: dict[Literal['containerlab_version', 'docker_version', 'docker_info', 'docker_images'], ProbeCommandReply] | None = None
    containerlab_version: str | None = None
    docker_client_version: str | None = None
    docker_server_version: str | None = None
    docker_api_version: str | None = None
    daemon_id: str | None = None
    os: str | None = None
    architecture: str | None = None
    untagged_rows: int | None = None
    error_code: str | None = None
    # Shared SSH descriptors are fixed nonsecret canonical JSON; do not
    # reinterpret them as request credentials or a new Web connection schema.
    ssh_server: dict[str, JsonValue] | None = None
    server_connection: dict[str, JsonValue] | None = None


class ClabProbeReply(Reply):
    id: int = Field(ge=1)
    revision: int = Field(ge=1)
    state: Literal['RUNNING', 'CONFIRMED', 'INCOMPLETE']
    result: ClabProbeResultReply | None


class ClabServerViewReply(Reply):
    server: ClabServerReply
    latest: ClabProbeReply | None
    last_success: ClabProbeReply | None
    environment_confirmed: bool
    runtime_ready: Literal[False]


class ClabServersReply(Reply):
    items: list[ClabServerViewReply]
    projects: list[ProjectChoiceReply]
    store_path: str
    probe_available: Literal[True]
    probe_transports: list[Literal['local', 'ssh']]


class ImageInspectionReply(Reply):
    schema_version: Literal[1]
    archive_sha256: str
    archive_bytes: int = Field(ge=0)
    content_bytes: int = Field(ge=0)
    members: int = Field(ge=0)
    verified: Literal[True]
    trusted_source: Literal[False]
    runtime_ready: Literal[False]
    format: Literal['docker-save-v1']
    repository: str
    tag: str
    reference: str
    image_config_digest: str
    platform: str
    layers: int = Field(ge=0)


class ImageArtifactReply(Reply):
    id: str
    revision: int = Field(ge=1)
    inspection: ImageInspectionReply
    allowed_projects: list[str]
    source_note: str
    actor: str
    registered_at: str


class ClabImagesReply(Reply):
    items: list[ImageArtifactReply]
    root: str
    store_path: str
    projects: list[ProjectChoiceReply]


class ImageUploadLimitsReply(Reply):
    archive_bytes: int = Field(ge=1)
    total_bytes: int = Field(ge=1)


class ImageUploadBeginReply(Reply):
    id: str
    offset: Literal[0]
    warning: bool
    chunk_bytes: int = Field(ge=1)
    expires: float
    limits: ImageUploadLimitsReply


class UploadChunkReply(Reply):
    offset: int = Field(ge=0)


class ImageUploadSealReply(Reply):
    id: str
    size: int = Field(ge=0)
    state: Literal['received']
    verified: Literal[False]
    expires: float
