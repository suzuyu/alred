"""Read-only saved investigations. Only the planner sees a question."""

from collections import Counter, defaultdict
import time

from ..collection_catalog import CatalogError, encoded, sha
from ..collection_publication import saved_status
from ..config_body import ConfigBodyError, project_config
from ..config_search import ConfigSearch
from ..log_command_index import load as command_index
from ..project import ProjectError
from ..project_collections import ProjectCollections
from ..runtime_locks import LockError
from ..saved_survey import VERSION, declarations, synchronization
from .ai_store import denied, seal, unseal
from .ai_subject import recheck
from .ai_survey_plan import Plan, VALUES, question_text
from .project_inventory import ProjectInventory
from .config import WebUIError

MIB = 1024**2
PAGE = 25


def stale():
    denied("AI_STALE", 409)


def generation(service, names):
    states = saved_status(service, names)
    return states, sha(encoded([VERSION, service.state["current"], states]))


def snapshot(jobs, s, token=None, pin=None):
    inventory = ProjectInventory(jobs.iam, jobs)
    with jobs.store.read_snapshot() as db:
        recheck(jobs, db, s)
        _, project = inventory.registered(db, s.project)
    try:
        if token is not None:
            visible = inventory.read(token, s.project, s.scope)
            fabrics = {f["id"] for f in visible["fabrics"]}
            rows = visible["rows"]
            if len(rows) > 1000:
                denied("AI_NARROW_SCOPE", 413)
        service = ProjectCollections(project.root)
        if token is not None:
            if visible["current"] != service.state["current"]:
                stale()
            devices = {}
            for row in rows:
                host = row["hostname"]
                ident = service.device(host)
                obj = dict(
                    host=host,
                    platform=row["device_type"],
                    fabrics=sorted(set(row["fabric_ids"]) & fabrics),
                )
                if ident in devices and obj != devices[ident]:
                    stale()
                devices[ident] = obj
        else:
            devices = pin["devices"]
        names = sorted(v["host"] for v in devices.values())
        states, digest = generation(service, names)
        fixed = dict(devices=devices, digest=digest, current=service.state["current"])
        if pin is not None and fixed != pin:
            raise WebUIError(
                "AI_STALE",
                "調査開始時と台帳または保存資料が異なります。収集・更新の終了後に新しい質問から調査してください。",
                409,
            )
        with jobs.store.read_snapshot() as db:
            recheck(jobs, db, s)
        return fixed, service, states
    except (OSError, CatalogError, LockError, ProjectError):
        stale()


def material(jobs, s, selected, question, template_id, prior):
    if template_id is not None:
        denied("AI_INVALID_INPUT", 422)
    pin = selected["pin"]
    snapshot(jobs, s, pin=pin)
    names = [v["host"] for v in pin["devices"].values()]
    names.extend(pin["devices"])
    agent = selected.get("agent")
    if agent:
        import re
        import unicodedata

        if prior or not question or len(question) > 512:
            denied("AI_INVALID_INPUT", 422)
        from .ai_disclosure import validate

        validate(question, multiline=True, chat_question=True, planning=True)
        names.extend(f for d in pin["devices"].values() for f in d["fabrics"])
        targets = {name.casefold() for name in names}
        question = re.sub(
            r"[a-zA-Z0-9_.-]+",
            lambda match: "対象" if match[0].casefold() in targets else match[0],
            unicodedata.normalize("NFKC", question),
        )
    return dict(
        sources=[],
        items=[],
        manual=None,
        previous=prior["relation"] if prior else None,
        question=question_text(question, names, agent=bool(agent)),
        **({"agent": True} if agent else {}),
        count=len(prior["members"]) if prior else len(pin["devices"]),
    )


def previous(store, db, c, tid):
    """Only the last confirmed set can be narrowed, even after a corrected plan."""
    from .ai_turns import context

    turn = db.execute(
        """SELECT id,preview,answer,body FROM ai_turn WHERE conversation=?
        AND answer IS NOT NULL ORDER BY rowid DESC LIMIT 1""",
        (c["id"],),
    ).fetchone()
    from .ai_turns import selection

    prior = selection(store, c).get("continuation") if not turn else None
    if turn:
        prior = unseal(store, context(c, turn["id"]), turn["answer"]).get("receipt")
        if prior is None:
            prior = unseal(store, context(c, turn["preview"]), turn["body"])["prior"]
    if (prior and (prior["turn"] != tid or not prior["members"])) or (
        not prior and tid
    ):
        stale()
    return prior


def read_one(service, ident, device, states, plan, budget, prior):
    host = device["host"]
    platform = {"cisco_nxos": "nxos", "arista_eos": "eos"}.get(
        device["platform"], device["platform"]
    )
    item = dict(
        id=ident, **device, status="unknown", values=[], evidence=[], matched=False
    )
    if prior:
        item["source"] = prior["sources"].get(ident)
    if plan.source == "inventory":
        item.update(
            status="known",
            values=[platform],
            matched=all(
                f.matches(device["fabrics"] if f.column == "fabric" else [platform])
                for f in plan.filters
            ),
        )
        return item
    kind = "log" if plan.source == "observation" else "config"
    state = states[host]
    if "error" in state:
        return item
    latest = state[kind]["latest"]
    if not latest:
        item.update(
            status="unobserved" if kind == "log" else "missing",
            failed=bool(state[kind]["last_attempt"]),
        )
        return item
    item.update(failed=latest != state[kind]["last_attempt"], at=latest["collected_at"])
    try:
        record = service.catalog.load(latest["id"], verify_content=False)
        if (
            record["hostname"] != host
            or record["kind"] != kind
            or record["device_id"] != ident
            or record["status"] != "success"
            or record["collected_at"] != item["at"]
        ):
            return item
        size = record["object"]["size"]
        item.update(
            record=record["id"],
            sha256=record["object"]["sha256"],
            source=record["source_id"],
        )
        if size > 4 * MIB:
            item.update(status="oversize")
            return item
        budget[0] -= size
        if budget[0] < 0:
            denied("AI_NARROW_SCOPE", 413)
        raw = service.catalog.content(record["id"])
        if kind == "log":
            if (
                prior
                and prior["sources"].get(ident)
                and prior["sources"][ident] != record["source_id"]
            ):
                item["status"] = "different"
                return item
            sync = (
                synchronization(raw, command_index(service.catalog, record))
                if platform == "nxos"
                else None
            )
            if not sync:
                item.update(status="unobserved")
                return item
            evidence = [sync]
        else:
            if platform not in {"nxos", "eos"}:
                return item
            view = project_config(raw, hostname=host)
            if (view.normalizer_version == "eos-config-body-1") != (platform == "eos"):
                return item
            query = next(
                (
                    ConfigSearch(f.value, f.column)
                    for f in plan.filters
                    if f.column in VALUES["lines"]
                ),
                None,
            )
            argument = next(
                (int(f.value) for f in plan.filters if f.column == "argument"), 0
            )
            evidence = declarations(view, host, plan.relation, query, argument)
            item.update(normalizer=view.normalizer_version)
    except (ConfigBodyError, CatalogError, OSError, UnicodeError):
        return item
    values = sorted({entry["value"] for entry in evidence})
    match = all(
        f.matches(values)
        for f in plan.filters
        if f.column not in VALUES["lines"] and f.column != "argument"
    )
    if not any(f.column in {"count", "present"} for f in plan.filters):
        match = match and bool(values)
    item.update(status="known", values=values, evidence=evidence, matched=match)
    return item


def aggregate(rows, plan):
    status = Counter(row["status"] for row in rows)
    groups = defaultdict(dict)
    sources = {}
    paths = defaultdict(lambda: defaultdict(dict))
    path_entries = 0
    for row in rows:
        if not row["matched"]:
            continue
        ident = row["id"]
        sources[ident] = row.get("source")
        if plan.relation == "ntp_servers":
            for e in row["evidence"]:
                for fabric in set(row["fabrics"]) or {None}:
                    path_entries += 1
                    if path_entries > 10000:
                        denied("AI_NARROW_SCOPE", 413)
                    group = paths[e["value"]][fabric, e["vrf"]]
                    group[ident] = (
                        row["host"],
                        e["prefer"] or group.get(ident, (None, False))[1],
                    )
        for view in plan.views:
            if view == "devices":
                continue
            keys = (
                [tuple(row["values"])]
                if view == "by_device_set"
                else [(v,) for v in row["values"]]
            )
            for key in keys:
                groups[view, key][ident] = row["host"]
    summary = dict(
        total=len(rows),
        known=status["known"],
        matched=len(sources),
        status=dict(status),
        absent=sum(r["status"] == "known" and not r["values"] for r in rows),
        failed=sum(bool(r.get("failed")) for r in rows),
        distinct=len({v for r in rows if r["matched"] for v in r["values"]}),
        routes=sum(len(entries) for entries in paths.values()),
        groups=[
            dict(
                view=view,
                values=list(key),
                count=len(names),
                hosts=sorted(names.values()),
                paths=[
                    dict(
                        fabric=f,
                        vrf=v,
                        hosts=sorted(h for h, _ in members.values()),
                        preferred=sorted(h for h, prefer in members.values() if prefer),
                    )
                    for (f, v), members in sorted(
                        paths[key[0]].items(),
                        key=lambda item: tuple(x or "" for x in item[0]),
                    )
                ]
                if view == "by_endpoint" and plan.relation == "ntp_servers"
                else [],
            )
            for (view, key), names in sorted(
                groups.items(),
                key=lambda entry: (plan.views.index(entry[0][0]), entry[0][1]),
            )
        ],
    )
    if plan.relation == "ntp_sync" and not plan.filters:
        # Use the full authorized scope before pagination. Unknown observations
        # are visible for follow-up checks, but never enter the matched set.
        buckets = {"yes": [], "no": [], "unconfirmed": []}
        for row in rows:
            key = "unconfirmed"
            if row["status"] == "known" and row["values"] in (["yes"], ["no"]):
                key = row["values"][0]
            buckets[key].append(row["host"])
        summary["groups"] = [
            dict(
                view="sync",
                values=[key],
                count=len(hosts),
                hosts=sorted(hosts),
                paths=[],
            )
            for key, hosts in buckets.items()
        ]
    return summary, dict(relation=plan.relation, members=sorted(sources), sources=sources)


def report(jobs, actor, token, tid, page, detail, group_page):
    from .ai_turns import load, context, selection

    start = time.monotonic()
    store = jobs.store
    with store.read_snapshot() as db:
        job, turn, c, s, _ = load(jobs, db, tid, actor)
    if c["purpose"] != "survey" or job["state"] != "succeeded":
        stale()
    result = unseal(store, context(c, tid), turn["answer"])
    prior = unseal(store, context(c, turn["preview"]), turn["body"])["prior"]
    initial = "receipt" not in result
    display, receipt = compute(
        jobs,
        s,
        token,
        tid,
        selection(store, c)["pin"],
        result,
        prior,
        page,
        detail,
        group_page,
    )
    result["receipt"] = receipt
    encrypted = seal(store, context(c, tid), result)
    with store.transaction() as db:
        _, latest, active, _, _ = load(jobs, db, tid, actor)
        if latest["answer"] != turn["answer"]:
            stale()
        if initial:
            if (
                db.execute(
                    "SELECT id FROM ai_turn WHERE conversation=? ORDER BY rowid DESC LIMIT 1",
                    (active["id"],),
                ).fetchone()[0]
                != tid
            ):
                stale()
            db.execute("UPDATE ai_turn SET answer=? WHERE id=?", (encrypted, tid))
            from .ai_history import update_answer

            update_answer(store, db, s, tid, result)
        store.audit(
            db,
            s.user,
            "ai.survey",
            "success",
            encoded(
                [
                    tid,
                    VERSION,
                    display["total"],
                    len(receipt["members"]),
                    int(1000 * (time.monotonic() - start)),
                ]
            ).decode(),
        )
    return display


def compute(jobs, s, token, tid, pin, result, prior, page, detail, group_page):
    """Recompute from the same evidence, including on an explicit history read."""
    start = time.monotonic()
    if result["plan"].get("relation") == "agent":
        denied("AI_INVALID_INPUT", 422)
    plan = Plan.model_validate(result["plan"])
    if plan.source == "none":
        denied("AI_INVALID_INPUT", 422)
    pin, service, states = snapshot(jobs, s, token, pin)
    scope = prior["members"] if prior else pin["devices"]
    budget = [32 * MIB]
    rows = []
    count = 0
    for ident in sorted(scope, key=lambda k: (pin["devices"][k]["host"], k)):
        if time.monotonic() - start > 20:
            denied("AI_NARROW_SCOPE", 413)
        rows.append(
            read_one(service, ident, pin["devices"][ident], states, plan, budget, prior)
        )
        count += len(rows[-1]["evidence"])
        if count > 10000:
            denied("AI_NARROW_SCOPE", 413)
    summary, receipt = aggregate(rows, plan)
    groups = summary["groups"]
    if time.monotonic() - start > 20:
        denied("AI_NARROW_SCOPE", 413)
    if group_page and group_page * 20 >= len(groups):
        stale()
    summary.update(
        groups=groups[group_page * 20 : group_page * 20 + 20],
        group_page=group_page,
        group_pages=max(1, (len(groups) + 19) // 20),
    )
    times = sorted(r["at"] for r in rows if r.get("at"))
    if times:
        summary.update(earliest=times[0], latest=times[-1])
    receipt["turn"] = tid
    receipt["digest"] = sha(encoded(rows))
    initial = "receipt" not in result
    if not initial and receipt != result["receipt"]:
        stale()
    if page and page * PAGE >= len(rows):
        stale()
    if detail is not None and page * PAGE + detail >= len(rows):
        stale()
    if (group_page or page or detail is not None) and "receipt" not in result:
        stale()
    snapshot(jobs, s, token, pin)
    selected = rows[page * PAGE : (page + 1) * PAGE]
    for index, row in enumerate(selected):
        row.pop("source", None)
        if index != detail:
            row.pop("evidence")
    return dict(
        **summary,
        rows=selected,
        page=page,
        pages=max(1, (len(rows) + PAGE - 1) // PAGE),
        version=VERSION,
        current=pin["current"],
    ), receipt
