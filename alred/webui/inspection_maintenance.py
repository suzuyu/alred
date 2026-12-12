"""Inventory-owned planned outages for Web inspections and Overlay work."""

from datetime import datetime, timezone
import json
import secrets

from .collection_catalog import saved_configs
from .config import WebUIError
from .role_policy import permits
from .iam import roles_for
from ..health.maintenance import bindings
from ..project import digest, encoded


def now():
    return datetime.now(timezone.utc).isoformat()


def history(db, project):
    row = db.execute(
        "SELECT value FROM metadata WHERE key=?", ("inspection-maintenance:" + project,)
    ).fetchone()
    return json.loads(row[0]) if row else []


def effective(records, generation, targets, stamp, reviews=None):
    # A newer inventory may rename a device. Keep its collection paused by stable
    # identity, but require fresh topology evidence before discounting its peers.
    names = {device: host for host, device in targets.items() if device}
    windows, skipped = [], set()
    for record in records:
        if (
            record.get("ended_at")
            or stamp < record["start"]
            or (record["end"] is not None and record["end"] <= stamp)
        ):
            continue
        host = names.get(record["device_id"])
        links = []
        if record["generation"] == generation:
            links = [link for link in record["links"] if link["host"] in targets]
        else:
            review = (reviews or {}).get(record["id"])
            if (review and review["generation"] == generation
                    and review["record_hash"] == digest(encoded(record))):
                for link in record["links"]:
                    signature = review["signatures"].get(link["host"], {}).get(link["peer"])
                    if signature and link["host"] in targets:
                        links.append(dict(link, session_hash=signature))
        if host:
            skipped.add(host)
        if host or links:
            windows.append(
                dict(
                    id=record["id"],
                    start=record["start"],
                    end=record["end"],
                    links=links,
                    skipped_host=host,
                )
            )
    return dict(windows=windows, skipped=sorted(skipped))


def target_ids(state, hosts):
    identities = (
        (state.get("plan") or {}).get("device_registry", {}).get("bindings", {})
    )
    return {host: identities.get(host) for host in hosts}


def vpc_members(rows, configs, stopped):
    from ..allocation_vpc import groups, keepalive
    from ..health.overlay import parse_evpn_control_plane_running_config

    fabrics = next((r["fabric_ids"] for r in rows if r["hostname"] == stopped), [])
    peers = set()
    for fabric in fabrics:
        records = {}
        for row in rows:
            host = row["hostname"]
            if fabric in row["fabric_ids"] and host in configs:
                text = configs[host]
                records[host] = dict(
                    domain=parse_evpn_control_plane_running_config(text)["vpc_domain"],
                    keepalive=keepalive(text),
                )
        for domain, members in groups(records).items():
            if not domain.endswith(":unresolved") and stopped in members:
                peers.update(members)
    return peers - {stopped}


def overlay_limits(inventory, db, payload):
    """Resolve only affected configuration targets, using published device IDs."""
    records = history(db, payload["project"])
    if not records:
        return {}
    state = None
    targets = payload.get("maintenance_target_ids")
    if targets is None or any("vpc_device_ids" not in r for r in records):
        _, service = inventory.registered(db, payload["project"])
        state = service.inspect()
    if targets is None:
        targets = target_ids(state, [row["hostname"] for row in payload["rows"]])
    stamp = now()
    limits = {}
    legacy_configs = None
    for record in records:
        if record["start"] > stamp:
            continue
        end = record.get("ended_at") or record["end"]
        if end and end <= record["start"]:  # cancelled before the start
            continue
        peers = record.get("vpc_device_ids")
        if peers is None:
            bindings = state["plan"]["device_registry"]["bindings"]
            stopped = next(
                (
                    host
                    for host, device in bindings.items()
                    if device == record["device_id"]
                ),
                None,
            )
            if legacy_configs is None:
                legacy_configs, _ = saved_configs(service, state["rows"], {})
            names = vpc_members(state["rows"], legacy_configs, stopped)
            peers = target_ids(state, names).values()
        ids = {record["device_id"], *peers}
        for host, device_id in targets.items():
            if not device_id or device_id not in ids:
                continue
            item = limits.setdefault(
                host, dict(active=False, restricted=False, ended=None)
            )
            if end is None or end > stamp:
                item["active"] = True
                item["restricted"] |= "fabric_overlay" in record.get("blocked_work", [])
            elif not item["ended"] or item["ended"] < end:
                item["ended"] = end
    return limits


def overlay_messages(limits, payload):
    active = sorted(h for h, v in limits.items() if v["active"])
    restricted = sorted(h for h, v in limits.items() if v["restricted"])
    # Older plans can contain both L2/L3 and route-leak changes under the same
    # route planning fence. Only an explicitly classified plan is exempt.
    route_only = payload.get("route_only") is True
    planning = (
        (
            "計画停止の方針により Fabric Overlay の計画・承認は禁止されています（対象機器または vPC ペア）："
            + "、".join(restricted)
        )
        if restricted and not route_only
        else ""
    )
    applying = (
        (
            "計画停止中の対象機器または vPC ペアがあります。投入は復旧後の Before 確認まで保留します："
            + "、".join(active)
        )
        if active
        else ""
    )
    return planning, applying


def require_overlay(inventory, db, payload, *, apply=False, workspace=None):
    limits = overlay_limits(inventory, db, payload)
    planning, applying = overlay_messages(limits, payload)
    message = applying if apply else planning
    if message:
        raise WebUIError("WEBUI_OVERLAY_MAINTENANCE", message, 409)
    if apply and workspace:
        message = before_recovery_notice(limits, workspace)
        if message:
            raise WebUIError("WEBUI_OVERLAY_MAINTENANCE", message, 409)
    return applying


def before_recovery_notice(limits, workspace):
    ended = {h: v["ended"] for h, v in limits.items() if v["ended"]}
    if not ended:
        return ""
    path = workspace.operation_root / "health/before/snapshot.json"
    try:
        snapshot = json.loads(path.read_bytes())
    except (FileNotFoundError, json.JSONDecodeError, UnicodeError):
        snapshot = {}
    hosts = snapshot.get("hosts") if isinstance(snapshot, dict) else None
    for host, end in ended.items():
        source = hosts
        for field in (host, "sources", "running_config"):
            source = source.get(field) if isinstance(source, dict) else None
        try:
            stamp = (
                datetime.fromisoformat(source.get("collected_at"))
                if isinstance(source, dict)
                else None
            )
        except (TypeError, ValueError):
            stamp = None
        if (
            stamp is None
            or stamp.tzinfo is None
            or source.get("status") != "success"
            or source.get("parse_status") != "parsed"
            or stamp <= datetime.fromisoformat(end)
        ):
            return host + "：停止終了後に Before を再取得して再計画してください。"
    return ""


def schedule(start, end):
    def utc(value):
        date = datetime.fromisoformat(value)
        if date.tzinfo is None:
            raise ValueError()
        return date.astimezone(timezone.utc).isoformat()

    try:
        start = utc(start)
        end = utc(end) if end is not None else None
    except (OverflowError, ValueError):
        raise WebUIError(
            "WEBUI_INPUT_INVALID",
            "開始・終了日時にタイムゾーンを指定してください。",
            422,
        )
    if end is not None and (start >= end or end <= now()):
        raise WebUIError(
            "WEBUI_INPUT_INVALID",
            "終了は開始より後の、将来の日時を指定してください。",
            422,
        )
    return start, end


def listing(inventory, token, project):
    with inventory.store.transaction() as db:
        actor = inventory.jobs.access(db, token)
        _, _, _, scope, _, owner = inventory.iam._scope(db, actor, project)
        if not owner or scope["id"] != project:
            raise WebUIError("WEBUI_IAM_FORBIDDEN", "Project オーナーが必要です。", 403)
        return [
            {k: v for k, v in r.items() if k not in {"links", "vpc_device_ids"}}
            | {"peer_count": len(r["links"])}
            for r in reversed(history(db, project))
        ]


def mutate(inventory, token, project, body, ip, window_id=None):
    def authorize(db, actor):
        scopes, grants, _, scope, _, owner = inventory.iam._scope(
            db, actor, project, write=True
        )
        if (
            scope["id"] != project
            or not owner
            or not permits(
                db, project, roles_for(scopes, grants, project), "inventory_write"
            )
        ):
            raise WebUIError(
                "WEBUI_IAM_FORBIDDEN", "Project オーナーの台帳変更権限が必要です。", 403
            )
        _, service = inventory.registered(db, project)
        return service

    if window_id is None:
        start, end = schedule(body.start, body.end)
        with inventory.store.transaction() as db:
            service = authorize(db, inventory.jobs.access(db, token))
        state = service.inspect()
        registry = (
            (state.get("plan") or {}).get("device_registry", {}).get("bindings", {})
        )
        if (
            state["pending"]
            or state["current"] != body.generation
            or body.host not in registry
        ):
            raise WebUIError(
                "WEBUI_CONFLICT", "公開台帳の機器を再選択してください。", 409
            )
        rows = [r for r in state["rows"] if r["device_type"] == "nxos"]
        configs, sources = saved_configs(service, rows, {})
        links = bindings(configs, body.host)
        peer_hosts = vpc_members(rows, configs, body.host)
        evidence = {
            h: sources[h]["sha256"]
            for h in {body.host} | peer_hosts | {link["host"] for link in links}
            if h in sources
        }

    def update(db, actor):
        service = authorize(db, actor)
        records = history(db, project)
        stamp = now()
        if window_id is None:
            with service.locked(readonly=True) as project_db:
                inventory.require_identity(
                    db, project, {"project": service.meta(project_db)}
                )
                current = project_db.execute(
                    "SELECT current,pending FROM state WHERE id=1"
                ).fetchone()
            if (
                current["current"] != body.generation
                or current["pending"]
                or (end is not None and end <= stamp)
            ):
                raise WebUIError(
                    "WEBUI_CONFLICT", "期間と公開台帳の世代を再確認してください。", 409
                )
            if any(
                r["device_id"] == registry[body.host]
                and r["generation"] == body.generation
                and not r.get("ended_at")
                and (r["end"] is None or start < r["end"])
                and (end is None or r["start"] < end)
                for r in records
            ):
                raise WebUIError(
                    "WEBUI_CONFLICT", "この機器の停止期間が重複しています。", 409
                )
            record = dict(
                id=secrets.token_hex(16),
                device_id=registry[body.host],
                host=body.host,
                generation=body.generation,
                start=start,
                end=end,
                reason=body.reason.strip(),
                actor=actor["username"],
                links=links,
                blocked_work=body.blocked_work,
                vpc_device_ids=sorted(registry[h] for h in peer_hosts),
                evidence=evidence,
            )
            records.append(record)
        else:
            record = next((r for r in records if r["id"] == window_id), None)
            if (
                not record
                or record.get("ended_at")
                or (record["end"] is not None and record["end"] <= stamp)
            ):
                raise WebUIError(
                    "WEBUI_CONFLICT",
                    "この計画停止は終了済み、または見つかりません。",
                    409,
                )
            record.update(
                ended_at=stamp,
                ended_by=actor["username"],
                end_reason=body.reason.strip(),
            )
        db.execute(
            "INSERT OR REPLACE INTO metadata(key,value) VALUES (?,?)",
            ("inspection-maintenance:" + project, json.dumps(records)),
        )
        detail = dict(project=project, id=record["id"], host=record["host"])
        return detail, {**detail, "blocked_work": record.get("blocked_work", [])}

    return inventory.store._admin_mutation(
        token,
        body.current_password,
        body.reason,
        ip,
        "inventory.maintenance." + ("end" if window_id else "create"),
        update,
        authorize=inventory.iam._authorize(project),
    )
