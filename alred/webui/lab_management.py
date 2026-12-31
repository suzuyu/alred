"""Authenticated management network editing and lab-plan integration."""

import json

from .. import lab_management as networks
from ..clab_servers import ServerError
from ..project import load_text, yml
from .config import WebUIError


def check_pending(db, server):
    if db.execute("""SELECT 1 FROM jobs j WHERE j.state IN ('queued','running','cancel_requested','unknown')
        AND ((json_extract(payload,'$.kind') IN ('lab-transfer','clab-server-probe','clab-server-setup')
              AND coalesce(json_extract(payload,'$.server.id'),json_extract(payload,'$.server_id'),?)=?)
          OR (json_extract(payload,'$.kind')='lab-project-plan' AND EXISTS (
              SELECT 1 FROM lab_addresses a WHERE a.server=?
              AND a.project=json_extract(j.payload,'$.project_metadata_id')
              AND a.lab=json_extract(j.payload,'$.lab_id')))) LIMIT 1""",
        (server, server, server)).fetchone():
        raise ServerError("処理待ち、実行中または状態不明です。実行履歴を確認してください。")


def rebind_review(jobs, db, p, now):
    """Compare the last confirmed identity of the reserved network with a fresh probe."""
    from .bastion_execution import verify

    server = p["server"]
    view, info = networks.observation(db, server)
    latest = view["latest"] or {}
    current = view["server"]
    if (not view["environment_confirmed"] or not networks.recent_probe(db, latest, now)
            or info.get("status") != "ready"):
        return dict(reason="一覧の「状態を再取得」で診断し、10 分以内に管理ネットワークを開いてください。")
    prior = db.execute("""SELECT result FROM clab_probes WHERE server_id=? AND revision=?
        AND state='CONFIRMED' ORDER BY id DESC LIMIT 1""", (server, p["server_revision"])).fetchone()
    previous = db.execute("""SELECT json_extract(payload,'$.server') FROM jobs
        WHERE state='succeeded' AND json_extract(payload,'$.server.id')=?
        AND json_extract(payload,'$.server.revision')=?
        AND json_extract(payload,'$.kind') IN ('lab-transfer','clab-server-probe','clab-server-setup')
        AND json_extract(payload,'$.restoration') IS NULL ORDER BY rowid DESC LIMIT 1""",
        (server, p["server_revision"])).fetchone()
    if not prior or not previous or p["server_revision"] >= current["revision"]:
        return dict(reason="旧版の診断または実行記録が不足しています。管理者に実行先の確認を依頼してください。")
    old = json.loads(prior[0])
    registered = json.loads(previous[0])
    latest_result = latest["result"]
    if (any(registered.get(k) != current[k] for k in ("transport", "ssh_profile", "runtime_root", "docker_endpoint"))
            or not old.get("daemon_id") or old["daemon_id"] != latest_result.get("daemon_id")
            or old.get("endpoint") != current["docker_endpoint"]
            or latest_result.get("endpoint") != current["docker_endpoint"]):
        return dict(reason="実行先、作業先または Docker が変わっています。元の登録と実行先を確認してください。")
    if current["transport"] == "ssh":
        connection = latest_result.get("server_connection")
        if (not connection or not latest_result.get("ssh_server")
                or old.get("server_connection") != connection or old.get("ssh_server") != latest_result["ssh_server"]
                or connection.get("record", {}).get("profile_id") != current["ssh_profile"]):
            return dict(reason="以前と同じ Project、SSH 経路と運用ユーザーで再診断してください。")
        from .clab_connection import project_context
        try:
            ident, root = project_context(jobs, db, current, connection["project"])
            record = connection["record"]
            if (root != connection["project_root"] or record["project"] != ident
                    or record["origin"] != "web" or record["purpose"] != "server"
                    or record["source_path"] != str(jobs.store.state / "ssh-bastion-profiles.yaml")):
                return dict(reason="診断に利用した Project と SSH 経路を確認してください。")
            verify(connection)
        except WebUIError as exc:
            return dict(reason=str(exc))
    before = networks.match(p, old.get("management_networks", {}))
    try:
        network = networks.release_network(db, p, info)
    except ServerError as exc:
        return dict(reason=str(exc))
    if (not before or before["docker_id"] != network["docker_id"]
            or old["management_networks"].get("status") != "ready"):
        return dict(reason="Bridge、Docker Network ID または管理網の設定が一致しません。実行先を確認してください。")
    rows = [r for r in networks.leases(db, p["domain"]) if r["server"] == server and r["network"] == p["network"]]
    if not rows:
        return dict(reason="予約がありません。通常の編集を使用してください。")
    result = dict(leases=len(rows), labs=len({(r["project"], r["lab"]) for r in rows}),
                  projects=len({r["project"] for r in rows}))
    return networks.review_usage(db, p, rows, network, info, latest, result)


def rebind(jobs, db, body, actor, now):
    data = body.data
    networks.require(set(data) == {"network", "confirmation", "confirmed"} and data["confirmed"] is True,
                     "再照合の対象と固定 IP の維持を確認してください。")
    p = next((p for p in networks.profiles(db) if p["server"] == body.server and p["network"] == data["network"]), None)
    networks.require(p and networks.registry.get(db, body.server)["revision"] == body.revision,
                     "実行サーバーの登録が変わりました。管理網を再確認してください。")
    review = rebind_review(jobs, db, p, now)
    networks.require("confirmation" in review and review["confirmation"] == data["confirmation"],
                     review.get("reason", "診断または予約が変わりました。再確認してください。"))
    if p["docker_id"] == networks.AUTO and not networks.binding(db, p):
        view, info = networks.observation(db, body.server)
        ident = networks.recorded(db, p, view, info)["docker_id"]
        if ident != networks.AUTO:
            networks.pin_network(db, p, ident, view["latest"]["id"], actor)
    updated = dict(p, server_revision=body.revision)
    networks.audit(db, actor, "server_rebind", dict(before=p, after=body.revision, **review))
    db.execute("UPDATE lab_networks SET document=? WHERE server=? AND network=?",
               (json.dumps(updated), body.server, p["network"]))
    return updated


def admin(jobs, token, server):
    store = jobs.store
    with store.administrator_snapshot(token, "clab.management.read") as (db, _):
        try:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='clab_servers'").fetchone():
                raise ServerError("登録済み実行サーバーがありません。", "CLAB_SERVER_NOT_FOUND")
            listing = networks.listing(db, server)
            if listing["profiles"]:
                saved = {v["network"]: v for v in networks.profiles(db) if v["server"] == server}
                try:
                    check_pending(db, server)
                except ServerError as exc:
                    for p in listing["profiles"]:
                        p["access_review"] = {"reason": str(exc)}
                else:
                    for p in listing["profiles"]:
                        args = db, saved[p["network"]], store.clock()
                        p["access_review"] = (rebind_review(jobs, *args) if p["server_revision"] != listing["revision"]
                                              else networks.access_review(*args))
            return listing
        except ServerError as exc:
            raise WebUIError(exc.code, str(exc), 409) from exc


def save(jobs, token, body, ip):
    from contextlib import ExitStack
    from ..clab_sharing import changing

    store = jobs.store

    def operation(db, actor):
        networks.initialize(db)
        try:
            if body.rebind_server:
                networks.require(not body.release and not body.access_only, "再照合は単独で実行してください。")
                check_pending(db, body.server)
                locks.enter_context(changing(store.path, body.server))
                value = rebind(jobs, db, body, actor["user_id"], store.clock())
            elif body.access_only:
                networks.require(not body.release, "予約の解放と自動許可の変更は別々に行ってください。")
                check_pending(db, body.server)
                value = networks.change_access(db, body.server, body.data, body.revision, actor["user_id"], store.clock())
            else:
                fn = networks.release if body.release else networks.save
                value = fn(db, body.server, body.data, body.revision, actor["user_id"])
        except ServerError as exc:
            raise WebUIError(exc.code, str(exc), 409) from exc
        return value, dict(
            server=body.server,
            revision=body.revision,
            release=body.release,
            network=value.get("network"),
        )

    with ExitStack() as locks:
        return store._admin_mutation(
            token,
            body.current_password,
            body.reason,
            ip,
            "clab.management.rebind" if body.rebind_server else
            "clab.management.access" if body.access_only else "clab.management.release" if body.release else "clab.management.save",
            operation,
        )


def reservation_count(db, project, lab):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='lab_addresses'").fetchone():
        return 0
    return db.execute(
        "SELECT count(*) FROM lab_addresses WHERE project=? AND lab=?", (project, lab)
    ).fetchone()[0]


def candidates(db, scope, project, lab):
    from ..clab_servers import get

    items = networks.options(db, scope, project, lab)
    count = reservation_count(db, project, lab)
    if count:
        items = [o for o in items if len(o["current"]) == count]
        if not items:
            # The owner can see their lab is bound, not the inaccessible destination.
            return dict(items=[], reservation_unavailable=True)
    for item in items:
        item["server_name"] = get(db, item["profile"]["server"])["name"]
    return dict(items=items)


def bind(db, body, scope, state, values, package, actor=None):
    from ..lab_composition import parse

    project = state["project"]["id"]
    doc = load_text(values["lab_parameters"])
    existing = doc["spec"].get("management", {}).get("external")
    selection = body.management_selection
    if selection is None:
        if existing is not None or reservation_count(db, project, body.lab_id):
            raise WebUIError(
                "CLAB_MANAGEMENT_INVALID",
                "このラボの予約済み外部管理網を選択してください。",
                409,
            )
        return
    if actor is not None:
        networks.initialize(db)
    hosts = list(json_hosts(values) if "lab_design" in values else package["hostnames"])
    if body.lab_composition:
        hosts.extend(
            n["hostname"] for n in parse(body.lab_composition)["spec"].get("nodes", [])
        )
    try:
        resolved = networks.allocate(
            db, scope, project, body.lab_id, hosts, selection, actor
        )
        networks.require(resolved == selection, "すべての固定 IP を確認してください。")
    except ServerError as exc:
        raise WebUIError(exc.code, str(exc), 409) from exc
    doc["spec"]["management"] = networks.management(resolved)
    values["lab_parameters"] = yml(doc)


def json_hosts(values):
    import json

    return json.loads(values["lab_design"])["hosts"]
