"""Public, path-free recovery requests and allowlisted summaries."""

from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, SecretStr

ID = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Hash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Review(Input):
    source: Literal["upload", "stored"]
    source_id: ID
    passphrase: SecretStr
    verify_only: bool = False


class Confirm(Input):
    request_key: ID
    current_password: SecretStr
    reason: str = Field(min_length=1, max_length=500)
    confirmed: Literal[True]


class Restore(Confirm):
    review_id: ID
    passphrase: SecretStr


class Activate(Confirm):
    seal: Hash


class Summary(Input):
    profile: Literal["management", "management-config", "management-latest", "full"]
    version: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9.+-]{1,64}$")
    schema_id: int = Field(alias="schema")
    project_count: int
    snapshot_at: float = Field(ge=0, allow_inf_nan=False)
    files: int
    logical_bytes: int
    config_history: Literal["latest", "all"]
    operations: bool
    images: bool
    config_git: bool


class Record(Input):
    id: ID
    at: float
    kind: Literal["upload", "review", "restore", "activate"]
    status: Literal[
        "running",
        "uploaded",
        "verified",
        "finished",
        "prepared",
        "authorized",
        "expired",
        "failed",
        "unknown",
        "discarded",
        "consumed",
    ]
    actor: str
    source: Literal["upload", "stored"] | None = None
    source_id: ID | None = None
    restore_id: ID | None = None
    expires: float | None = None
    summary: Summary | None = None
    seal: Hash | None = None
    verify_only: bool = False
    message: str | None = None
    code: str | None = None
    reason: str | None = None
    config: str | None = None
    artifacts: dict[str, int] | None = None
    interrupted: int | None = None
    sessions: int | None = None
    size: int | None = None


class History(Input):
    current_version: str
    items: list[Record]
    upload_limit: int
    expansion_limit: int
    lifetime: int
    available: int
    directory: str
