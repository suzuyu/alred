"""Digest-bound, advisory 9000v compatibility records. Never grant execution."""

from datetime import date
import re

FEATURES = ("new_l3vni", "traditional_vlan_svi")
OFFICIAL = ("unknown", "supported", "limited", "unsupported")
MEASURED = ("unknown", "pass", "loss", "fail")
SCOPES = ("config", "ipv4", "ipv6", "dual")


def validate(data):
    if not isinstance(data, dict) or set(data) != {
        "version",
        "checked",
        "evidence",
        "scope",
        *FEATURES,
    }:
        raise ValueError
    if not all(
        isinstance(data[k], str) for k in ("version", "checked", "evidence", "scope")
    ):
        raise ValueError
    if (
        not re.fullmatch(r"[0-9]+\.[0-9]+[A-Za-z0-9.()_-]{0,26}", data["version"])
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,47}", data["evidence"])
        or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", data["checked"])
        or date.fromisoformat(data["checked"]) > date.today()
        or data["scope"] not in SCOPES
    ):
        raise ValueError
    for k in FEATURES:
        f = data[k]
        if (
            not isinstance(f, dict)
            or set(f) != {"official", "measured"}
            or f["official"] not in OFFICIAL
            or f["measured"] not in MEASURED
        ):
            raise ValueError
        if data["scope"] == "config" and f["measured"] == "loss":
            raise ValueError


def assessment(data, feature):
    row = data[feature]
    official, measured = row["official"], row["measured"]
    if re.match(r"10\.6(?:\D|$)", data["version"]) and official == "supported":
        return "conflict"
    if (official == "unsupported" and measured == "pass") or (
        official == "supported" and measured in ("fail", "loss")
    ):
        return "conflict"
    if official in ("limited", "unsupported") or measured in ("loss", "fail"):
        return "limited"
    if official == "supported" and measured == "pass":
        return "observed"
    return "unknown"


def identity(item):
    info = item["inspection"]
    return dict(
        artifact=item["id"],
        image_id=info["image_config_digest"],
        reference=info["reference"],
        kind="cisco_n9kv",
    )


def edit(db, settings, item, data):
    if data:
        validate(data)
    entries = settings.setdefault("profiles", {})
    old = entries.get(item["id"])
    if (old or {}).get("data", {}) == data:
        return
    revision = settings["revision"]
    record = dict(**identity(item), revision=revision, data=data)
    settings.setdefault("profile_revisions", {})[item["id"]] = revision
    if data:
        entries[item["id"]] = record
    else:
        entries.pop(item["id"], None)
    from .project import encoded

    db.execute(
        "INSERT INTO metadata VALUES (?,?)",
        ("lab-image-profile:" + str(revision), encoded(record)),
    )


def visible(settings, rows, scopes):
    result = {}
    for item, kind in rows:
        if kind != "cisco_n9kv" or not scopes.intersection(item["allowed_projects"]):
            continue
        key = identity(item)
        ref = key["reference"]
        record = settings.get("profiles", {}).get(item["id"])
        if ref in result:
            result[ref] = {"status": "ambiguous", "revision": settings["revision"]}
        elif record and all(record.get(k) == v for k, v in key.items()):
            data = record["data"]
            result[ref] = dict(
                **key,
                revision=record["revision"],
                status="recorded",
                **{k: v for k, v in data.items() if k != "evidence"},
                results={k: assessment(data, k) for k in FEATURES},
            )
        else:
            result[ref] = dict(
                **key,
                revision=settings.get("profile_revisions", {}).get(item["id"], 0),
                status="unknown",
            )
    return result


def stamp(db, project, ref):
    from .clab_image_defaults import lab_values
    from .project import digest, encoded

    value = lab_values(db, project, {"images": {}})["profiles"].get(ref)
    return digest(encoded(value))


def history(db, rows):
    """Admin-only. Avoid leaking retired images or evidence across artifacts."""
    import json

    keys = {item["id"]: identity(item) for item, kind in rows if kind == "cisco_n9kv"}
    result = {}
    for (raw,) in db.execute(
        "SELECT value FROM metadata WHERE key GLOB 'lab-image-profile:*' ORDER BY rowid DESC LIMIT 100"
    ):
        record = json.loads(raw)
        ident = record["artifact"]
        if ident in keys and all(record.get(k) == v for k, v in keys[ident].items()):
            result.setdefault(ident, []).append(
                dict(revision=record["revision"], data=record["data"] or None)
            )
    return result
