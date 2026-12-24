"""Validate routing and capabilities independently of the wire protocol."""

import ipaddress
import json
import re
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator, PrivateAttr

from .ai_store import denied
from .config import dns_name

INPUT = 8192
OUTPUT = 1024
INPUT_MAX = 65536
LOCAL_OUTPUT = 32768
LOCAL_DEFAULT = 4096
MAXIMUM = INPUT + OUTPUT
LOCAL_TIMEOUT_MAX = 1800
CHAT_OUTPUT = dict(
    survey=2048,
    free=4096,
    help=4096,
    improve=8192,
    inspect=8192,
    investigate=16384,
    compare=16384,
)
LIGHT_CHAT = {"survey", "free", "help"}


def chat_options(server, model):
    return dict(
        output_max=model.output,
        defaults={key: min(value, model.output) for key, value in CHAT_OUTPUT.items()},
        auto_off=sorted(LIGHT_CHAT) if server.kind == "splash" else [],
        thinking=model.reasoning_effort,
        selectable=server.kind == "splash" and model.reasoning_effort == "default",
    )


def for_question(server, model, purpose, limit=None, thinking="auto"):
    output = min(model.output, CHAT_OUTPUT[purpose]) if limit is None else limit
    if type(output) is not int or not 1 <= output <= model.output:
        denied("AI_INVALID_INPUT", 422)
    effort = model.reasoning_effort
    if thinking != "auto" and (server.kind != "splash" or effort != "default"):
        denied("AI_INVALID_INPUT", 422)
    if server.kind == "splash" and (
        thinking == "off" or thinking == "auto" and purpose in LIGHT_CHAT
    ):
        effort = "none"
    return model.model_copy(update=dict(output=output, reasoning_effort=effort))


ID = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")]
Name = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,95}$")]
Proof = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Purpose = Literal["free", "help", "improve", "inspect", "investigate", "compare"]
Cap = Annotated[int, Field(ge=0, le=10**15)] | Literal["inherit"] | None


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Individual(Strict):
    daily: Cap = None
    monthly: Cap = None
    budget: Cap = None
    rpm: int | None = Field(default=None, ge=1, le=120)
    concurrent: int | None = Field(default=None, ge=1, le=4)


class Limits(Strict):
    health_level: int | None = Field(
        default=None, ge=0, le=4, exclude_if=lambda v: v is None
    )
    individual: dict[ID, Individual] = Field(default_factory=dict, max_length=100)

    def effective(self, key, user=None):
        common = getattr(
            self,
            ("user_" if user and key in ("daily", "monthly", "budget") else "") + key,
        )
        extra = getattr(self.individual.get(user), key, None)
        return min((n for n in (common, extra) if isinstance(n, int)), default=None)

    def check_users(self, db):
        if any(
            not db.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone()
            for uid in self.individual
        ):
            denied("AI_INVALID_INPUT", 422)

    daily: Cap = None
    monthly: Cap = None
    user_daily: Cap = None
    user_monthly: Cap = None
    budget: Cap = None
    user_budget: Cap = None
    rpm: int = Field(default=30, ge=1, le=120)
    concurrent: int = Field(default=2, ge=1, le=4)


class Audience(Strict):
    mode: Literal["all", "selected", "disabled", "inherit"] = "disabled"
    users: list[ID] = Field(default_factory=list, max_length=100)
    groups: list[ID] = Field(default_factory=list, max_length=100)
    projects: list[ID] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def check(self):
        if (self.mode == "selected") != bool(self.users or self.groups):
            raise ValueError("Empty or ambiguous audience")
        return self

    def allows(self, db, s):
        if self.mode == "disabled" or (
            self.projects and s.project not in self.projects
        ):
            return False
        if self.mode != "selected" or s.user in self.users:
            return True
        return any(
            group in self.groups and s.user in json.loads(members)
            for group, members in db.execute("SELECT id,members FROM ai_group")
        )


HTTP_NETWORKS = tuple(
    ipaddress.IPv4Network(net)
    for net in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "127.0.0.0/8",
    )
)


def http_destination(host, ip):
    try:
        address = ipaddress.IPv4Address(ip)
    except ipaddress.AddressValueError:
        return False
    return host == ip == str(address) and any(
        address in network for network in HTTP_NETWORKS
    )


def http_grant(model_id, provider_id, provider_revision, model_revision):
    return (
        f"http_standard:{model_id}:{provider_id}:{provider_revision}:{model_revision}"
    )


def cloud_grant(model_id, provider_id, provider_revision, model_revision):
    return (
        f"cloud_questions:{model_id}:{provider_id}:{provider_revision}:{model_revision}"
    )


OPENAI_HOST = "api.openai.com"


def public_ipv4(value: str, *, resolved: bool = False) -> bool:
    try:
        ip = ipaddress.IPv4Address(value)
    except ValueError:
        return False
    # Preserve the existing fixed-IP checks. DNS must also exclude special
    # assignments consistently across supported Python versions.
    if resolved and (ip.is_reserved or value.startswith(("192.0.0.", "192.88.99."))):
        return False
    return str(ip) == value and ip.is_global and not ip.is_multicast


class Route(Strict):
    label: str = Field(min_length=1, max_length=64)
    kind: Literal["ollama", "splash", "litellm", "openai"]
    deployment: Literal["local", "cloud"]
    api: Literal["chat_completions_v1", "responses_v1"]
    scheme: Literal["https", "http"] = "https"
    http_approved: bool = False
    http_usage: Literal["synthetic", "standard"] | None = None
    host: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]{0,251}$")
    ip: str | None = None
    port: int = Field(ge=1, le=65535)
    upstream: Name
    timezone: str
    audience: Audience
    limits: Limits
    # Attested policy for the entire path, including proxies and log sinks.
    retention: Literal["unknown", "none", "approved"] = "unknown"
    isolated: bool = False
    fixed_route: bool = False
    credential_kind: Literal["virtual", "bearer", "none"]
    max_timeout: int | None = Field(default=None, ge=1, le=LOCAL_TIMEOUT_MAX)
    allow_extension: bool = False

    @property
    def ceiling(self):
        return self.max_timeout or self.timeout

    timeout: int = Field(
        ge=1,
        le=LOCAL_TIMEOUT_MAX,
        default_factory=lambda data: 180 if data.get("deployment") == "local" else 90,
    )

    @model_validator(mode="before")
    @classmethod
    def normalize_base_url(cls, raw):
        if not isinstance(raw, dict) or "base_url" not in raw:
            return raw
        values = dict(raw)
        url = values.pop("base_url")
        match = isinstance(url, str) and re.fullmatch(
            r"(https?)://([a-z0-9.-]{1,252})(?::([1-9][0-9]{0,4}))?/v1/?", url
        )
        if not match:
            raise ValueError("Invalid Base URL")
        scheme, host, port = match.groups()
        address = dict(
            scheme=scheme,
            host=host,
            port=int(port or (443 if scheme == "https" else 80)),
        )
        if scheme == "http":
            address["ip"] = host
        for key, value in address.items():
            if values.setdefault(key, value) != value:
                raise ValueError("Conflicting address")
        return values

    @property
    def cloud(self):
        return self.deployment == "cloud"

    @property
    def standard_http(self):
        return self.scheme == "http" and self.http_usage == "standard"

    @property
    def responses(self):
        return self.api == "responses_v1"

    @model_validator(mode="after")
    def valid_route(self):
        if self.ceiling < self.timeout:
            raise ValueError("Timeout exceeds route maximum")
        if (
            not self.label.isprintable()
            or not self.label.strip()
            or self.label != self.label.strip()
        ):
            raise ValueError("Invalid label")
        if self.audience.mode == "inherit":
            raise ValueError("No parent audience")
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, OSError):
            raise ValueError("Unknown timezone") from None
        direct = self.kind == "openai"
        if not direct and self.ip is None:
            raise ValueError("Fixed IPv4 required")
        plain = self.scheme == "http"
        if plain:
            if "http_usage" not in self.model_fields_set:
                self.http_usage = "synthetic"
            if (
                not self.http_usage
                or not http_destination(self.host, self.ip)
                or self.cloud
                or not self.ready()
                or (self.standard_http and self.credential_kind == "none")
            ):
                raise ValueError("Expected isolated fixed local IP")
        elif (
            self.http_usage is not None
            or dns_name(self.host) != self.host
            or not any(c.isalpha() for c in self.host)
        ):
            raise ValueError("Invalid TLS hostname")
        if (
            self.http_approved != plain
            or (self.credential_kind == "none" and (self.cloud or not self.isolated))
            or self.responses != direct
            or (self.kind == "litellm") != (self.credential_kind == "virtual")
            or self.kind != "litellm"
            and self.cloud != direct
        ):
            raise ValueError("Invalid route")
        if direct:
            if (
                self.host != OPENAI_HOST
                or self.port != 443
                or (self.ip is not None and not public_ipv4(self.ip))
            ):
                raise ValueError("Invalid OpenAI address")
        elif (
            not plain
            and not (not self.cloud and self.ip == "127.0.0.1")
            and not any(
                ipaddress.IPv4Address(self.ip) in ipaddress.ip_network(net)
                for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
            )
        ):
            raise ValueError("Expected internal gateway")
        return self

    def ready(self):
        return (
            self.fixed_route
            and self.retention != "unknown"
            and (self.cloud or self.isolated)
        )


class Endpoint(Route):
    key_ref: ID | None = None
    verified: bool = False
    evidence: Proof | None = None
    checked_at: float | None = None
    revisions: dict[Name, Name] = Field(
        default_factory=dict, max_length=200, exclude_if=lambda v: not v
    )
    contexts: dict[Name, int] = Field(default_factory=dict, max_length=200)
    candidates: list[Name] = Field(default_factory=list, max_length=200)


class Prices(Strict):
    """Millionths of a dollar per million tokens."""

    input: int = Field(ge=1, le=10**14)
    output: int = Field(ge=1, le=10**14)
    cached: int | None = Field(default=None, ge=0, le=10**14)

    @model_validator(mode="after")
    def valid(self):
        if self.cached is not None and self.cached > self.input:
            raise ValueError("Cached price exceeds regular input")
        return self

    @property
    def flat_ceiling(self):
        return (max(self.input, self.output) + 999999) // 1000000

    def cost(self, inputs, outputs, cached=0):
        discount = 0 if self.cached is None else self.input - self.cached
        return (
            inputs * self.input + outputs * self.output - cached * discount + 999999
        ) // 1000000


class Capability(Strict):
    name: Name
    version: Name
    context: int = Field(ge=MAXIMUM, le=10**8)
    input_limit: int = Field(default=INPUT, ge=INPUT, le=INPUT_MAX)
    output: int = Field(default=OUTPUT, ge=1, le=LOCAL_OUTPUT)
    reasoning_effort: Literal[
        "default", "none", "low", "medium", "high", "xhigh", "max"
    ] = "default"
    tools: bool
    structured: bool
    free: bool = False
    purposes: list[Purpose] = Field(max_length=6)
    cloud_questions: bool = False
    prices: Prices | None = None
    rate: int = Field(default=0, ge=0, le=10**8)
    price_version: Name = "auto"
    audience: Audience
    limits: Limits

    @model_validator(mode="after")
    def valid_model(self):
        if self.prices:
            self.rate = self.prices.flat_ceiling
        questions = bool(set(self.purposes) & {"help", "free", "improve"})
        if (
            self.cloud_questions
            and (self.free or not questions)
            or not (self.free or self.cloud_questions)
            and questions
            or not self.tools
            and set(self.purposes) & {"inspect", "investigate", "compare"}
            or len(set(self.purposes)) != len(self.purposes)
        ):
            raise ValueError("Purpose not supported")
        return self

    def check(self, server):
        if (
            self.output < 1
            or self.context < self.maximum
            or self.cloud_questions
            and not server.cloud
            or self.reasoning_effort == "none"
            and server.kind != "splash"
            or self.reasoning_effort not in ("none", "default")
            and not server.responses
            or server.cloud != (self.rate > 0)
            or server.cloud
            and not self.purposes
            or (server.cloud or server.http_usage == "synthetic")
            and self.free
            or self.context > server.contexts.get(self.name, 10**8)
        ):
            denied("AI_MODEL_INVALID", 422)

    @property
    def maximum(self):
        return self.input_limit + self.output

    def cost(self, inputs, outputs, cached=0):
        return (
            self.prices.cost(inputs, outputs, cached)
            if self.prices
            else self.rate * (inputs + outputs)
        )

    @property
    def max_cost(self):
        return self.cost(self.input_limit, self.output)


def health_limits(db, server, model):
    system = Limits.model_validate_json(
        db.execute("SELECT limits FROM ai_control").fetchone()[0]
    )
    default = 0 if server.cloud else 1
    levels = {
        name: fallback if limits.health_level is None else limits.health_level
        for name, limits, fallback in (
            ("システム", system, 1),
            ("推論先", server.limits, default),
            ("モデル", model.limits, default),
        )
    }
    if server.http_usage == "synthetic":
        levels["合成試験専用"] = 0
    if not model.tools:
        levels["Tool 非対応"] = 0
    return levels


def health_cap(db, server, model):
    return min(health_limits(db, server, model).values())


def health_marker(mid, pid, parent_rev, model_rev, policy_rev, level):
    return f"health_v1:{mid}:{pid}:{parent_rev}:{model_rev}:{policy_rev}:{level}"


SANITIZED_MATERIALS = frozenset(
    {"sanitized_config", "related_config", "sanitized_show", "sanitized_logging"}
)


class Model(Capability):
    _sanitized_evidence: bool = PrivateAttr(default=False)
    _survey: bool = PrivateAttr(default=False)
    _diagnostics: bool = PrivateAttr(default=False)
    _health: int = PrivateAttr(default=0)
    _legacy_health: bool = PrivateAttr(default=True)

    def synthetic_only(self, subject, selection):
        if SANITIZED_MATERIALS.intersection(selection.get("materials", [])) and not self._sanitized_evidence:
            denied("AI_DISCLOSURE_DENIED", 422)
        if selection.get("materials") and not self._diagnostics:
            denied("AI_DISCLOSURE_DENIED", 422)
        level = selection.get("health_level")
        if level is None:
            return not self._legacy_health or self.restricted(subject)
        if level > self._health or level < 0:
            denied("AI_DISCLOSURE_DENIED", 422)
        return level == 0

    _cloud_authorized: bool = PrivateAttr(default=False)
    last_test: ID | None = None
    verified: bool = False
    evidence: Proof | None = None

    def restricted(self, s):
        return not self.free or "free" not in s.permits

    def allowed(self, s):
        return [
            p
            for p in self.purposes
            if p not in ("free", "improve", "help")
            or self._cloud_authorized
            or ("manual" in s.permits and not self.restricted(s))
        ]


def survey_marker(mid, pid, parent_rev, model_rev, policy_rev):
    return f"survey_v1:{mid}:{pid}:{parent_rev}:{model_rev}:{policy_rev}"


def survey_cap(server, model):
    return (
        not server.cloud
        and not server.responses
        and server.http_usage != "synthetic"
        and model.free
        and "inspect" in model.purposes
        and (model.structured or model.tools)
    )
