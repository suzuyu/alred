"""DCI ownership edges are checked in full before saved-data projection."""
import secrets
from pathlib import Path

from .config import WebUIError
from .iam import ancestors, roles_for


def ownership_candidates(row, project, bindings):
    return [project, bindings.get(("rs", row["hostname"]))] + [
        bindings.get(("fabric", f)) for f in row["fabric_ids"]]


def within_selection(selected, scope, scopes, bindings):
    return (not selected or selected in ancestors(scopes, scope)
            or scopes.get(selected, {}).get("kind") == "dci"
            or selected == bindings.get(("infrastructure", "__dci__")))


def selection_guard(db, selected, project, bindings, visible):
    cross = bindings.get(("infrastructure", "__dci__"))
    domain_scopes = [scope for (kind, _), scope in bindings.items()
                     if kind == "dci" and scope in visible and (selected == cross or selected == scope)]
    if selected in {scope for (kind, _), scope in bindings.items() if kind == "dci"} and not domain_scopes:
        raise WebUIError("WEBUI_SCOPE_NOT_FOUND", "利用可能な DCI 範囲がありません。", 404)
    if cross and selected == cross and not domain_scopes:
        raise WebUIError("WEBUI_SCOPE_NOT_FOUND", "利用可能な DCI 範囲がありません。", 404)
    members = sorted({r[0] for scope in domain_scopes for r in db.execute(
        "SELECT member_id FROM dci_members WHERE dci_id=?", (scope,))})
    return dict(dci_scopes=sorted(domain_scopes), dci_required_scopes=members) if domain_scopes else {}


def guard_permitted(store, db, actor, payload):
    domain_scopes = payload.get("dci_scopes", [])
    if not domain_scopes:
        return True
    visible = {s["id"] for s in store.scopes(actor, db=db)}
    return bool(payload.get("dci_required_scopes")) and all(
        scope in visible for scope in domain_scopes + payload["dci_required_scopes"])


def ownership_members(domain, by_host, bindings):
    expected = {bindings.get(("fabric", f)) for f in domain["fabric_ids"]}
    for host in domain["rs"]:
        row = by_host[host]
        expected.update([bindings.get(("fabric", f)) for f in row["fabric_ids"]]
                        if row["fabric_ids"] else [bindings.get(("rs", host))])
    return expected


def domain_current(db, scope, actual_members, cache):
    """CLI changes cannot make the old IAM participant set authorize new data."""
    association = db.execute("SELECT project_id,external_key FROM inventory_scopes WHERE kind='dci' AND scope_id=?", (scope,)).fetchone()
    if not association:
        return True  # Keep compatibility with pre-existing explicit IAM scopes.
    project, key = association
    from .reference_access import CURRENT
    authorization = CURRENT.get()
    if authorization is not None:
        evidence = authorization.states.get(project)
        if not evidence:
            return False
        state, bindings = evidence
        domain = next((d for d in state.get("dci_domains", []) if d["id"] == key), None)
        if not domain:
            return False
        expected = ownership_members(domain, {r["hostname"]: r for r in state["rows"]}, bindings)
        return None not in expected and expected == set(actual_members)
    if project not in cache:
        from ..project import Project, ProjectError
        registry = db.execute("SELECT root FROM project_registry WHERE scope_id=?", (project,)).fetchone()
        cache[project] = None
        if registry:
            root = Path(registry[0])
            if root.is_absolute() and not any(p.is_symlink() for p in [root, *root.parents]):
                try:
                    state = Project(root).inspect()
                except (ProjectError, OSError):
                    state = None
                expected_identity = db.execute("SELECT metadata_id FROM project_identities WHERE scope_id=?", (project,)).fetchone()
                if state and not state["pending"] and state["project"]["id"] == (expected_identity[0] if expected_identity else project):
                    bindings = {(r["kind"], r["external_key"]): r["scope_id"] for r in db.execute(
                        "SELECT * FROM inventory_scopes WHERE project_id=?", (project,))}
                    cache[project] = (state, bindings)
    if not cache[project]:
        return False
    state, bindings = cache[project]
    domain = next((d for d in state.get("dci_domains", []) if d["id"] == key), None)
    if not domain:
        return False
    expected = ownership_members(domain, {r["hostname"]: r for r in state["rows"]}, bindings)
    return None not in expected and expected == set(actual_members)


def bind(db, project, kind, key, name, bindings, *, parent=None):
    parent = parent or project
    ident = bindings.get((kind, key))
    if ident:
        row = db.execute("SELECT * FROM scopes WHERE id=?", (ident,)).fetchone()
        if not row or row["kind"] != kind or row["parent"] != parent:
            raise WebUIError("WEBUI_CONFLICT", "DCI／RS の所有範囲と IAM が一致しません。", 409)
        db.execute("UPDATE scopes SET name=? WHERE id=?", (name, ident))
    else:
        # Do not adopt unrelated scopes merely because their display name matches.
        ident = secrets.token_hex(16)
        db.execute("INSERT INTO scopes(id,name,kind,parent) VALUES(?,?,?,?)", (ident, name, kind, parent))
        db.execute("INSERT INTO inventory_scopes VALUES(?,?,?,?)", (project, kind, key, ident))
        bindings[kind, key] = ident
    return ident


def sync_domains(db, project, state, bindings):
    by_host = {r["hostname"]: r for r in state.get("rows", [])}
    for (kind, _), scope in bindings.items():
        if kind == "dci":
            db.execute("DELETE FROM dci_members WHERE dci_id=?", (scope,))
    domains = state.get("dci_domains", [])
    navigation = bind(db, project, "infrastructure", "__dci__", "DCI（横断）", bindings) if domains else None
    for domain in domains:
        scope = bind(db, project, "dci", domain["id"], domain["name"], bindings, parent=navigation)
        members = set()
        for fabric in domain["fabric_ids"]:
            bound = bindings.get(("fabric", fabric))
            if not bound:
                raise WebUIError("WEBUI_CONFLICT", "DCI の参加 Fabric が IAM に対応していません。", 409)
            members.add(bound)
        for host in domain["rs"]:
            row = by_host[host]
            if row["fabric_ids"]:
                for fabric in row["fabric_ids"]:
                    members.add(bindings["fabric", fabric])
            else:
                members.add(bind(db, project, "rs", host, host, bindings))
        db.executemany("INSERT INTO dci_members VALUES(?,?)", [(scope, m) for m in sorted(members)])


def scoped_domains(db, state, existing_rows, selected, project, scopes, grants, bindings, visible):
    by_host = {r["hostname"]: r for r in state["rows"]}
    permitted = []
    for domain in state.get("dci_domains", []):
        scope = bindings.get(("dci", domain["id"]))
        if scope not in visible:
            continue
        expected = ownership_members(domain, by_host, bindings)
        actual = {r[0] for r in db.execute("SELECT member_id FROM dci_members WHERE dci_id=?", (scope,))}
        # CLI publication may precede Web sync. Never authorize the new DCI
        # against the old ownership set, even if the display name is unchanged.
        if None not in expected and expected == actual and all(s in visible for s in expected):
            permitted.append(domain)
    if selected and scopes[selected]["kind"] == "dci":
        chosen = next((d for d in permitted if bindings.get(("dci", d["id"])) == selected), None)
        if not chosen:
            raise WebUIError("WEBUI_SCOPE_NOT_FOUND", "利用可能な DCI 範囲がありません。", 404)
        return [chosen], [r for r in state["rows"] if r["hostname"] in chosen["members"]]
    if selected and selected == bindings.get(("infrastructure", "__dci__")):
        members = {h for d in permitted for h in d["members"]}
        return permitted, [r for r in state["rows"] if r["hostname"] in members]
    # Standalone RS ownership grants permit its saved information without
    # granting any client Fabric or hiding missing DCI participants.
    rows = {r["hostname"]: r for r in existing_rows}
    for row in state["rows"]:
        scope = bindings.get(("rs", row["hostname"]))
        if (not row["fabric_ids"] and scope and roles_for(scopes, grants, scope)
                and (not selected or selected in {project, scope})):
            rows[row["hostname"]] = row
    # An infrastructure/Fabric selection never advertises cross-scope DCI.
    if selected and selected != project:
        permitted = []
    return permitted, [rows[h] for h in sorted(rows)]
