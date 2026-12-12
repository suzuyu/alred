"""Versioned automatic WARN gates; settings never alter health results."""

from .collection_catalog import encoded, sha
from .health.profile import _load_profile

SCHEMA_VERSION = 1
# Start narrowly: NTP warnings may continue only with identical acquired state.
CHECKS = {"ntp_health": "ntp"}
PHASES = {"before", "after"}


def choices():
    result = []
    for profile in ("network-baseline-nxos", "network-baseline-eos"):
        doc, _, _, digest = _load_profile(profile)
        for check in doc["spec"]["checks"]:
            if check["id"] in CHECKS:
                result.append(
                    dict(
                        id=f"{profile}:{check['id']}",
                        profile=profile,
                        profile_version=doc["metadata"]["version"],
                        profile_sha256=digest,
                        check_id=check["id"],
                        condition="unchanged",
                        phases=sorted(PHASES),
                    )
                )
    return result


def normalize(rules):
    known = {r["id"]: r for r in choices()}
    if not isinstance(rules, list) or len(rules) > 50:
        raise ValueError("WARN 許可項目の形式を確認してください。")
    result = []
    for r in rules:
        if not isinstance(r, dict) or set(r) != {"id", "phase", "roles", "reason"}:
            raise ValueError("WARN 許可項目は ID・工程・role・理由を指定してください。")
        if (
            r["id"] not in known
            or r["phase"] not in PHASES
            or not isinstance(r["roles"], list)
            or not r["roles"]
            or any(
                x
                not in {
                    "leaf",
                    "spine",
                    "super-spine",
                    "border-gateway",
                    "route-server",
                    "network-function",
                }
                for x in r["roles"]
            )
        ):
            raise ValueError("対応済みの確認項目・工程・role を選択してください。")
        if (
            not isinstance(r["reason"], str)
            or not r["reason"].strip()
            or len(r["reason"]) > 500
        ):
            raise ValueError("WARN 許可の理由を入力してください。")
        result.append(
            dict(
                known[r["id"]],
                phase=r["phase"],
                roles=sorted(set(r["roles"])),
                reason=r["reason"].strip(),
            )
        )
    if len({(r["id"], r["phase"]) for r in result}) != len(result):
        raise ValueError("WARN 許可項目が重複しています。")
    return sorted(result, key=lambda r: (r["id"], r["phase"]))


def revision(value):
    return sha(encoded(value))


def warn_allowed(
    check, *, phase, role, approved, current, before_host, after_host, profiles
):
    """Absent/stale evidence or stricter current policy always stops."""
    if check.get("result") != "WARN" or check.get("classification") in {
        "collection_error",
        "unknown",
    }:
        return False
    current_hashes = {revision(r) for r in current}
    for r in approved:
        if (
            revision(r) not in current_hashes
            or r["phase"] != phase
            or role not in r["roles"]
            or r["check_id"] != check.get("check_id")
            or profiles.get(r["profile"]) != r["profile_sha256"]
        ):
            continue
        key = CHECKS.get(r["check_id"])
        old, new = (
            before_host.get("common", {}).get(key),
            after_host.get("common", {}).get(key),
        )
        if (
            isinstance(old, dict)
            and old
            and old == new
            and not any(v is None for v in old.values())
        ):
            return True
    return False
