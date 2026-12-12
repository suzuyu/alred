"""EOS Config extension to the shared scanner; no changes to package catalogs."""

from dataclasses import replace
import re

from .secret_scan import scan_lines as shared_scan, SecretFinding, SecretScanLimitError
from .schema import canonical_sha256

VERSION = "eos-config-secrets-3"
RULES = tuple(
    (name, re.compile(pattern, re.I))
    for name, pattern in (
        (
            "EOS_SNMP_COMMUNITY",
            r"^\s*snmp-server\s+host\s+.*\bversion\s+(?:1|2c)\s+\S+",
        ),
        (
            "EOS_AUTHENTICATION_KEY",
            r"^\s*(?:ntp\s+authentication-key|ip\s+ospf\s+(?:authentication-key|message-digest-key))\s+\S+",
        ),
        (
            "EOS_AUTHENTICATION_KEY",
            r"^\s*(?:(?:isis|ospfv3)\s+)?authentication\s+key\s+\S+",
        ),
        ("EOS_MACSEC_KEY", r"^\s*key\s+\S+\s+(?:0|7)\s+\S+"),
    )
)
# A key size is configuration metadata, not key material. Match the entire line
# so an unknown suffix cannot hide a credential from the supplemental scan.
SAFE_KEY_SIZE = re.compile(r"\s*ssh\s+key\s+rsa\s+[0-9]+\s*", re.I)
UNKNOWN_SECRET = re.compile(
    r"(?:^\s*snmp-server\b.*\bcommunity\b|\b(?:key-string|authentication-key|private-key)\b|(?<![./])\bkey\s+(?!chain\s)\S+\s+\S+)",
    re.I,
)
CATALOG_SHA256 = canonical_sha256(
    dict(
        version=VERSION,
        rules=[(name, pattern.pattern) for name, pattern in RULES],
        safe_key_size=SAFE_KEY_SIZE.pattern,
        unknown_secret=UNKNOWN_SECRET.pattern,
    )
)


def scan_lines(
    lines,
    *,
    artifact_id,
    path,
    max_findings=None,
    diff_prefixes=False,
    rename_shared_rules=True,
):
    """Preserve shared context with bounded supplemental findings, not log buffering."""
    extra = {}

    def prepared():
        for number, original in enumerate(lines, 1):
            line = original
            if diff_prefixes:
                # Classification only: output and raw hashes retain diff markers.
                if line.startswith(("+", "-")) and not line.startswith(("+++", "---")):
                    line = line[1:]
                elif line.startswith(("< ", "> ")):
                    line = line[2:]
            if not line.strip().startswith(("!", "#")):
                rule = next(
                    (name for name, pattern in RULES if pattern.match(line)), None
                )
                if rule:
                    extra[number] = SecretFinding(
                        rule, "high", artifact_id, path, number
                    )
                elif not SAFE_KEY_SIZE.fullmatch(line) and UNKNOWN_SECRET.search(line):
                    extra[number] = SecretFinding(
                        "EOS_SECRET_CANDIDATE", "low", artifact_id, path, number
                    )
                if max_findings is not None and len(extra) > max_findings:
                    raise SecretScanLimitError("secret scan finding limit exceeded")
            yield (
                line + " EOF" if re.fullmatch(r"banner (?:login|motd)", line) else line
            )

    findings = shared_scan(
        prepared(),
        artifact_id=artifact_id,
        path=path,
        platform="nxos",
        content_type="running-config",
        max_findings=max_findings,
    )
    if rename_shared_rules:
        findings = [
            replace(f, rule_id=f.rule_id.replace("NXOS_", "EOS_")) for f in findings
        ]
    # Merge by ranges without allocating a set proportional to a multi-line key.
    ranges = sorted(
        (f.line, f.end_line or f.line) for f in findings if f.confidence == "high"
    )
    position = 0
    additions = []
    overridden = set()
    existing = {f.line for f in findings}
    for number, finding in sorted(extra.items()):
        while position < len(ranges) and ranges[position][1] < number:
            position += 1
        if (
            position < len(ranges)
            and ranges[position][0] <= number <= ranges[position][1]
        ):
            continue
        if finding.confidence == "high":
            overridden.add(number)
            additions.append(finding)
        elif number not in existing:
            additions.append(finding)
    result = sorted(
        [f for f in findings if f.line not in overridden] + additions,
        key=lambda f: (f.line, f.rule_id),
    )
    if max_findings is not None and len(result) > max_findings:
        raise SecretScanLimitError("secret scan finding limit exceeded")
    return result


def scan_text(content, *, artifact_id, path, **_kwargs):
    return scan_lines(content.splitlines(), artifact_id=artifact_id, path=path)
