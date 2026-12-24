"""Explicit L4 evidence from authorized Checklists. No command execution."""

from collections import defaultdict
from datetime import datetime
import json
import re
import unicodedata

from ..collection_catalog import CatalogError
from ..collection_export import sanitize_log
from ..config_body import ConfigBodyError, NORMALIZER_VERSION, project_config
from ..secret_scan import SecretScanLimitError
from . import ai_health
from .ai_health_fields import describe
from .ai_investigation import (
    COMMANDS,
    MULTILINE,
    canonical,
    excerpt,
    host_of,
    linked,
    observe,
    read,
)
from .ai_store import denied, key
from .config import WebUIError

ROW_SHOW = tuple(cmd for cmd, kind in COMMANDS.items() if kind == "show") + (
    "show interface status",
    "show ip interface brief",
    "show ip interface brief vrf all",
    "show interface counters table",
    "show bgp l2vpn evpn summary",
    "show ntp peer-status",
    "show ntp peers",
    "show ntp status",
    "show version",
)
OSPF_SHOW = ("show ip ospf neighbors", "show ip ospf interface", "show ip route ospf", "show bfd neighbors vrf all")
SHOW = ROW_SHOW + OSPF_SHOW + (
    "show inventory",
    "show lldp neighbors detail",
    "show ip route summary vrf all",
    "show bgp ipv4 unicast summary vrf all",
    "show bgp ipv6 unicast summary vrf all",
    "show bgp l2vpn evpn",
    "show bgp vrf all ipv4 unicast",
    "show bgp vrf all ipv6 unicast",
    "show nve interface",
    "show nve peers",
    "show nve vni",
    "show nve vni ingress-replication",
    "show environment",
    "show port-channel summary",
    "show vpc brief",
)
GROUPS = {
    "sanitized_config": ("show running-config",),
    "related_config": ("show running-config",),
    "sanitized_show": SHOW,
    "sanitized_logging": ("show logging",),
}
# Free text that resembles authentication material cannot be safely classified
# by line alone. Never send such a document, even after export sanitization.
UNSAFE = re.compile(
    r"(?i)\b(?:password|passwd|secret|token|community|bearer|private[- ]key|"
    r"api[-_ ]?key|key-string|keyring|authentication-key|credentials?|authorization)\b"
    r"|(?:^|\s)(?:username|snmp-server user|radius-server key|tacacs-server key)\s"
    r"|://\S+@|\b(?:cookie|passphrase|key|auth|priv)\s*[=: ]\s*\S"
)
COMMON = re.compile(
    r"^(?:feature |no feature |vrf context |router |spanning-tree |ip route |ntp )"
)


# Only complete non-secret directives, never keys, account lines or free text.
# Preserve section boundaries when omitting a top-level directive.
_NXOS_METADATA = re.compile(
    r"(?m)^(?:(?:ssh key rsa [0-9]{3,5}|(?:no )?password strength-check)"
    r"|([ \t]+)send-community(?: extended| both)?)[ \t]*$"
)


def _omit_metadata(text):
    return _NXOS_METADATA.sub(r"\1! omitted", text)


def _ospf_fields(lines):
    """Only disclose typed P2P fields if an unrelated section trips the extra guard."""
    from ..ospf_review import config, port

    selected = []
    seen = set()
    block = None
    blocks = []
    for line in lines:
        if block is not None and line.startswith("! REDACTED "):
            # A replacement can hide indentation and split a port section.
            return []
        if line and not line[0].isspace():
            block = [line] if line.startswith("interface ") else None
            if block is not None:
                blocks.append(block)
        elif block is not None:
            block.append(line)
    for section in blocks:
        name = port(section[0][10:].strip())
        if not name:
            continue
        if name in seen:
            return []
        seen.add(name)
        if not any(line.strip().startswith("ip router ospf ") for line in section):
            continue
        if any(line.strip() == "shutdown" for line in section):
            continue
        if UNSAFE.search("\n".join(section)) or not config(section, name):
            return []
        selected.append("interface " + name)
        for line in section[1:]:
            value = line.strip()
            if not value.startswith(("ip router ospf", "ip address", "ip ospf", "mtu")):
                continue
            if not re.fullmatch(
                r"ip router ospf [A-Za-z0-9_.-]{1,32} area [0-9.]{1,15}"
                r"|ip address [0-9.]{7,15}/31|ip ospf network point-to-point"
                r"|ip ospf (?:hello|dead)-interval [1-9][0-9]{0,4}"
                r"|ip ospf bfd|mtu [0-9]{1,5}", value,
            ):
                return []
            selected.append("  " + value)
    return [] if UNSAFE.search("\n".join(selected)) else selected


def sanitize(text, host, command, ports, full, *, focus=None, excerpt_version=2, problems=None):
    def reject(reason):
        if problems is not None:
            problems.append(reason)
        return []

    config = command == "show running-config"
    revised = config and excerpt_version in (2, 3)
    # NX-OS tables contain dash-only dividers. Keep rejecting PEM headers
    # and all other multiline delimiters, even when surrounded by dividers.
    if command != "show running-config":
        text = re.sub(r"(?m)^[ \t]*-{5,}[ \t]*$", "", text)
    generic = "空の出力・未対応形式または複数行の保護対象"
    if not text.strip():
        return reject("出力が空です" if excerpt_version == 3 else generic)
    if any(
        c not in "\n\t"
        and (unicodedata.category(c).startswith("C") or c in "\u2028\u2029")
        for c in text
    ):
        return reject("出力に制御文字があります" if excerpt_version == 3 else generic)
    if MULTILINE.search(_omit_metadata(text) if revised else text):
        return reject("複数行の保護対象があります" if excerpt_version == 3 else generic)
    if command not in {*SHOW, "show logging", "show running-config"}:
        return reject(generic)
    raw = text.encode("utf-8")
    try:
        if config:
            # Always verify and scan the original bytes, including omitted lines.
            projection = project_config(raw, hostname=host, mode="sanitized")
            clean = projection.content.decode("utf-8")
            if revised and projection.normalizer_version == NORMALIZER_VERSION:
                clean = _omit_metadata(clean)
            elif MULTILINE.search(text):
                return reject("複数行の保護対象")
        else:
            clean = sanitize_log(raw, host).decode("utf-8")
    except (ConfigBodyError, CatalogError, SecretScanLimitError, UnicodeError):
        return reject("原本の形式または秘密値の除去を確認できません")
    lines = clean.splitlines()
    if UNSAFE.search(clean) or MULTILINE.search(clean):
        if (
            excerpt_version == 3 and config and focus == "ospf" and not full
            and projection.normalizer_version == NORMALIZER_VERSION
            and not MULTILINE.search(clean)
            and [v.split()[1:] for v in lines if v.startswith("hostname ")] == [[host]]
        ):
            fields = _ospf_fields(lines)
            if fields:
                return fields
        return reject("除去後の抜粋に保護対象の可能性があります")
    if config:
        names = [line.split()[1:] for line in lines if line.startswith("hostname ")]
        if names and names != [[host]]:
            return reject("保存された機器名と一致しません")
    if not config or full:
        return lines
    if focus == "ospf":
        # Include only OSPF ports, preserving section boundaries and explicit settings.
        blocks = []
        block = None
        for line in lines:
            if line and not line[0].isspace():
                block = [line] if line.startswith("interface ") else None
                if block is not None:
                    blocks.append(block)
            elif block is not None and line.strip().startswith((
                "ip address ", "ip ospf ", "ip router ospf ", "vrf ", "mtu ", "shutdown",
                "no ip ospf", "ip unnumbered", "inherit ",
            )):
                block.append(line)
        return [v for b in blocks if any("ip router ospf " in v for v in b) for v in b]
    if not ports:
        prefix = {
            "bgp": ("router bgp ", "feature bgp"),
            "ntp": ("ntp ", "feature ntp"),
            "evpn": ("evpn", "router bgp ", "interface nve", "feature nv overlay"),
            "vpc": ("vpc domain ", "feature vpc", "interface port-channel"),
            "lldp": ("feature lldp", "lldp ", "interface "),
        }.get(focus)
        if not prefix:
            return []
        selected = []
        include = False
        for line in lines:
            if line and not line[0].isspace():
                include = line.startswith(prefix)
            if include and (
                focus != "lldp"
                or line.strip().startswith(
                    ("interface ", "description ", "lldp ", "feature lldp")
                )
            ):
                selected.append(line)
        return selected
    selected = []
    include = found = False
    for line in lines:
        if line and not line[0].isspace():
            is_port = (
                line.startswith("interface ") and canonical(line[10:].strip()) in ports
            )
            include = is_port or bool(COMMON.match(line))
            found |= is_port
        if include:
            selected.append(line)
    return selected if found else []


def targets(reader, s, item, checks, host, ports):
    if not describe({"host": host, "check_id": ""}).get("host"):
        denied("AI_MATERIAL_UNAVAILABLE", 422)
    peers = defaultdict(set)
    for _, name, port in linked(checks, host, ports):
        if ports:
            peers[name].add(canonical(port))
    secret = key(reader.jobs.store)
    return {
        ai_health.handle(secret, s, "evidence", item["ref"], item["row_ref"], name): (
            name,
            peers.get(name, set()),
        )
        for name in sorted(
            {name for name, _, _ in checks if name != host and isinstance(name, str)}
        )
        if describe({"host": name, "check_id": ""}).get("host")
    }


def choices(jobs, s, item):
    if item["status"] not in {"FAIL", "WARN"}:
        denied("AI_INVALID_INPUT", 422)
    reader = ai_health.SavedAccess(jobs, s.project, s.scope, sensitive=True)
    source = dict(item, diagnostics=True)
    selected, checks, _, _, _ = read(reader, s, item, source, position=item["position"])
    host = host_of(selected)
    obs = observe(selected)
    ports = {canonical(v[0]) for v in obs.get("counters", [])}
    if obs.get("interface"):
        ports.add(canonical(obs["interface"]))
    available = targets(reader, s, item, checks, host, ports)
    with jobs.store.read_snapshot() as db:
        ai_health.confirm_sources(jobs, db, s, [source])
    return dict(
        host=host,
        devices=[
            dict(id=ident, name=name, peer=bool(port))
            for ident, (name, port) in available.items()
        ],
    )


def documents(reader, s, item, selection, checks, manifest, host, ports):
    available = targets(reader, s, item, checks, host, ports)
    ids = selection["evidence_devices"]
    if not set(ids) <= available.keys():
        denied("AI_STALE", 409)
    selected = {host: ports, **dict(available[i] for i in ids)}
    yield from selected_documents(
        reader, s, item, selection, checks, manifest, selected
    )


def references(checks):
    refs = defaultdict(dict)
    for name, entries, _ in checks:
        for ref in entries:
            if not isinstance(ref, dict) or not isinstance(ref.get("file"), str):
                continue
            cmd = ref.get("command")
            if (
                cmd not in (*SHOW, "show logging", "show running-config")
                or ref.get("host", name) != name
            ):
                continue
            if ref.get("status", "success") != "success":
                continue
            identity = tuple(
                ref.get(k)
                for k in ("sha256", "output_start_line", "output_end_line", "file")
            )
            if isinstance(identity[0], str) and all(
                v is None or type(v) is int for v in identity[1:3]
            ):
                refs[name, cmd][identity] = ref
    return refs


def selected_documents(
    reader,
    s,
    item,
    selection,
    checks,
    manifest,
    selected,
    origins=None,
    problems=None,
    prefix="",
):
    refs = references(checks)
    total = 0

    def missing(title, reason):
        if problems is not None:
            problems[prefix + title] = reason
        return title, []

    for name, selected_ports in selected.items():
        for group, commands in GROUPS.items():
            if group not in selection["materials"]:
                continue
            matched = False
            if group == "sanitized_show":
                commands = selection.get("evidence_commands") or (
                    ROW_SHOW if selection.get("row_ref") else tuple(cmd for cmd in SHOW if cmd not in OSPF_SHOW)
                )
            for cmd in commands:
                records = refs.get((name, cmd))
                if not records:
                    if group == "sanitized_show" and selection.get("evidence_commands"):
                        yield missing(name + " ／ " + cmd, "保存時の参照なし")
                        matched = True
                    continue
                matched = True
                lines = []
                issues = []
                if len(records) == 1:
                    lines = excerpt(
                        reader,
                        s,
                        item["job"],
                        manifest,
                        item.get("fabric"),
                        name,
                        next(iter(records.values())),
                        selected_ports,
                        group != "related_config",
                        sanitized=True,
                        problems=issues,
                        excerpt_version=selection.get("excerpt_version", 1),
                        focus=selection.get("focus")
                        if selection.get("scoped") or name in (origins or ()) or selection.get("focus") == "ospf"
                        else None,
                    )
                if not lines:
                    yield missing(
                        name + " ／ " + cmd,
                        issues[0]
                        if issues
                        else (
                            "複数の参照があります"
                            if len(records) > 1
                            else "出力形式または容量を確認してください"
                        ),
                    )
                    continue
                total += sum(len(v.encode()) + 1 for v in lines)
                if total > 8 * 1024**2:
                    denied("AI_NARROW_SCOPE", 422)
                yield name + " ／ " + cmd, lines
            if not matched:
                yield missing(
                    name
                    + " ／ "
                    + ("show" if group == "sanitized_show" else commands[0]),
                    "保存時の参照なし",
                )


def compact_lldp(lines):
    """Keep all endpoints and stanza boundaries from already sanitized LLDP."""
    selected = []
    for line in lines:
        if not line.strip():
            if selected and selected[-1]:
                selected.append("")
        elif line.partition(":")[0].strip() in {"Local Port id", "System Name", "Port id"}:
            selected.append(line)
    return selected or lines


def wire_size(value):
    # Tool output is JSON embedded in the provider request JSON string.
    return len(
        json.dumps(json.dumps(value, ensure_ascii=False), ensure_ascii=False).encode()
    )


def split_documents(docs, page, budget):
    """One page only, retaining provenance and original sanitized line order."""
    missing = []
    selected = {}
    used = count = 0
    for title, lines in docs:
        if not lines:
            missing.append(title)
            continue
        overhead = wire_size(title) + 28
        start = 1
        for i, line in enumerate(lines, 1):
            cost = wire_size(line) + 2
            if cost + overhead > budget:
                raise WebUIError(
                    "AI_LIMIT",
                    "資料の 1 行が入力枠を超えます。資料や質問を絞ってください。",
                    422,
                )
            if not count or used + cost + (overhead if i == 1 else 0) > budget:
                count += 1
                used = 0
                start = i
            if i == start:
                used += overhead
            used += cost
            if count == page:
                selected.setdefault(f"{title} ／ {start} 行目から", []).append(line)
    if not count:
        raise WebUIError(
            "AI_MATERIAL_UNAVAILABLE",
            "選択した資料を取得できないか、秘密値の除去を確認できません。資料を選び直してください。",
            422,
        )
    if count > 10000:
        denied("AI_NARROW_SCOPE", 422)
    if page > count:
        denied("AI_INVALID_INPUT", 422)
    return selected, dict(
        page=page, pages=count, missing=missing, bytes=wire_size(selected)
    )


def paginate(reader, s, item, selection, checks, manifest, host, ports, extra, budget):
    docs = documents(reader, s, item, selection, checks, manifest, host, ports)
    selected, meta = split_documents(docs, selection["evidence_page"], budget - 192)
    extra["秘密値除去版"] = selected
    extra["送信部分"] = (
        f"{meta['page']} / {meta['pages']}（取得不可 {len(meta['missing'])} 件）"
    )
    return meta


def additional_ids(reader, s, item, checks):
    secret = key(reader.jobs.store)
    return {
        ai_health.handle(secret, s, "additional", item["ref"], name): name
        for name in sorted({host for host, _, _ in checks if isinstance(host, str)})
        if describe({"host": name, "check_id": ""}).get("host")
    }


def comparison_candidate(jobs, s, query):
    """Return opaque references only. Never use a PASS as proof of recovery."""
    reader = ai_health.SavedAccess(jobs, s.project, s.scope, sensitive=True)
    sources = []
    wanted = set(query.devices)
    if len(wanted) != len(query.devices) or len(set(query.candidates)) != len(query.candidates):
        denied("AI_INVALID_INPUT", 422)

    def sample(ref, names=None):
        rows = ai_health.checklist(jobs, s, ref, refresh=True)
        source = dict(rows[0], diagnostics=True)
        identities = {}
        results = defaultdict(list)

        def collect(i, check):
            if not query.focus or check.get("check_id") in ai_health.FOCUS[query.focus]:
                results[host_of(check)].append((i, check.get("result")))

        _, checks, _, _, completed = read(
            reader, s, source, source, position=0, collect=collect,
            check_identities=identities,
        )
        sources.append(source)
        ids = additional_ids(reader, s, source, checks)
        if names is None:
            if not wanted <= ids.keys():
                denied("AI_STALE", 409)
            names = {ids[i] for i in wanted}
        else:
            ids = {i: h for i, h in ids.items() if h in names}
            if len(ids) != len(names):
                return None
        if not completed or not (at := datetime.fromisoformat(completed)).tzinfo:
            return None
        keys = {}
        for name in names:
            group = results[name]
            if not group or any(i not in identities for i, _ in group):
                return None
            keys[name] = {identities[i]: status for i, status in group}
            if len(keys[name]) != len(group):
                return None
        return at, keys, list(ids)

    current = sample(query.ref)
    best = None
    tied = False
    if current:
        now, required, _ = current
        for ref in query.candidates:
            if ref == query.ref:
                continue
            try:
                prior = sample(ref, set(required))
            except WebUIError as exc:
                if exc.code not in {"AI_NO_ROWS", "AI_UNSUPPORTED_RESULT", "AI_RESULT_UNAVAILABLE"}:
                    raise
                continue
            if not prior:
                continue
            at, checks, devices = prior
            if at >= now or any(
                checks[h].keys() != required[h].keys()
                or any(v != "PASS" for v in checks[h].values())
                for h in required
            ):
                continue
            if best is None or at > best[0]:
                best, tied = (at, ref, devices), False
            elif at == best[0]:
                tied = True
    with jobs.store.read_snapshot() as db:
        ai_health.confirm_sources(jobs, db, s, sources)
    if best is None or tied:
        return dict(ref=None, devices=[])
    return dict(ref=best[1], devices=best[2])


def catalog(jobs, s, rows):
    """Return verified device and evidence references, never the file contents."""
    reader = ai_health.SavedAccess(jobs, s.project, s.scope, sensitive=True)
    source = dict(rows[0], diagnostics=True)
    issues = defaultdict(set)
    checks_by_host = defaultdict(set)
    missing_ports = defaultdict(set)
    ospf_peers = defaultdict(set)

    def collect(i, check):
        if i >= len(rows) or rows[i]["status"] != check.get("result"):
            denied("AI_STALE", 409)
        for focus, keys in ai_health.FOCUS.items():
            if check.get("check_id") in keys:
                checks_by_host[host_of(check)].add(focus)
        if check.get("check_id") in ai_health.FOCUS["ospf"]:
            issues[host_of(check)].add("ospf")
            if interface := describe(check).get("interface"):
                missing_ports[host_of(check)].add(interface)
        if rows[i]["status"] in {"FAIL", "WARN"}:
            issues[host_of(check)].add("all")
            for focus, keys in ai_health.FOCUS.items():
                if check.get("check_id") in keys:
                    issues[host_of(check)].add(focus)

    _, checks, manifest, _, _ = read(reader, s, rows[0], source, position=0, collect=collect)
    aliases = {}
    peers = defaultdict(set)
    for row, (name, _, records) in zip(rows, checks, strict=True):
        aliases[name] = row["device"]
        for record in records:
            local, peer = record["local"], record["observed"]
            if local and peer and local["node"] == name:
                peers[name].add(peer["node"])
    if len(set(aliases.values())) != len(aliases):
        denied("AI_STALE", 409)
    commands = defaultdict(list)
    for (host, cmd), refs in references(checks).items():
        if len(refs) == 1:
            commands[host].append(cmd)
            if cmd == "show lldp neighbors detail":
                from ..ospf_review import links

                lines = excerpt(reader, s, source["job"], manifest, source.get("fabric"),
                                host, next(iter(refs.values())), set(), True, sanitized=True)
                for local, peer, _ in links(host, lines):
                    peers[host].add(peer)
                    if local in missing_ports[host]:
                        ospf_peers[host].add(peer)
    ids = additional_ids(reader, s, source, checks)
    known = set(ids.values())
    with jobs.store.read_snapshot() as db:
        ai_health.confirm_sources(jobs, db, s, [source])
    return dict(
        devices=[
            dict(
                id=ident,
                name=name,
                device=aliases[name],
                issues=sorted(issues[name]),
                checks=sorted(checks_by_host[name]),
                commands=sorted(commands[name]),
                peers=sorted(peers[name] & known)[:16],
                **({"ospf_peers": sorted(ospf_peers[name] & known)[:16]}
                   if ospf_peers[name] & known else {}),
            )
            for ident, name in ids.items()
        ]
    )


def attach_group(
    jobs, s, selection, rows, sent, source, question, summary, *, pinned, problems=None
):
    """Keep the finding and supplemental evidence independently bound."""
    reader = ai_health.SavedAccess(jobs, s.project, s.scope, sensitive=True)
    source["diagnostics"] = True
    if problems is None:
        problems = {}
    by_position = {row["position"]: row for row in rows}
    selected = {}
    counters = defaultdict(list)

    def collect(i, check):
        if i not in by_position:
            return
        host = by_position[i]["_detail"].get("host")
        if (
            not host
            or host != host_of(check)
            or by_position[i]["status"] != check.get("result")
        ):
            denied("AI_STALE", 409)
        obs = observe(check)
        ports = selected.setdefault(host, set())
        if obs.get("interface"):
            ports.add(canonical(obs["interface"]))
        for port, name, value, basis in obs.get("counters", []):
            ports.add(canonical(port))
            counters[host].append(f"{port} {name} {value} ({basis})")

    identities, earlier = {}, set()
    _, checks, manifest, _, current_time = read(
        reader, s, source, source, position=source["position"], collect=collect,
        identity_map=identities
    )
    if len(selected) != len(selection["devices"]):
        denied("AI_STALE", 409)
    available = additional_ids(reader, s, source, checks)
    related = defaultdict(set)
    for host, ports in selected.items():
        for _, peer, port in linked(checks, host, ports):
            related[peer].add(canonical(port))
    origins = set(selected)
    for ident in selection["evidence_devices"]:
        name = available.get(ident)
        if not name or name in selected:
            denied("AI_STALE", 409)
        selected[name] = related[name]

    def supplemental(ref):
        rows = ai_health.checklist(jobs, s, ref, pinned=pinned, refresh=selection.get("refresh_results", False))
        if not rows or (rows[0]["job"], rows[0]["artifact"]) == (
            source["job"],
            source["artifact"],
        ):
            denied("AI_INVALID_INPUT", 422)
        other = {
            k: rows[0][k] for k in ("ref", "job", "artifact", "fabric") if k in rows[0]
        }
        other["diagnostics"] = True
        source["related"] = other
        old = {}
        _, records, files, _, completed = read(reader, s, other, other, position=0, identity_map=old)
        if selection.get("guided") and completed and current_time:
            try:
                then, now = (datetime.fromisoformat(t) for t in (completed, current_time))
                if then.tzinfo and now.tzinfo and then < now:
                    earlier.update(h for h in old if old[h] == identities.get(h))
            except (ValueError, TypeError):
                pass
        ids = additional_ids(reader, s, other, records)
        wanted = selection["related_devices"]
        if not set(wanted) <= ids.keys():
            denied("AI_STALE", 409)
        names = {ids[i]: set() for i in wanted}
        label = f"補足 {other.get('fabric') or '別の結果'} ／ {str(completed or '時刻不明')[:25]}"
        for title, lines in selected_documents(
            reader,
            s,
            other,
            selection,
            records,
            files,
            names,
            problems=problems,
            prefix=label + " ／ ",
        ):
            yield f"{label} ／ {title}", lines

    def docs():
        if "counters" in selection["materials"]:
            for host in selected:
                if counters[host]:
                    yield host + " ／ ポート別カウンター", counters[host]
        yield from selected_documents(
            reader, s, source, selection, checks, manifest, selected, origins, problems
        )
        if selection.get("related_ref"):
            yield from supplemental(selection["related_ref"])

    extra = {}
    if "previous" in selection["materials"]:
        extra["前の質問と回答"] = selection["prior_answer"]
    budget = (
        selection["input_bytes"]
        - 3892
        - wire_size(dict(items=sent, summary=summary, question=question, extra=extra))
    )
    def identity(title):
        path = title.split(" ／ ")
        host, command = path[-2:]
        period = "current" if len(path) == 2 else ("earlier" if host in earlier else "supplement")
        return [period, host, command]

    documents = docs()
    if selection.get("guided") and selection.get("focus") == "ospf":
        from ..investigation import comparison_priority

        def priority(doc):
            period, _, command = identity(doc[0])
            return comparison_priority(period, command)

        # Complete the supplemental identity check before ordering either run.
        ordered = list(documents)
        ordered.sort(key=priority)
        documents = (
            (title, compact_lldp(lines) if title.endswith(" ／ show lldp neighbors detail") else lines)
            for title, lines in ordered
        )
    scoped = selection.get("scoped")
    data, meta = split_documents(documents, selection["evidence_page"], 512 * 1024 if scoped else budget)
    if scoped and (meta["pages"] != 1 or len(data) + len(meta["missing"]) > 128 or meta["bytes"] > 512 * 1024):
        raise WebUIError("AI_NARROW_SCOPE", "調査範囲が 128 資料または 512 KiB を超えます。機器か資料を絞ってください。", 422)
    if selection.get("guided"):
        records = {title: identity(title.rsplit(" ／ ", 1)[0]) for title in data}
        meta["investigation"] = dict(records=records, focus=selection.get("focus"),
                                     complete=meta["pages"] == 1)
        if scoped:
            meta["investigation"].update(scoped=True, unavailable=len(meta["missing"]))
            if selection.get("excerpt_version") in (2, 3):
                meta["investigation"]["missing_reasons"] = {
                    title: problems.get(title, "取得不可") for title in meta["missing"]
                }
    sent[0]["materials"] = {
        **extra,
        "秘密値除去版": data,
        **({"調査許可範囲": f"{len(data)} 資料（取得不可 {len(meta['missing'])} 件）"}
           if scoped else {"送信部分": f"{meta['page']} / {meta['pages']}（取得不可 {len(meta['missing'])} 件）"}),
    }
    return meta
