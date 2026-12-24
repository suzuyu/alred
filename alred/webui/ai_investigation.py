"""Explicit diagnostic attachments for a single authorized saved Health row."""

from datetime import datetime
import hashlib
import hmac
import json
from pathlib import PurePosixPath
import re
import time

import ijson

from . import ai_health
from .ai_store import denied, unseal, key as store_key
from .ai_profiles import SANITIZED_MATERIALS
from .ai_health_fields import describe
from .artifact_views import resolve, verified
from .checklist_findings import diagnostics
from .checklist_triage import PORT, Triage, observe
from .config import WebUIError
from .saved_insights import metadata, verified_health
from .saved_results import ScopedResults


def validate_selection(jobs, db, actor, s, spec, body):
    fields = set(body.materials)
    if (
        bool(body.baseline) != ("past" in fields)
        or bool(body.answer_turn) != ("previous" in fields)
        or len(fields) != len(body.materials)
    ):
        denied("AI_INVALID_INPUT", 422)
    if body.related_ref or body.related_devices:
        if (
            not body.related_ref or body.related_ref in body.refs or body.row_ref
            or not body.related_devices or not fields & SANITIZED_MATERIALS
            or len(set(body.related_devices)) != len(body.related_devices)
            or len(body.related_devices) + len(body.evidence_devices) > 128
        ):
            denied("AI_INVALID_INPUT", 422)
    if fields & SANITIZED_MATERIALS:
        if not spec[2]._sanitized_evidence or (body.row_ref and body.devices):
            denied("AI_DISCLOSURE_DENIED", 422)
        if len(set(body.evidence_devices)) != len(body.evidence_devices):
            denied("AI_INVALID_INPUT", 422)
    elif body.evidence_devices or body.evidence_page != 1:
        denied("AI_INVALID_INPUT", 422)
    if body.evidence_commands:
        from .ai_saved_evidence import SHOW

        if ("sanitized_show" not in fields or not set(body.evidence_commands) <= set(SHOW)
                or len(set(body.evidence_commands)) != len(body.evidence_commands)):
            denied("AI_INVALID_INPUT", 422)
    if not fields:
        return None
    level = body.health_level or 0
    if (
        body.purpose != "investigate"
        or not body.row_ref and (
            not body.devices or len(set(body.devices)) != len(body.devices)
            or not fields & SANITIZED_MATERIALS
            or fields - SANITIZED_MATERIALS - {"counters", "previous"}
            or body.answer_turn and body.answer_turn != body.parent_turn
        )
        or len(body.refs) != 1
        or not spec[2]._diagnostics
        or not 2 <= level <= spec[2]._health
        or not {"values", "interface", "category"} <= set(body.health_fields)
        or fields - {"counters", "past"}
        and (level != 4 or "names" not in body.health_fields)
        or len(fields & {"port_config", "config", "sanitized_config", "related_config"}) > 1
        or {"show", "sanitized_show"} <= fields
        or {"logging", "sanitized_logging"} <= fields
    ):
        denied("AI_DISCLOSURE_DENIED", 422)
    if body.answer_turn:
        return previous_answer(jobs, db, actor, s, body)


def parent_thread(jobs, db, actor, s, body, draft):
    """Link the UI thread only. No prior message is added to the prompt."""
    from . import ai_turns, ai_history

    if body.purpose == "survey" or (
        body.answer_turn and body.answer_turn != body.parent_turn
    ):
        denied("AI_STALE", 409)
    if draft is not None:
        row = ai_history.fetch(jobs.store, db, s.user, body.parent_turn)
        if (
            draft.get("parent_turn") != body.parent_turn
            or draft["project"] != s.project
            or draft["scope"] != s.scope
            or draft["model"] != body.model_id
            or draft["purpose"] != body.purpose
            or set(draft["devices"]) != set(body.devices)
            or draft["refs"] != body.refs
            or draft["parent_row"] != body.row_ref
            or draft["parent_revision"] != row["revision"]
        ):
            denied("AI_STALE", 409)
        return draft["thread"], draft.get("parent_manual")
    job, turn, c, prior, _ = ai_turns.load(jobs, db, body.parent_turn, actor)
    selection = ai_turns.selection(jobs.store, c)
    if (
        job["state"] != "succeeded"
        or not turn["answer"]
        or prior != s
        or set(selection["devices"]) != set(body.devices)
        or any(
            selection.get(k) != getattr(body, k)
            for k in ("model_id", "purpose", "refs", "row_ref")
        )
    ):
        denied("AI_STALE", 409)
    previous = unseal(jobs.store, ai_turns.context(c, turn["preview"]), turn["body"])
    return selection.get("thread", c["id"]), previous["data"].get("manual")


def previous_answer(jobs, db, actor, s, body):
    from . import ai_turns
    from .ai_disclosure import TEMPLATES, validate

    job, turn, c, prior, _ = ai_turns.load(jobs, db, body.answer_turn, actor)
    selected = ai_turns.selection(jobs.store, c)
    if (
        job["state"] != "succeeded"
        or not turn["answer"]
        or s.binding != prior.binding
        or any(
            selected.get(k) != getattr(body, k)
            for k in (
                "model_id",
                "purpose",
                "refs",
                "row_ref",
                "health_level",
                "baseline",
            )
        )
        or set(selected.get("health_fields", [])) != set(body.health_fields)
        or set(selected.get("materials", [])) - set(body.materials)
        or selected.get("related_ref") != body.related_ref
        or selected.get("related_devices", []) != body.related_devices
        or selected.get("evidence_devices", []) != body.evidence_devices
        or selected.get("evidence_commands", []) != body.evidence_commands
        or selected.get("focus") != body.focus
        or set(selected.get("devices", [])) != set(body.devices)
        or body.row_ref and selected.get("evidence_page", 1) != body.evidence_page
    ):
        denied("AI_STALE", 409)
    preview = unseal(jobs.store, ai_turns.context(c, turn["preview"]), turn["body"])
    template = preview["template_id"]
    if template in ("causes", "next_checks") or (not body.row_ref and template == "investigate"):
        question = TEMPLATES[template]
    elif template is None and (selected.get("local_followup") or selected.get("local_investigation")):
        question = validate(preview["question"], multiline=True, chat_question=True)
    else:
        denied("AI_STALE", 409)
    answer = unseal(jobs.store, ai_turns.context(c, turn["id"]), turn["answer"])
    from .ai_provider import reviewed_answer

    answer = reviewed_answer(c["purpose"], answer)
    # Never accept browser-supplied history, transitive attachments or citations.
    result = {"質問": question}
    for k, label in (
        ("hypothesis", "推定"),
        ("suggestion", "提案"),
        ("unknown", "未確認"),
    ):
        text = " ".join(answer[k].split())
        if text:
            if re.search(
                r"(?i)-----|community|認証|鍵情報|暗証|パスフレーズ|cookie|[a-z0-9_+/=-]{20}",
                text,
            ):
                denied("AI_DISCLOSURE_DENIED", 422)
            result[label] = validate(text)
    return result


COMMANDS = {
    "show interface": "show",
    "show interface counters errors non-zero": "show",
    "show interface counters errors": "show",
    "show logging": "logging",
    "show running-config": "config",
}
# Only bounded, whole-line grammars. Untrusted free text (including descriptions,
# banner delimiters, auth material and arbitrary syslog bodies) is never copied.
CONFIG_PORT = re.compile(
    r"(?:no )?(?:shutdown|switchport|switchport mode (?:trunk|access)|"
    r"switchport (?:access vlan|trunk (?:native|allowed) vlan) [0-9,-]{1,80}|"
    r"mtu [0-9]{3,5}|speed (?:auto|[0-9]{2,7})|duplex (?:auto|full|half)|"
    r"channel-group [0-9]{1,5} mode (?:active|passive|on)|"
    r"ip address [0-9.]{7,15}/[0-9]{1,2})"
)
CONFIG_SYSTEM = re.compile(
    r"(?:no )?feature (?:bgp|ospf|vpc|lldp|lacp|interface-vlan|nv overlay|vn-segment-vlan-based)"
    r"|ntp server [0-9.]{7,15}(?: prefer)?|router bgp [0-9.]{1,11}|vlan [0-9,-]{1,80}"
)
MULTILINE = re.compile(
    r"(?im)^[ \t]*(?:banner|crypto|certificate|key chain|key-string|tclsh|macro|event manager|"
    r"alias|python|scheduler|-----|ssh key|.*PRIVATE KEY)|\\[ \t]*$"
)
PORT_NAME = r"(?:Eth(?:ernet)?|Po|port-channel|mgmt)[0-9]{1,6}(?:/[0-9]{1,6}){0,3}"
STATE = re.compile(
    rf"({PORT_NAME}) is (?:up|down|administratively down)(?: \((?:notconnect|Link not connected|Administratively down)\))?"
)
METRIC = re.compile(
    r"(?:MTU [0-9]{1,6} bytes(?:, BW [0-9]{1,12} Kbit(?:, DLY [0-9]{1,9} usec)?)?|[0-9]{1,20} (?:input errors|CRC|output errors|input discard|output discard)(?: +[0-9]{1,20} (?:CRC|frame|overrun|ignored|input errors|output errors|collisions|deferred|lost carrier|no carrier|babble|late collision))*)"
)
LOG = re.compile(
    rf"(?:[0-9]{{4}} [A-Za-z]{{3}} +[0-9]{{1,2}} [0-9:]{{8}}(?:\.[0-9]{{1,6}})? )?(?:[a-zA-Z0-9_.-]{{1,63}} )?(%ETHPORT-[0-7]-IF_(?:UP|DOWN_LINK_FAILURE|DOWN_ADMIN_DOWN): Interface ({PORT_NAME}) is (?:up|down)(?: \((?:Link failure|Administratively down)\))?)"
)


def canonical(port):
    return port.lower().replace("ethernet", "eth").replace("port-channel", "po")


def extract(command, text, ports, full=False):
    if MULTILINE.search(text) or re.search(r"[\x00-\x08\x0b-\x1f\x7f]", text):
        return []
    out = []
    port = None
    heading = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if len(raw) > 512:
            port = heading = None
            continue
        if command == "show running-config":
            if not raw[0].isspace():
                port = None
                if line.startswith("interface ") and PORT.fullmatch(line[10:]):
                    if full or canonical(line[10:]) in ports:
                        port = line[10:]
                        out.append(line)
                elif full and CONFIG_SYSTEM.fullmatch(line):
                    out.append(line)
            elif port and CONFIG_PORT.fullmatch(line):
                out.append("  " + line)
        elif command == "show logging":
            event = LOG.fullmatch(line)
            if event and (not ports or canonical(event[2]) in ports):
                out.append(event[1])
        elif command == "show interface":
            if not raw[0].isspace():
                state = STATE.fullmatch(line)
                port = (
                    state[1]
                    if state and (not ports or canonical(state[1]) in ports)
                    else None
                )
                if port:
                    out.append(line)
            elif port and METRIC.fullmatch(line):
                out.append("  " + line)
        elif command in COMMANDS:
            from .checklist_triage import COUNTERS

            words = line.split()
            if words[0] in {"Port", "Interface"}:
                heading = (
                    words[1:]
                    if 1 < len(words) <= 20
                    and all(v.lower() in COUNTERS for v in words[1:])
                    else None
                )
            elif (
                heading
                and len(words) == len(heading) + 1
                and PORT.fullmatch(words[0])
                and (not ports or canonical(words[0]) in ports)
                and all(re.fullmatch("[0-9]{1,20}", n) for n in words[1:])
            ):
                out.append(
                    words[0]
                    + " "
                    + " ".join(k + " " + n for k, n in zip(heading, words[1:]))
                )
    return out


def excerpt(reader, s, job, manifest, fabric, host, ref, ports, full, *, sanitized=False, focus=None, problems=None, excerpt_version=1):
    def unavailable(reason):
        if problems is not None:
            problems.append(reason)
        return []

    def project(text):
        if sanitized:
            from .ai_saved_evidence import sanitize

            lines = sanitize(text, host, ref["command"], ports, full, focus=focus,
                             excerpt_version=excerpt_version, problems=problems)
            if not lines and not problems:
                return unavailable("抽出対象なし・秘密値除去を確認できません")
            return lines
        return extract(ref["command"], text, ports, full)

    name = PurePosixPath(ref.get("file") or "").name
    prefix = f"fabrics/{fabric}/" if fabric else ""
    if (
        not name
        or ref.get("host", host) != host
        or ref.get("status", "success") != "success"
    ):
        return []
    standalone = (
        ref["command"] == "show running-config"
        and name == f"{host}_run.txt"
        and ref.get("output_start_line") is None
        and ref.get("output_end_line") is None
    )

    def source_path(path):
        parts = PurePosixPath(path).parts
        if ".." in parts or not path.startswith(prefix) or parts[-1:] != (name,):
            return False
        if standalone:
            return parts[-2:] == ("config", name)
        return "raw" in parts and (
            parts[-3:] == (host, "commands", name)
            or parts[-2:] == (host, name)
            or name == f"{host}_shows.log"
        )

    entries = [
        f
        for f in manifest["files"]
        if source_path(f["path"]) and f["sha256"] == ref.get("sha256")
    ]
    if len(entries) > 1:
        # Health before publishes a second copy outside attempts/. Only the
        # exact attempt-relative provenance can disambiguate identical bytes.
        path = PurePosixPath(ref["file"])
        tail = path.parts
        if ".." not in tail and tail.count("attempts") == 1:
            i = tail.index("attempts")
            if i >= 2 and tail[i - 2:i] == ("health", "before") and len(tail) > i + 3:
                suffix = tail[i - 2:]
                entries = [e for e in entries if PurePosixPath(e["path"]).parts[-len(suffix):] == suffix]
    if len(entries) != 1:
        return unavailable("原本の場所またはハッシュを一意に照合できません")
    entry = entries[0]
    if (
        entry["size"] > 16 * 1024**2
        or sum(f["id"] == entry["id"] for f in manifest["files"]) != 1
    ):
        return unavailable("原本のサイズまたは ID を確認できません")
    start, end = ref.get("output_start_line"), ref.get("output_end_line")
    if not standalone and not (
        type(start) is int and type(end) is int and 0 < start <= end <= 500000
    ):
        if excerpt_version == 3 and type(start) is int and type(end) is int:
            if 0 < end == start - 1:
                return unavailable("保存された出力が 0 行です")
            if 0 < start <= end and end > 500000:
                return unavailable("出力の行範囲が読取上限を超えています")
        return unavailable("出力の行範囲が不明です")
    _, _, _, current, path = resolve(reader, s, job, entry["id"])
    if current != entry:
        denied("AI_STALE", 409)
    with verified(reader, s, job, path, entry) as stream:
        if standalone:
            if entry["size"] > 4 * 1024**2:
                return []
            try:
                text = stream.read().decode("utf-8").replace("\r\n", "\n")
            except UnicodeError:
                return []
            return project(text)
        lines = bytearray()
        for index in range(1, end + 1):
            line = stream.readline(65537)
            if not line or len(line) > 65536:
                return []
            if index >= start:
                lines.extend(line)
                if len(lines) > 4 * 1024**2:
                    return []
        try:
            text = lines.decode("utf-8").replace("\r\n", "\n")
        except UnicodeError:
            return []
    return project(text)


def read(reader, s, row, source, position=None, identity=None, collect=None, identity_map=None, check_identities=None):
    with verified_health(reader, s, row["job"], row["artifact"]) as (
        payload,
        result,
        manifest,
        entry,
        stream,
    ):
        source["target_binding"] = ai_health.target_binding(
            store_key(reader.jobs.store), s, payload
        )
        groups = payload.get("fabric_groups")
        ids = ScopedResults.listing_metadata(reader, payload, result)["fabric_ids"]
        fabric = row.get("fabric") if groups else ids[0] if len(ids) == 1 else None
        if groups and not entry["path"].startswith(f"fabrics/{fabric}/"):
            denied("AI_STALE", 409)
        deadline = time.monotonic() + 10
        meta = metadata(stream, deadline)
        stream.seek(0)
        triage = Triage(payload, fabric)
        if identity_map is not None and fabric:
            for host, device in triage.targets.items():
                if isinstance(device, str) and device and triage.unique[device] == 1:
                    identity_map[host] = (fabric, device)
        checks = []
        selected = None
        for i, check in enumerate(ijson.items(stream, "checks.item")):
            if time.monotonic() > deadline or i >= 10000:
                denied("AI_NARROW_SCOPE", 422)
            triage.add(i, check, meta["profile_sha256"])
            if collect is not None:
                collect(i, check)
            if (
                i == position
                or identity is not None
                and triage.identities.get(i) == identity
            ):
                selected = check
            if identity is None:
                refs = check.get("evidence")
                checks.append(
                    (
                        host_of(check),
                        refs if isinstance(refs, list) else [],
                        diagnostics(check),
                    )
                )
        if check_identities is not None:
            check_identities.update(triage.identities)
        if identity is not None:
            found = [i for i, v in triage.identities.items() if v == identity]
            if len(found) != 1:
                denied("AI_INCOMPLETE", 409)
            position = found[0]
        if selected is None:
            denied("AI_STALE", 409)
        key = triage.identities.get(position)
        if not key or list(triage.identities.values()).count(key) != 1:
            key = None
        return selected, checks, manifest, key, meta.get("completed_at")


def host_of(row):
    return row.get("host") or row.get("device")


def linked(checks, host, ports):
    links = []
    hosts = {name for name, _, _ in checks}
    for name, _, records in checks:
        if name != host:
            continue
        for d in records:
            local, peer = d["local"], d["observed"]
            if (
                not local
                or not peer
                or local["node"] != host
                or not PORT.fullmatch(local["interface"])
                or not PORT.fullmatch(peer["interface"])
            ):
                continue
            if ports and canonical(local["interface"]) not in ports:
                continue
            if peer["node"] in hosts and describe(
                {"host": peer["node"], "check_id": ""}
            ).get("host"):
                links.append([local["interface"], peer["node"], peer["interface"]])
    return links[:16]


def attach(jobs, s, selection, item, sent, source, salt, pinned, *, question="", summary=None):
    reader = ai_health.SavedAccess(jobs, s.project, s.scope, sensitive=True)
    source["diagnostics"] = True
    fields = set(selection["materials"])
    level = selection["health_level"]
    names = level >= 3 and "names" in selection["health_fields"]
    selected, checks, manifest, identity, completed = read(
        reader, s, item, source, position=item["position"]
    )
    host = host_of(selected)
    extra = {}

    def readings(row):
        facts = observe(row)
        values = []
        for port, name, value, basis in facts.get("counters", []):
            if not names:
                port = (
                    "IF-"
                    + hmac.digest(
                        salt.encode(), (item["device"] + ":" + port).encode(), "sha256"
                    ).hex()[:10]
                )
            values.append([port, name, value, basis])
        return {"値": values, "一部省略": bool(facts.get("incomplete"))}

    if "counters" in fields:
        extra["ポート別カウンター"] = readings(selected)
    if "past" in fields:
        ref = selection["baseline"]
        refresh = selection.get("refresh_results", False)
        job, fabric, _ = ai_health.lookup(jobs, s, ref, pinned=pinned, refresh=refresh)
        if not identity or job == item["job"]:
            denied("AI_INCOMPLETE", 409)
        rows = ai_health.checklist(jobs, s, ref, pinned=pinned, detailed=True, refresh=refresh)
        base = dict(job=job, ref=ref, fabric=fabric, artifact=rows[0]["artifact"])
        prior, _, _, _, when = read(reader, s, base, base, identity=identity)
        a, b = (datetime.fromisoformat(x) if x else None for x in (when, completed))
        if not a or not b or not a.tzinfo or not b.tzinfo or a >= b:
            denied("AI_INCOMPLETE", 409)
        source["baseline"] = base
        past = {"判定": prior["result"]}
        if "counters" in fields:
            past["カウンター"] = readings(prior)
        old = observe(prior)
        if old.get("values"):
            past["測定値"] = old["values"]
        extra["過去の同一検査"] = past
    if "previous" in fields:
        extra["前の質問と回答"] = selection["prior_answer"]
    obs = observe(selected)
    ports = {canonical(v[0]) for v in obs.get("counters", [])}
    if obs.get("interface"):
        ports.add(canonical(obs["interface"]))
    if "neighbor" in fields:
        extra["LLDP 観測先"] = linked(checks, host, ports)
    kinds = fields & {"show", "logging", "config", "port_config"}
    if kinds:
        raw = {}
        for name, refs, _ in checks:
            if name != host:
                continue
            for ref in refs:
                if (
                    not isinstance(ref, dict)
                    or not isinstance(ref.get("command"), str)
                    or not isinstance(ref.get("file"), str)
                ):
                    continue
                command = ref["command"]
                kind = COMMANDS.get(command)
                if kind not in kinds and not (
                    kind == "config" and "port_config" in kinds
                ):
                    continue
                key = tuple(
                    ref.get(k)
                    for k in ("file", "sha256", "output_start_line", "output_end_line")
                )
                if isinstance(key[1], str) and all(
                    v is None or type(v) is int for v in key[2:]
                ):
                    raw.setdefault(command, {})[key] = ref
        for command, choices in raw.items():
            if len(choices) == 1:
                lines = excerpt(
                    reader,
                    s,
                    item["job"],
                    manifest,
                    item.get("fabric"),
                    host,
                    next(iter(choices.values())),
                    ports,
                    "config" in kinds,
                )
                if lines:
                    extra[command] = lines
    if fields & SANITIZED_MATERIALS:
        from .ai_saved_evidence import paginate

        used = len(json.dumps(dict(items=[sent], summary=summary, extra=extra), ensure_ascii=False).encode())
        budget = selection["input_bytes"] - 3700 - used - len(json.dumps(question, ensure_ascii=False).encode())
        page = paginate(reader, s, item, selection, checks, manifest, host, ports, extra, budget)
        sent["materials"] = extra
        return page
    if not any(
        (bool(x["値"]) if isinstance(x, dict) and "値" in x else bool(x))
        for x in extra.values()
    ):
        raise WebUIError(
            "AI_MATERIAL_UNAVAILABLE",
            "選んだ資料に送信できる記録がありません。原本の有無・対応形式・選択項目を確認してください。",
            422,
        )
    if (
        len(json.dumps(extra, ensure_ascii=False).encode())
        > selection["input_bytes"] - 3700
    ):
        raise WebUIError(
            "AI_LIMIT",
            "追加資料が入力上限を超えます。送信項目を減らしてください。",
            422,
        )
    sent["materials"] = extra
