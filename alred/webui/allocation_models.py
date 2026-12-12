"""Explicit allocation request contracts, shared by API and OpenAPI."""
from pydantic import BaseModel, ConfigDict, Field, SecretStr


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AllocationRequest(Strict):
    vlan_pool_id: str | None = Field(default=None, max_length=128)
    device_group: str | None = Field(default=None, max_length=128)
    fabric_id: str = Field(min_length=1, max_length=128)
    vrf_id: str = Field(default="", max_length=128)
    count: int = Field(default=1, ge=0, le=8)
    ipv4_prefix: int | None = Field(default=None, ge=1, le=30)
    ipv6_prefix: int | None = Field(default=None, ge=1, le=126)
    new_l3vni: bool = False
    requested_l3vni: int | None = Field(default=None, ge=1, le=16777215)
    transit_vlan: int | None = Field(default=None, ge=1, le=4094)
    targets: list[str] = Field(min_length=1, max_length=1000)


class AllocationCandidateBody(Strict):
    scope_id: str = Field(min_length=1, max_length=128)
    request: AllocationRequest


class AllocationReserveBody(AllocationCandidateBody):
    expected_revision: int = Field(ge=0)
    candidate_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    reason: str = Field(min_length=1, max_length=500)


class AllocationReleaseBody(Strict):
    scope_id: str = Field(min_length=1, max_length=128)
    expected_revision: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=500)
    confirm_plan_cancel: bool = False
    confirm_verified_removal: bool = False
    cancel_restored_l2: bool = False
    cancel_restored_l3: bool = False


class ProtectionRequest(Strict):
    scope_id: str = Field(min_length=1, max_length=128)
    expected_revision: int = Field(ge=0)
    request_id: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=500)


class ProtectionTransfer(ProtectionRequest):
    confirmation_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


class ProtectionReconcile(ProtectionRequest):
    devices: list[str] = Field(min_length=1, max_length=1000)


class AllocationSettingsBody(Strict):
    scope_id: str = Field(min_length=1, max_length=128)
    fabric_id: str = Field(min_length=1, max_length=128)
    settings: dict
    expected_revision: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=500)
    current_password: SecretStr = Field(min_length=1, max_length=4096)


class AllocationAddressSpaceBody(Strict):
    scope_id: str = Field(min_length=1, max_length=128)
    space_id: str = Field(min_length=1, max_length=128)
    settings: dict
    expected_revision: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=500)
    current_password: SecretStr = Field(min_length=1, max_length=4096)


class AllocationStateReply(Strict):
    revision: int
    project_directory: str | None = None
    source_data: str
    pools: list[dict]
    reservations: list[dict]
    observed_segments: list[dict]
    coverage: dict
    can_manage: bool
    address_spaces: list[dict] = Field(default_factory=list)
    history: list[dict] = Field(default_factory=list)


class AllocationCandidateReply(BaseModel):
    model_config = ConfigDict(extra="allow")
    revision: int
    candidate_hash: str
    segments: list[dict]


class AllocationMutationReply(BaseModel):
    model_config = ConfigDict(extra="allow")
    revision: int
