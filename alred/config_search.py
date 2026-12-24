"""Literal line search in sanitized Config projections. No state inference."""

from dataclasses import dataclass
from typing import Literal

from .config_body import ConfigBodyError, ConfigProjection

VERSION = "config-lines-1"
MatchMode = Literal["command", "prefix", "contains", "exact"]


@dataclass(frozen=True)
class ConfigSearch:
    term: str
    mode: MatchMode = "command"
    case_sensitive: bool = False

    def __post_init__(self):
        if (
            not self.term.strip()
            or len(self.term) > 256
            or not self.term.isprintable()
            or self.mode not in ("command", "prefix", "contains", "exact")
        ):
            raise ValueError("検索条件を確認してください。")
        object.__setattr__(self, "term", self.normalize(self.term))

    def normalize(self, value: str) -> str:
        text = " ".join(value.split())
        return text if self.case_sensitive else text.casefold()

    def matches(self, line: str, modifier: bool) -> bool:
        text = self.normalize(line)
        if self.mode == "contains":
            return self.term in text
        if self.mode == "prefix":
            return text.startswith(self.term)
        if self.mode == "exact":
            return text == self.term
        if modifier and self.term.partition(" ")[0].lower() not in ("no", "default"):
            text = text.partition(" ")[2]
        return text == self.term or text.startswith(self.term + " ")


def config_lines(config: ConfigProjection, *, hostname: str):
    """Yield commands with positions. Consume to exhaustion to verify identity."""
    if config.mode != "sanitized":
        raise ConfigBodyError("秘密値を除去した Config が必要です。")
    eos = config.normalizer_version == "eos-config-body-1"
    delimiter = None
    hosts = []
    for number, raw in enumerate(config.content.decode().splitlines(), 1):
        line = raw.strip()
        if delimiter is not None:
            ended = line == delimiter if eos else delimiter in raw
            if ended:
                delimiter = None
            continue
        words = line.split(maxsplit=3)
        if line.startswith(("% ", "--More--", "### COMMAND:")):
            raise ConfigBodyError("不完全な Config です。")
        if not words or line.startswith(("!", "#")):
            continue
        if words[0] == "hostname":
            hosts.append(line.removeprefix("hostname").strip())
        if words[0].lower() == "banner":
            if len(words) == 3:
                delimiter = words[2]
            elif len(words) == 2 and eos:
                delimiter = "EOF"
            else:
                raise ConfigBodyError("banner の範囲が不明です。")
            continue
        if eos and line == "comment":
            delimiter = "EOF"
            continue
        modified = words[0].lower() in {"no", "default"}
        yield number, raw, modified
    if delimiter is not None:
        raise ConfigBodyError("banner の終端が不明です。")
    if hosts != [hostname]:
        raise ConfigBodyError("Config の hostname を一意に確認できません。")


def search_lines(
    config: ConfigProjection, *, hostname: str, query: ConfigSearch
) -> dict:
    """Return counts and 1-based evidence positions in the displayed projection."""
    positive = modifier = 0
    first_positive = first_modifier = None
    for number, line, modified in config_lines(config, hostname=hostname):
        if not query.matches(line, modified):
            continue
        if modified:
            modifier += 1
            first_modifier = first_modifier or number
        else:
            positive += 1
            first_positive = first_positive or number
    return dict(
        status="configured"
        if positive
        else "modifier_only"
        if modifier
        else "no_match",
        positive=positive,
        modifier=modifier,
        first_positive=first_positive,
        first_modifier=first_modifier,
    )
