"""Conservative running-config extraction and shared mode-specific projections."""

from dataclasses import dataclass
import hashlib
import re


NORMALIZER_VERSION = "nxos-config-body-2"


class ConfigBodyError(ValueError):
    code = "CONFIG_BODY_UNRECOGNIZED"


@dataclass(frozen=True)
class ConfigBody:
    body: bytes
    raw_sha256: str
    body_sha256: str
    normalizer_version: str = NORMALIZER_VERSION


def startup_body(output: str, hostname: str) -> bytes:
    """Extract NX-OS Startup from its own collector-isolated command envelope."""
    lines = output.splitlines(keepends=True)
    first = next((i for i, line in enumerate(lines) if line.startswith("version ")), None)
    if first is None or any(
        line.strip() and line.strip() != "!Command: show startup-config"
        and not line.startswith(("!Time: ", "!Startup config saved at: "))
        for line in lines[:first]
    ):
        raise ConfigBodyError("Startup Config のヘッダーと version 行を確認してください。")
    body = extract_nxos_config("".join(lines[first:]).encode(), hostname=hostname).body
    if re.findall(rb"(?m)^hostname (\S+)[ \t]*\r?$", body) != [hostname.encode()]:
        raise ConfigBodyError("Startup Config の hostname が一致しません。")
    return body


def extract_nxos_config(raw: bytes, *, hostname: str) -> ConfigBody:
    """Accept isolated show-running-config text; never redact configuration here.

    The source adapter must already bind this output to the running-config
    command. Multi-command transcripts and JSON must use their own parser first.
    Only leading known transport headers are removed, not body comments/banner.
    """
    try:
        text = raw.decode("utf-8", errors="strict")
    except (UnicodeError, AttributeError) as exc:
        raise ConfigBodyError(
            "Config は UTF-8 の text 出力を指定してください。"
        ) from exc
    if not hostname or "\n" in hostname or "\r" in hostname or "\x00" in text:
        raise ConfigBodyError("Config の形式または hostname が不正です。")
    lines = text.splitlines(keepends=True)
    position = 0
    for position, line in enumerate(lines):
        value = line.rstrip("\r\n")
        if not value.strip():
            continue
        if re.fullmatch(
            re.escape(hostname) + r"#\s*show (?:run|running-config)\s*", value
        ):
            continue
        if value in (
            "!Command: show running-config",
            "!No configuration change since last restart",
        ):
            continue
        if value.startswith(("!Time: ", "!Running configuration last done at: ")):
            continue
        break
    else:
        raise ConfigBodyError("Config 本文がありません。")
    # NX-OS running configuration begins with version; accepting arbitrary
    # first text would turn CLI errors or a transcript into saved Config.
    if not re.fullmatch(r"version \S+.*", lines[position].rstrip("\r\n")):
        raise ConfigBodyError("NX-OS Config の version 行を確認できません。")
    body_lines = lines[position:]
    # Collector-isolated output must not contain another command/prompt.
    # A banner can legitimately contain these strings, so track delimiter scope.
    delimiter = None
    for line in body_lines:
        value = line.rstrip("\r\n")
        if delimiter is not None:
            if delimiter in value:
                delimiter = None
            continue
        banner = re.match(r"^banner (?:motd|exec) (\S+)", value)
        if banner:
            delimiter = banner.group(1)
            continue
        if re.match(re.escape(hostname) + r"(?:\([^\r\n]*\))?[#>]", value):
            raise ConfigBodyError(
                "複数 command または末尾 prompt を含むため、Config の範囲を確認してください。"
            )
    if delimiter is not None:
        raise ConfigBodyError("banner の終端を確認できません。")
    body = "".join(body_lines).encode("utf-8")
    return ConfigBody(
        body, hashlib.sha256(raw).hexdigest(), hashlib.sha256(body).hexdigest()
    )


@dataclass(frozen=True)
class ConfigProjection:
    content: bytes
    mode: str
    raw_sha256: str
    body_sha256: str
    content_sha256: str
    finding_rule_ids: tuple[str, ...]
    normalizer_version: str
    scanner_version: str


def _project_config(
    raw: bytes, *, hostname: str, mode: str = "sanitized", platform: str = "nxos"
) -> ConfigProjection:
    """Prepare a mode-specific blob without publishing or making access decisions."""
    from .secret_scan import CATALOG_VERSION, ENGINE_VERSION, scan_text

    scanner_version = f"{ENGINE_VERSION}:{CATALOG_VERSION}"
    if platform == "eos":
        from .eos_config_secrets import scan_text, VERSION, CATALOG_SHA256

        scanner_version += f":{VERSION}:{CATALOG_SHA256}"

    if mode not in {"sanitized", "verbatim"}:
        raise ConfigBodyError(
            "Config 保存方式は sanitized または verbatim を指定してください。"
        )
    extracted = (extract_eos_config if platform == "eos" else extract_nxos_config)(
        raw, hostname=hostname
    )
    text = extracted.body.decode("utf-8")
    findings = scan_text(
        text,
        artifact_id="config",
        path="config",
        platform=platform,
        content_type="running-config",
    )
    if mode == "sanitized":
        # Preserve unrelated bytes, including line endings and trailing spaces.
        lines = text.splitlines(keepends=True)
        ranges = sorted(
            (f.line, f.end_line or f.line, f.rule_id)
            for f in findings
            if f.confidence == "high"
        )
        output = []
        consumed = 0
        for start, end, rule in ranges:
            if end <= consumed:
                continue
            output.extend(lines[consumed : max(consumed, start - 1)])
            ending = (
                "\r\n"
                if lines[end - 1].endswith("\r\n")
                else "\n"
                if lines[end - 1].endswith("\n")
                else ""
            )
            output.append("! REDACTED " + rule + ending)
            consumed = end
        output.extend(lines[consumed:])
        text = "".join(output)
        remaining = scan_text(
            text,
            artifact_id="config",
            path="config",
            platform=platform,
            content_type="running-config",
        )
        if remaining:
            raise ConfigBodyError(
                "秘密値の除去を確認できません。Config の保存を保留します。"
            )
    content = text.encode("utf-8")
    return ConfigProjection(
        content,
        mode,
        extracted.raw_sha256,
        extracted.body_sha256,
        hashlib.sha256(content).hexdigest(),
        tuple(sorted({f.rule_id for f in findings})),
        extracted.normalizer_version,
        scanner_version,
    )


def extract_eos_config(raw: bytes, *, hostname: str) -> ConfigBody:
    """Extract an isolated EOS show running-config, without rewriting its body."""
    try:
        text = raw.decode("utf-8", errors="strict")
    except (UnicodeError, AttributeError) as exc:
        raise ConfigBodyError(
            "Config は UTF-8 の text 出力を指定してください。"
        ) from exc
    if not hostname or any(c in hostname for c in "\r\n\x00") or "\x00" in text:
        raise ConfigBodyError("Config の形式または hostname が不正です。")
    lines = text.splitlines(keepends=True)
    position = 0
    while position < len(lines) and not lines[position].strip():
        position += 1
    if position < len(lines) and re.fullmatch(
        re.escape(hostname) + r"#\s*show (?:run|running-config)\s*",
        lines[position].rstrip("\r\n"),
    ):
        position += 1
        while position < len(lines) and not lines[position].strip():
            position += 1
    if (
        position >= len(lines)
        or lines[position].rstrip("\r\n") != "! Command: show running-config"
    ):
        raise ConfigBodyError("EOS Config の Command ヘッダーを確認できません。")
    body_lines = lines[position + 1 :]
    delimiter = None
    hostnames = []
    ended = False
    for line in body_lines:
        value = line.rstrip("\r\n")
        if delimiter is not None:
            if value.strip() == delimiter:
                delimiter = None
            continue
        if ended and value.strip():
            raise ConfigBodyError("EOS Config の end より後に別の出力があります。")
        banner = re.fullmatch(r"banner (?:login|motd)(?: (\S+))?", value)
        if banner or value.strip() == "comment":
            delimiter = (banner.group(1) or "EOF") if banner else "EOF"
            continue
        if re.match(
            r"^\S+(?:\([^\r\n]*\))?[#>]", value
        ) or value.startswith(("! Command:", "% ", "### COMMAND:")):
            raise ConfigBodyError(
                "EOS Config に別 command・prompt・エラー出力が含まれています。"
            )
        if value.startswith("hostname "):
            hostnames.append(value.removeprefix("hostname ").strip())
        if value == "end":
            ended = True
    if delimiter is not None:
        raise ConfigBodyError("EOS Config の banner／comment の終端を確認できません。")
    if hostnames != [hostname]:
        raise ConfigBodyError(
            "EOS Config の hostname が対象機器と一致しないか、一意に確認できません。"
        )
    if not ended:
        raise ConfigBodyError(
            "EOS Config の末尾 end を確認できません。収集の完了を確認してください。"
        )
    body = "".join(body_lines).encode("utf-8")
    return ConfigBody(
        body,
        hashlib.sha256(raw).hexdigest(),
        hashlib.sha256(body).hexdigest(),
        "eos-config-body-1",
    )


def project_config(
    raw: bytes, *, hostname: str, mode: str = "sanitized"
) -> ConfigProjection:
    """Dispatch by immutable collector-output headers, including legacy records."""
    prefix = raw.lstrip().splitlines()
    if prefix and re.fullmatch(
        re.escape(hostname.encode()) + rb"#\s*show (?:run|running-config)\s*", prefix[0]
    ):
        prefix = prefix[1:]
        while prefix and not prefix[0].strip():
            prefix = prefix[1:]
    # Format selection only. Each extractor independently validates all boundaries.
    eos = bool(prefix and prefix[0] == b"! Command: show running-config")
    return _project_config(
        raw, hostname=hostname, mode=mode, platform="eos" if eos else "nxos"
    )


def project_nxos_config(
    raw: bytes, *, hostname: str, mode: str = "sanitized"
) -> ConfigProjection:
    """Compatibility wrapper retaining the strict NX-OS-only contract."""
    return _project_config(raw, hostname=hostname, mode=mode)
