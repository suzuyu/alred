"""Saved-data-only scoped topology projection; never grants raw artifact access."""
import json
from contextlib import closing
from copy import deepcopy

import yaml

from .config import WebUIError
from .jobs import restored_data_available
from .reference_access import authorized
from hashlib import sha256
from .large_files import opened, fail
from .large_files import MAX_MANIFEST
from ..parsing import normalize_hostname
from .topology_models import TOPOLOGY_VIEW_BYTES


def view_limit():
    raise WebUIError("WEBUI_TOPOLOGY_VIEW_LIMIT",
        "構成図の構造化結果が 64 MiB を超えています。対象範囲または追加ビューを絞って再生成するか、同等 CLI で資料を生成してください。", 413)


def checked_bytes(path, expected, maximum):
    with opened(path) as stream:
        raw = stream.read(maximum + 1)
    if len(raw) > maximum or sha256(raw).hexdigest() != expected:
        fail()
    return raw

def project_model(model, allowed, *, authorization_hosts=None, require_logical_scope=False):
    model = deepcopy(model)
    nodes = {n["id"]: n for n in model["nodes"]}
    authorized=allowed if authorization_hosts is None else authorization_hosts
    if require_logical_scope:
        owners = model.get("logical_scope_hosts")
        displayed = model.get("logical_display_hosts")
        if (not owners or not displayed or not set(owners) <= authorized or not set(displayed) <= allowed
                or any(n["data"].get("hostname") is not None and not n["data"].get("logical_resource") for n in nodes.values())):
            model["nodes"], model["edges"] = [], []
            model.pop("logical_scope_hosts", None)
            model.pop("logical_display_hosts", None)
        return model
    permitted_refs={n['data']['hostname'] for n in nodes.values() if n['data'].get('reference')
                    and set(n['data']['reference']['authorization_hosts']) <= authorized}
    visible_hosts=allowed|permitted_refs
    keep = {i for i, n in nodes.items() if n["data"].get("hostname") in allowed}
    keep.update(i for i,n in nodes.items() if n['data'].get('hostname') in permitted_refs)
    for ident in list(keep):
        parent = nodes[ident].get("parentId")
        seen = set()
        while parent in nodes and parent not in seen:
            seen.add(parent)
            keep.add(parent)
            parent = nodes[parent].get("parentId")
    model["nodes"] = [n for i, n in nodes.items() if i in keep]
    model["edges"] = [e for e in model["edges"] if e["source"] in keep and e["target"] in keep
                      and e['data'].get('source_host') in visible_hosts and e['data'].get('target_host') in visible_hosts]
    return model


def scoped_render_context(context, allowed):
    """Project renderer inputs before emitting downloadable logical diagrams.

    A rendered file cannot be projected after download like a browser model.
    Restrict endpoints and isolated nodes before the common renderer runs.
    """
    result = deepcopy(context)
    for field in ("rendered_links", "rendered_candidate_links"):
        result[field] = [link for link in context[field]
                         if all(endpoint.split(":", 1)[0] in allowed
                                for endpoint in link["endpoints"])]
    result["extra_node_names"] = [name for name in context["extra_node_names"] if name in allowed]
    for field in ("normalized_inventory_map", "normalized_mgmt_ip_map",
                  "node_address_map", "node_address_label_map", "node_address_lines_map",
                  "node_role_map", "node_site_map"):
        if context.get(field) is not None:
            result[field] = {name: value for name, value in context[field].items() if name in allowed}
    return result


def _candidate(jobs, project, wanted, ident, before):
    # Even a closed SQLite connection can keep its read lock while a traceback
    # retains a partially consumed cursor. Never take the cursor into file I/O.
    query = """SELECT rowid AS sequence, * FROM jobs
               WHERE project=? AND state='succeeded' AND rowid<?
               AND json_extract(payload,'$.kind')='topology-generate'"""
    args = [project, before]
    if ident is not None:
        query += " AND id=?"
        args.append(ident)
    with jobs.store.read_snapshot() as db, closing(db.execute(query + " ORDER BY rowid DESC", args)) as records:
        for row in records:
            payload = json.loads(row["payload"])
            status = json.loads(row["result"] or "{}")
            if status.get("purge") or (ident is None and not restored_data_available(payload)):
                continue
            original = {r["hostname"] for r in payload["rows"]}
            if wanted <= original:
                item = dict(row)
                return item.pop("sequence"), item, payload, status, original
    return None


def saved_view(inventory, jobs, token, project, scope=None, ident=None):
    with authorized(jobs, token) as auth:
        visible = inventory.read(token, project, scope)
        wanted = {r["hostname"] for r in visible["rows"]}
        before = 2**63 - 1
        while wanted:
            candidate = _candidate(jobs, project, wanted, ident, before)
            if candidate is None:
                break
            before, row, payload, status, original = candidate
            folder = jobs.folder(row["id"], payload)
            manifest = json.loads(checked_bytes(folder / "artifacts.json", status["artifacts_sha256"], MAX_MANIFEST))
            entry = next((f for f in manifest["files"] if f["path"] == "report/topology.json"), None)
            if not entry:
                raise WebUIError("WEBUI_JOB_RESULT", "構成図の公開ファイルを確認してください。", 409)
            if entry.get("restore_unavailable"):
                if ident is None:
                    continue
                raise WebUIError("WEBUI_RESTORE_DATA_UNAVAILABLE", "構成図はバックアップに含まれていません。", 410)
            if entry["size"] > TOPOLOGY_VIEW_BYTES:
                view_limit()
            auth.remember(row)
            data = json.loads(checked_bytes(folder / "report/topology.json", entry["sha256"], TOPOLOGY_VIEW_BYTES))
            projected, mapping = _project(data, payload, wanted)
            with jobs.store.transaction("reference") as db:
                actor = auth.check(db)
                can_full = wanted == original and (row["actor"] == actor["user_id"] or actor["system_admin"]) and jobs.readable(db, actor["user_id"], payload)
                jobs.store.audit(db, actor["user_id"], "topology.saved.read", "success", row["id"])
            return dict(id=row["id"], created_at=jobs.public(row)["created_at"], can_full=bool(can_full),
                        kind="topology-generate", data=projected, files=[], view_only=True,
                        hosts=[dict(hostname=normalize_hostname(r["hostname"], mapping), fabric_ids=r["fabric_ids"]) for r in visible["rows"]])
    return dict(id=None, message="選択範囲の全機器を含む利用可能な生成結果がありません。保存済みデータから「一括更新」または「入力・生成」で再生成できます。")


def _project(data, payload, wanted):
    mapping = yaml.safe_load(payload.get("topology_definitions", {}).get("mappings", "{}")) or {}
    allowed = {normalize_hostname(h, mapping) for h in wanted}
    from ..topology_details import visible_bgp_sessions
    projected = dict(
        logical_catalog={h: v for h, v in data.get("logical_catalog", {}).items() if h in allowed},
        operational={h: v for h,v in data.get("operational", {}).items() if h in allowed},
        bgp_sessions=visible_bgp_sessions(data.get("bgp_sessions", []), allowed),
        ip_links=[link for link in data.get("ip_links", []) if all(ep.split(":", 1)[0] in allowed for ep in link["endpoints"])],
        device_details={h: d for h, d in data.get("device_details", {}).items() if h in allowed},
        model=project_model(data["model"], allowed,authorization_hosts=wanted),
        models={name: project_model(model, allowed,authorization_hosts=wanted,require_logical_scope=name == "overlay-service") for name, model in data.get("models", {"physical": data["model"]}).items() if name in {"physical", "underlay", "evpn", "overlay-service", "logical-l3", "logical-l2"}},
        connections=[c for c in data["connections"]
                     if all(e.split(":", 1)[0] in allowed for e in c["endpoints"])],
        external_available="external_connections" in data,
        external_connections=[c for c in data.get("external_connections", [])
                              if c.get("observed_host") in allowed],
        limitations=data.get("limitations", []),
        diagnostics={"spec": {"evaluation_status": "saved-view", "result": "範囲別閲覧では診断詳細を表示しません", "diagnostics": []}},
        diagnostic_reviews=[], selection={"entries": []},
    )
    detail_models = {name: project_model(model, allowed, authorization_hosts=wanted,
                        require_logical_scope=True)
                     for name, model in data.get("overlay_service_details", {}).items()}
    projected["overlay_service_details"] = {name: model for name, model in detail_models.items() if model["nodes"]}
    # The omission count also belongs to the full service scope.
    projected["overlay_detail_omitted"] = (data.get("overlay_detail_omitted", 0)
        if projected["models"].get("overlay-service", {}).get("logical_scope_hosts") else 0)
    return projected, mapping
