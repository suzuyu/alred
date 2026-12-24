"""Bounded server-only matching and civil-time boundaries for manual previews."""

from datetime import UTC, date, datetime, time, timedelta
import re
from typing import Annotated, Literal
import unicodedata
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from pydantic_core import SchemaError

from ..report_export import safe_cell
from ..secret_scan import is_secret_bearing_line
from .config import WebUIError


def invalid(message):
    raise WebUIError("WEBUI_CHECK_EXCEPTION_INPUT", message, 422)


def limit():
    raise WebUIError(
        "WEBUI_CHECK_EXCEPTION_LIMIT",
        "試算上限を超えました。小さい範囲の保存結果を選んでください。",
        422,
    )


def stale():
    raise WebUIError(
        "WEBUI_CHECK_EXCEPTION_STALE",
        "資料・条件・有効期限を確認できません。元の結果を開き直して再試算してください。",
        409,
    )


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


Text = Annotated[str, Field(max_length=2048)]
Ref = Annotated[str, Field(min_length=1, max_length=256, pattern=r"^[!-~]+$")]
Name = Annotated[str, Field(min_length=1, max_length=256)]
FOLD = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


class Pattern(Model):
    term: Text
    mode: Literal["exact", "contains", "prefix", "suffix", "regex"] = "exact"
    ignore_case: bool = False

    def matcher(self):
        term = self.term
        if not term.strip():
            invalid("詳細に空白以外の文字を入力してください。")
        if self.mode != "regex":

            def fold(s):
                return s.translate(FOLD) if self.ignore_case else s

            def literal(example):
                s, needle = fold(example), fold(term)
                if self.mode == "exact":
                    pos = 0 if s == needle else -1
                elif self.mode == "prefix":
                    pos = 0 if s.startswith(needle) else -1
                elif self.mode == "suffix":
                    pos = len(s) - len(needle) if s.endswith(needle) else -1
                else:
                    pos = s.find(needle)
                return (pos, pos + len(needle)) if pos >= 0 else None

            return literal
        # Bound repetition expansion as well as source length. No user Python regex.
        if (
            len(term) > 128
            or "(?" in term
            or any(t in term for t in ("^", "$", r"\b", r"\B", r"\A", r"\z"))
        ):
            invalid(
                "正規表現は 128 文字以内で、アンカー・先読み・式内フラグを除いてください。"
            )

        def compile_rust(source):
            return TypeAdapter(
                Annotated[str, Field(pattern=source)],
                config=ConfigDict(regex_engine="rust-regex"),
            )

        try:
            compile_rust(term)
            compiled = compile_rust(
                r"\A(" + ("?i:" if self.ignore_case else "") + term + r")\z"
            )
        except SchemaError:
            invalid(
                "正規表現の構文・繰り返し上限を確認してください。後方参照は使えません。"
            )

        def regex(example):
            try:
                compiled.validate_python(example, strict=True)
            except ValidationError:
                return None
            return (0, len(example))

        return regex


class Examples(Pattern):
    scope_id: Name
    examples: list[Text] = Field(min_length=1, max_length=100)


def broad(pattern, match):
    return pattern.mode == "regex" and (
        match("") is not None
        or all(match(v) is not None for v in ("a", "2", "異常", " ", "a b", "-"))
    )


class ExampleReply(Model):
    broad: bool
    version: int
    ranges: list[tuple[int, int] | None]


class Condition(Pattern):
    profile: Name
    check_id: Name
    result: Literal["FAIL", "WARN", "both"]

    def validate_visible(self):
        # Report serialization strips trailing whitespace. Only compensate for
        # that formatting when checking visibility, never when matching or signing.
        for label, value, expected in (
            ("Profile", self.profile, self.profile),
            ("チェック", self.check_id, self.check_id),
            ("詳細", self.term, self.term.rstrip(" \t\n\u3000")),
        ):
            if (
                safe_cell(value) != expected
                or "! REDACTED " in value
                or "[機密情報の可能性があるため非表示]" in value
            ):
                invalid(
                    f"{label} に秘密値や非表示の文字列を含めずに再試算してください。"
                )


def instant(local, zone):
    if local.tzinfo is not None:
        raise ValueError
    variants = {local.replace(tzinfo=zone, fold=f).astimezone(UTC) for f in (0, 1)}
    if len(variants) != 1:
        raise ValueError
    stamp = variants.pop()
    if stamp.astimezone(zone).replace(tzinfo=None) != local:
        raise ValueError
    return stamp


class Boundaries(Model):
    start: datetime
    end: datetime | None
    review: date | None
    review_due: bool
    state: Literal["scheduled", "active", "expired"]


def civil(value):
    if not value or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?", value):
        raise ValueError
    return datetime.fromisoformat(value)


class Period(Model):
    zone: str = Field(min_length=1, max_length=80)
    start: str | None = Field(default=None, max_length=19)
    kind: Literal["days", "date", "datetime", "unlimited"]
    end: int | str | None = None
    review: str | None = Field(default=None, max_length=10)

    def boundaries(self, now):
        try:
            zone = ZoneInfo(self.zone)
            start = now if self.start is None else instant(civil(self.start), zone)
            local = start.astimezone(zone).replace(tzinfo=None)
            if self.kind == "days" and type(self.end) is int and 1 <= self.end <= 3650:
                end = instant(local + timedelta(days=self.end), zone)
            elif self.kind == "date" and isinstance(self.end, str):
                last = date.fromisoformat(self.end)
                end = instant(datetime.combine(last + timedelta(days=1), time()), zone)
            elif self.kind == "datetime" and isinstance(self.end, str):
                end = instant(civil(self.end), zone)
            elif self.kind == "unlimited" and self.end is None:
                end = None
            else:
                raise ValueError
            if end and end <= start:
                raise ValueError
            review = (
                date.fromisoformat(self.review) if self.review is not None else None
            )
            if review and (
                review < local.date()
                or (end and instant(datetime.combine(review, time()), zone) >= end)
            ):
                raise ValueError
            return Boundaries(
                start=start,
                end=end,
                review=review,
                review_due=bool(
                    review and now >= start and review <= now.astimezone(zone).date()
                ),
                state="scheduled"
                if now < start
                else "expired"
                if end and now >= end
                else "active",
            )
        except (ValueError, OverflowError, ZoneInfoNotFoundError, OSError):
            invalid(
                "期間の地域・日数・開始と終了・見直し日を確認してください。夏時間で曖昧な日時は使えません。"
            )


class Baseline(Model):
    ident: Ref
    artifact: Ref
    generation: Ref


def validate_reason(reason: str, ticket: str = ""):
    if not reason.strip() or any(
        any(
            unicodedata.category(c).startswith("C") or c in "\u2028\u2029"
            for c in value
        )
        or is_secret_bearing_line(value)
        or re.search(
            r"(?i)\b(?:bearer\s+\S+|sk-[a-z0-9_-]{12,}|(?:password|token|api[_ -]?key|secret)\s*[:=]\s*\S+)",
            value,
        )
        for value in (reason, ticket)
    ):
        invalid(
            "理由は必須です。理由とチケット番号から制御文字や秘密値を除いてください。"
        )


class Draft(Model):
    on_change: Literal["hold", "warn", "continue"] = "hold"
    baseline: Baseline | None = None
    devices: list[Name] = Field(min_length=1, max_length=1000)
    condition: Condition
    reason: str = Field(min_length=1, max_length=150)
    ticket: str = Field(default="", max_length=80)
    period: Period

    def validate_text(self):
        validate_reason(self.reason, self.ticket)
        self.condition.validate_visible()
        if len(set(self.devices)) != len(self.devices):
            invalid("対象機器の重複を解消してください。")


class Preview(Model):
    scope_id: Name
    generation: Ref
    source: Ref | None = None
    row_ref: Ref | None = None
    row_refs: list[Ref] = Field(default_factory=list, max_length=1000)
    events: list[Ref] = Field(default_factory=list, max_length=1000)
    draft: Draft | None = None
    cursor: Ref | None = None
    query: str = Field(default="", max_length=100)
    focus: Literal[
        "all", "hits", "candidate", "held", "remaining", "changed", "first", "unknown"
    ] = "all"
