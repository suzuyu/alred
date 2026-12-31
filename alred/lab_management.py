"""Read-only network discovery and transactional IPv4 leases for external labs."""

from datetime import datetime, timezone
from ipaddress import IPv4Address as IP, IPv4Network as Network, IPv4Interface
import json
import re

from . import clab_servers as registry
from .clab_servers import ServerError

AUTO = "auto"


def require(condition, message):
    if not condition:
        raise ServerError(message, "CLAB_MANAGEMENT_INVALID")


def name(value):
    return (
        isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", value) is not None
    )


def discover(run, endpoint):
    """Only fixed argv, no user-controlled device names or raw inspect data."""
    from .clab_setup import output

    result = dict(status="unknown", candidates=[], hosts=[], networks=[])
    try:
        links = json.loads(output(run, "ip", "-j", "-d", "link", "show"))
        addrs = json.loads(output(run, "ip", "-j", "-4", "addr", "show"))
        routes = json.loads(
            output(run, "ip", "-j", "-4", "route", "show", "table", "all")
        )
        if not all(
            isinstance(items, list) and items for items in (links, addrs, routes)
        ):
            return result
        bridges = {
            link["ifname"]
            for link in links
            if link.get("linkinfo", {}).get("info_kind") == "bridge"
            and link.get("operstate") == "UP"
            and link["ifname"] != "docker0"
        }
        ports = {
            link.get("master")
            for link in links
            if link.get("operstate") == "UP"
            and link.get("link_type") == "ether"
            and link.get("linkinfo", {}).get("info_kind")
            in (None, "bond", "vlan", "team")
        }
        candidates = []
        hosts = set()
        for row in addrs:
            dev = row["ifname"]
            for addr in row.get("addr_info", []):
                if addr.get("family") != "inet":
                    continue
                iface = IPv4Interface(f"{addr['local']}/{addr['prefixlen']}")
                hosts.add(str(iface.ip))
                if (
                    dev not in (bridges & ports)
                    or not name(dev)
                    or addr.get("scope") != "global"
                ):
                    continue
                gateways = {
                    str(IP(r["gateway"]))
                    for r in routes
                    if r.get("dst") in ("default", "0.0.0.0/0")
                    and r.get("dev") == dev
                    and r.get("gateway")
                    and IP(r["gateway"]) in iface.network
                }
                candidates.append(
                    dict(
                        bridge=dev,
                        subnet=str(iface.network),
                        address=str(iface.ip),
                        gateway=next(iter(gateways)) if len(gateways) == 1 else "",
                    )
                )
        result.update(
            status="no_bridge" if not candidates else "docker_unknown",
            candidates=candidates,
            hosts=sorted(hosts),
        )
        if not candidates:
            return result
        base = ("docker", "--host", endpoint, "network")
        ids = output(run, *base, "ls", "--no-trunc", "--format", "{{.ID}}").splitlines()
        if not 0 < len(ids) <= 128 or not all(
            re.fullmatch("[a-f0-9]{64}", i) for i in ids
        ):
            return result
        fmt = "[{{json .Id}},{{json .Name}},{{json .Driver}},{{json .Internal}},{{json .Options}},{{json .IPAM}},[{{range .Containers}}{{json .IPv4Address}},{{end}}null]]"
        rows = output(run, *base, "inspect", "--format", fmt, *ids).splitlines()
        networks = []
        occupied = set()
        labels = set()
        subnets = []
        seen = set()
        if len(ids) != len(set(ids)):
            return result
        for line in rows:
            ident, label, driver, internal, options, ipam, used = json.loads(line)
            if ident in seen or label in labels or not label or not driver:
                return result
            seen.add(ident)
            labels.add(label)
            bridge = (options or {}).get(
                "com.docker.network.bridge.name", "br-" + ident[:12]
            )
            if driver == "bridge":
                occupied.add(bridge)
            config = [
                entry
                for entry in ipam.get("Config") or []
                if ":" not in entry["Subnet"]
            ]
            subnets.extend(Network(e["Subnet"]) for e in config)
            if (
                driver != "bridge"
                or label == "bridge"
                or (options or {}).get("com.docker.network.bridge.default_bridge")
                == "true"
                or internal is not False
                or not name(label)
                or ipam["Driver"] != "default"
            ):
                continue
            if len(config) != 1:
                continue
            cfg = config[0]
            reserved = {
                str(IP(v))
                for v in (
                    cfg.get("AuxiliaryAddresses") or cfg.get("AuxAddress") or {}
                ).values()
            }
            reserved.update(str(IPv4Interface(a).ip) for a in used if a)
            for c in candidates:
                if (
                    c["bridge"] == bridge
                    and c["subnet"] == cfg["Subnet"]
                    and c["address"] == cfg.get("Gateway")
                    and cfg.get("IPRange")
                ):
                    networks.append(
                        dict(
                            **c,
                            network=label,
                            docker_id=ident,
                            dynamic=str(Network(cfg["IPRange"])),
                            used=sorted(reserved),
                        )
                    )
        if seen == set(ids):
            # Containerlab uses the first IPv4 on an existing bridge for IPAM.
            # Offer creation only after a complete, unambiguous inventory.
            automatic = []
            for c in candidates:
                dev = c["bridge"]
                label = "alred-mgmt-" + dev
                if (
                    name(label)
                    and label not in labels
                    and dev not in occupied
                    and sum(
                        a.get("family") == "inet"
                        for row in addrs
                        if row["ifname"] == dev
                        for a in row.get("addr_info", [])
                    )
                    == 1
                    and not any(Network(c["subnet"]).overlaps(s) for s in subnets)
                ):
                    automatic.append(dict(**c, network=label, docker_id=AUTO, used=[]))
            result.update(
                status="ready" if networks or automatic else "no_network",
                networks=networks,
                automatic=automatic,
            )
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        pass
    return result


def initialize(db):
    registry.initialize(db)
    db.execute(
        "CREATE TABLE IF NOT EXISTS lab_network_runs (project TEXT, lab TEXT, runtime TEXT, PRIMARY KEY(project,lab))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS lab_networks (server TEXT, network TEXT, document TEXT NOT NULL, PRIMARY KEY(server, network))"
    )
    db.execute("""CREATE TABLE IF NOT EXISTS lab_network_bindings (
        server TEXT, network TEXT, revision INTEGER, docker_id TEXT NOT NULL,
        probe INTEGER, PRIMARY KEY(server,network,revision))""")
    db.execute("""CREATE TABLE IF NOT EXISTS lab_addresses (
        domain TEXT, ip TEXT, server TEXT, network TEXT, project TEXT, lab TEXT, hostname TEXT,
        PRIMARY KEY(domain,ip), UNIQUE(project,lab,hostname))""")
    db.execute("""CREATE TABLE IF NOT EXISTS lab_address_events (
        at TEXT, actor TEXT, action TEXT, detail TEXT)""")


def audit(db, actor, action, detail):
    require(
        db.in_transaction and registry._actor(actor),
        "書き込みには操作者とトランザクションが必要です。",
    )
    db.execute(
        "INSERT INTO lab_address_events VALUES(?,?,?,?)",
        (
            datetime.now(timezone.utc).isoformat(),
            actor,
            action,
            json.dumps(detail, sort_keys=True),
        ),
    )


def profiles(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='lab_networks'"
    ).fetchone():
        return []
    return [
        json.loads(r[0])
        for r in db.execute("SELECT document FROM lab_networks ORDER BY server,network")
    ]


def addresses(p):
    try:
        require(
            all(
                isinstance(p[k], str)
                for k in ("subnet", "dynamic", "gateway", "address")
            ),
            "IPv4 のアドレスと CIDR を文字列で指定してください。",
        )
        subnet = Network(p["subnet"])
        dynamic = Network(p["dynamic"])
        gateway = IP(p["gateway"])
        host = IP(p["address"])
        require(
            not any(
                subnet.overlaps(Network(s))
                for s in ("0.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16", "224.0.0.0/3")
            ),
            "ユニキャストの管理 subnet を選択してください。",
        )
        require(
            dynamic.subnet_of(subnet)
            and dynamic.prefixlen < 32
            and not any(a in dynamic for a in [gateway, host]),
            "Docker 動的範囲と Gateway・Bridge IP を確認してください。",
        )
        pools = p["pools"]
        excluded = p["exclude"]
        require(
            isinstance(pools, list)
            and 0 < len(pools) <= 64
            and isinstance(excluded, list)
            and len(excluded) <= 4096,
            "固定範囲と除外 IP を確認してください。",
        )
        require(
            all(isinstance(a, str) for a in excluded)
            and len(set(excluded)) == len(excluded),
            "除外する IPv4 を重複なく指定してください。",
        )
        skip = {IP(a) for a in excluded}
        require(
            all(
                subnet.network_address < a < subnet.broadcast_address
                for a in skip | {host, gateway}
            )
            and host != gateway,
            "上流 Gateway・Bridge IP・除外 IP を確認してください。",
        )
        all_ips = set()
        for pair in pools:
            require(
                isinstance(pair, list)
                and len(pair) == 2
                and all(isinstance(x, str) for x in pair),
                "固定範囲の開始と終了を指定してください。",
            )
            a, b = map(IP, pair)
            require(
                subnet.network_address < a <= b < subnet.broadcast_address
                and len(all_ips) + int(b) - int(a) < 4096,
                "固定範囲は subnet 内で合計 4096 件までです。",
            )
            for i in range(int(a), int(b) + 1):
                ip = IP(i)
                require(
                    ip not in dynamic
                    and ip not in all_ips
                    and ip not in (gateway, host),
                    "固定範囲が動的範囲、別の範囲、Gateway または Bridge と重複しています。",
                )
                all_ips.add(ip)
        require(all_ips - skip, "割り当て可能な固定 IP がありません。")
        return [str(i) for i in sorted(all_ips - skip)]
    except ServerError:
        raise
    except (TypeError, KeyError, ValueError) as exc:
        raise ServerError("IPv4 のアドレスと CIDR を確認してください。") from exc


def observation(db, server):
    view = registry.view(db, server)
    snapshot = (view["latest"] or {}).get("result") or {}
    info = (
        snapshot.get("management_networks", {})
        if snapshot.get("revision") == view["server"]["revision"]
        else {}
    )
    return view, info


def match(p, info):
    keys = ("network", "bridge", "address", "subnet")
    rows = info.get("networks", [])
    if p["docker_id"] == AUTO and not any(n["network"] == p["network"] for n in rows):
        rows = info.get("automatic", [])
    matches = [
        n
        for n in rows
        if all(n[k] == p[k] for k in keys)
        and (n["docker_id"] == p["docker_id"] or p["docker_id"] == AUTO)
        and (n["docker_id"] == AUTO or n["dynamic"] == p["dynamic"])
        and (not n["gateway"] or n["gateway"] == p["gateway"])
    ]
    return matches[0] if len(matches) == 1 else None


def binding(db, p):
    if p["docker_id"] == AUTO:
        return db.execute(
            "SELECT docker_id,probe FROM lab_network_bindings WHERE server=? AND network=? AND revision=?",
            (p["server"], p["network"], p["revision"]),
        ).fetchone()


def pin_network(db, p, ident, probe, actor):
    db.execute("INSERT INTO lab_network_bindings VALUES(?,?,?,?,?)",
               (p["server"], p["network"], p["revision"], ident, probe))
    audit(db, actor, "bind", dict(server=p["server"], network=p["network"],
                                  revision=p["revision"], docker_id=ident))


def recorded(db, p, view, info):
    row = match(p, info)
    pinned = binding(db, p)
    if row and pinned and row["docker_id"] != pinned[0]:
        # The last probe may predate first deploy. Live checks always require the ID.
        if row["docker_id"] != AUTO or view["latest"]["id"] != pinned[1]:
            return None
    return row


def save(db, server, data, revision, actor):
    require(db.in_transaction, "登録トランザクションが必要です。")
    view, info = observation(db, server)
    require(
        view["environment_confirmed"] and view["server"]["revision"] == revision,
        "実行サーバーを再診断してください。",
    )
    require(
        isinstance(data, dict)
        and type(data.get("external_access", False)) is bool
        and set(data) - {"external_access"}
        == {"network", "domain", "gateway", "pools", "exclude", "docker_id", "revision"}
        | ({"dynamic"} if data.get("docker_id") == AUTO else set())
        and type(data["revision"]) is int
        and name(data["domain"]),
        "管理網 ID と登録内容を確認してください。",
    )
    row = next(
        (
            n
            for n in info.get(
                "automatic" if data["docker_id"] == AUTO else "networks", []
            )
            if n["network"] == data["network"] and n["docker_id"] == data["docker_id"]
        ),
        None,
    )
    require(
        row and (not row["gateway"] or data["gateway"] == row["gateway"]),
        "診断済みの Network と上流 Gateway を確認してください。",
    )
    p = dict(row)
    del p["used"]
    p.update(data, server=server, server_revision=revision)
    pool = addresses(p)
    if p["docker_id"] == AUTO:
        require(
            not any(
                IP(a) in Network(p["dynamic"]) for a in info["hosts"] + p["exclude"]
            ),
            "Docker 動的範囲がホストまたは除外 IP と重複しています。",
        )
    p["exclude"] = sorted(p["exclude"])
    key = (server, p["network"])
    old = 0
    for other in profiles(db):
        if (other["server"], other["network"]) == key:
            old = other["revision"]
            if "external_access" not in data and "external_access" in other:
                p["external_access"] = other["external_access"]
            pinned = binding(db, other)
            require(
                not pinned
                or p["docker_id"] != AUTO
                or pinned[1] != view["latest"]["id"],
                "初回起動後の管理網を編集するにはサーバーを再診断してください。",
            )
            continue
        if other["domain"] == p["domain"] or Network(other["subnet"]).overlaps(
            Network(p["subnet"])
        ):
            require(
                all(
                    other[k] == p[k] for k in ("domain", "subnet", "gateway", "exclude")
                ),
                "同じセグメントの管理網 ID、Gateway、除外設定を揃えてください。",
            )
            require(
                IP(other["address"]) not in Network(p["dynamic"])
                and IP(p["address"]) not in Network(other["dynamic"])
                and p["address"] != other["address"]
                and not Network(other["dynamic"]).overlaps(Network(p["dynamic"]))
                and not any(
                    IP(a) in Network(other["dynamic"]) or a == other["address"]
                    for a in pool
                )
                and not any(
                    IP(a) in Network(p["dynamic"]) or a == p["address"]
                    for a in addresses(other)
                ),
                "他のサーバーの動的範囲または Bridge IP と競合しています。",
            )
    require(
        data["revision"] == old, "管理網の版が変わりました。一覧を更新してください。"
    )
    require(
        not db.execute(
            "SELECT 1 FROM lab_addresses WHERE server=? AND network=?", key
        ).fetchone(),
        "固定 IP の予約中は変更できません。",
    )
    p["revision"] = old + 1
    audit(db, actor, "save", p)
    db.execute(
        "INSERT OR REPLACE INTO lab_networks VALUES(?,?,?)", (*key, json.dumps(p))
    )
    return p


def leases(db, domain):
    return [
        dict(zip(("ip", "server", "network", "project", "lab", "hostname"), r))
        for r in db.execute(
            "SELECT ip,server,network,project,lab,hostname FROM lab_addresses WHERE domain=? ORDER BY ip",
            (domain,),
        )
    ]


def available(db, p):
    view, info = observation(db, p["server"])
    row = recorded(db, p, view, info)
    if (
        not view["environment_confirmed"]
        or p["server_revision"] != view["server"]["revision"]
        or not row
    ):
        return None
    used = {r["ip"] for r in leases(db, p["domain"])}
    for other in profiles(db):
        if other["domain"] == p["domain"]:
            peer_view, peer = observation(db, other["server"])
            if (
                not peer_view["environment_confirmed"]
                or peer_view["server"]["revision"] != other["server_revision"]
            ):
                return None
            net = recorded(db, other, peer_view, peer)
            if not net:
                return None
            used.update(peer["hosts"])
            used.update(net["used"])
    return [a for a in addresses(p) if a not in used]


def _reservation_status(db, p, view, info):
    """Administrator hints only. Never use a listing to authorize release."""
    rows = leases(db, p["domain"])
    if not rows:
        return rows
    network = recorded(db, p, view, info)
    confirmed = (
        view["environment_confirmed"]
        and p["server_revision"] == view["server"]["revision"]
        and network
        and "hosts" in info
    )
    active = set(map(tuple, db.execute(
        "SELECT DISTINCT r.project,r.lab FROM lab_network_runs r "
        "JOIN lab_addresses a ON a.project=r.project AND a.lab=r.lab WHERE a.domain=?",
        (p["domain"],),
    )))
    used = set(network["used"] + info["hosts"]) if confirmed else set()
    blocked = set(active)
    for row in rows:
        key = row["project"], row["lab"]
        local = row["server"] == p["server"] and row["network"] == p["network"]
        row["observed"] = (
            "unknown" if not local or not confirmed
            else "used" if row["ip"] in used
            else "absent"
        )
        row["run_record"] = key in active
        if row["observed"] != "absent":
            blocked.add(key)
    clear = confirmed and addresses_clear(p, [], info)
    for row in rows:
        row["release_candidate"] = bool(
            clear and (row["project"], row["lab"]) not in blocked
        )
    return rows


def recent_probe(db, probe, now):
    """Return the timestamp only for a confirmed, timezone-aware snapshot."""
    row = db.execute(
        "SELECT created_at FROM clab_probes WHERE id=? AND state='CONFIRMED'",
        (probe["id"],),
    ).fetchone()
    if not row:
        return None
    try:
        started = datetime.fromisoformat(row[0])
        if started.tzinfo is not None and 0 <= now - started.timestamp() <= 600:
            return row[0]
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return None


def confirmed_network(db, p, info):
    """Require the actual bound Docker ID, even after first deployment."""
    network = match(p, info)
    pinned = binding(db, p)
    identity = pinned[0] if pinned else p["docker_id"]
    return network if network and network["docker_id"] == identity else None


def release_network(db, p, info):
    """An unbound auto network may already exist. Never pin it during cleanup."""
    row = match(p, info)
    require(
        row is not None,
        "登録済みの管理網と一致する候補がありません。Network 名、Bridge、IPv4 設定と Docker Network ID を確認してください。",
    )
    pinned = binding(db, p)
    require(
        not pinned or row["docker_id"] == pinned[0],
        "確定済みの Docker Network ID と一致しません。共有網の削除や再作成がなかったか確認してください。",
    )
    ident = row["docker_id"]
    require(
        (ident == AUTO and row in info.get("automatic", []))
        or (isinstance(ident, str) and re.fullmatch("[a-f0-9]{64}", ident)),
        "Docker Network ID を確認できません。状態を再取得してください。",
    )
    return row


def access_review(db, p, now):
    """Snapshot for one reserved network. Recompute inside the admin write."""
    view, info = observation(db, p["server"])
    probe = view["latest"] or {}
    key = p["server"], p["network"]
    rows = [r for r in leases(db, p["domain"]) if (r["server"], r["network"]) == key]
    result = dict(leases=len(rows), labs=len({(r["project"], r["lab"]) for r in rows}),
                  projects=len({r["project"] for r in rows}))
    if not rows:
        return dict(result, reason="予約がない管理網は通常の編集を使用してください。")
    refresh = "一覧の「状態を再取得」で再診断してから管理ネットワークを開いてください。"
    if (not view["environment_confirmed"] or p["server_revision"] != view["server"]["revision"]
            or info.get("status") != "ready"):
        return dict(result, reason=refresh)
    if not recent_probe(db, probe, now):
        return dict(result, reason=refresh)
    network = confirmed_network(db, p, info)
    if not network:
        return dict(result, reason="登録した共有網と診断結果が一致しません。" + refresh)
    return review_usage(db, p, rows, network, info, probe, result)


def review_usage(db, p, rows, network, info, probe, result):
    from hashlib import sha256

    key = p["server"], p["network"]
    identity = network["docker_id"]
    if (network.get("used") != [] or not addresses_clear(p, [r["ip"] for r in rows], info)
            or db.execute("""SELECT 1 FROM lab_addresses a JOIN lab_network_runs r
                ON a.project=r.project AND a.lab=r.lab WHERE a.server=? AND a.network=?""", key).fetchone()):
        return dict(result, reason="管理網を使用中か、撤去を確認できません。稼働状況を確認してください。")
    snapshot = json.dumps([p, probe["id"], identity, rows], sort_keys=True).encode()
    return dict(result, confirmation=sha256(snapshot).hexdigest())


def change_access(db, server, data, revision, actor, now):
    require(db.in_transaction and isinstance(data, dict)
            and set(data) == {"network", "confirmation", "confirmed", "external_access"}
            and data["confirmed"] is True and type(data["external_access"]) is bool,
            "自動許可の変更内容と共有先への影響を確認してください。")
    p = next((v for v in profiles(db) if v["server"] == server and v["network"] == data["network"]), None)
    require(p and p["server_revision"] == revision and p.get("external_access", False) != data["external_access"],
            "登録版または自動許可の変更先を確認してください。")
    review = access_review(db, p, now)
    require("confirmation" in review and review["confirmation"] == data["confirmation"],
            review.get("reason", "管理網、診断または予約が変更されました。内容を確認し直してください。"))
    updated = dict(p, external_access=data["external_access"], revision=p["revision"] + 1)
    pinned = binding(db, p)
    audit(db, actor, "external_access", dict(server=server, network=p["network"],
          before=p.get("external_access"), after=updated["external_access"],
          revision=updated["revision"], **review))
    if pinned:
        db.execute("INSERT INTO lab_network_bindings VALUES(?,?,?,?,?)",
                   (server, p["network"], updated["revision"], *pinned))
    db.execute("UPDATE lab_networks SET document=? WHERE server=? AND network=?",
               (json.dumps(updated), server, p["network"]))
    return updated


def listing(db, server):
    view, info = observation(db, server)
    saved = [p for p in profiles(db) if p["server"] == server]
    pinned = {p["network"]: binding(db, p) for p in saved}
    if info.get("automatic"):
        # Don't offer a second creation from a diagnostic taken before first deploy.
        pending = [
            row
            for row in info["automatic"]
            if not (bound := pinned.get(row["network"]))
            or bound[1] != view["latest"]["id"]
        ]
        if len(pending) != len(info["automatic"]):
            info = dict(info, automatic=pending, refresh_after_deploy=True)
    return dict(
        revision=view["server"]["revision"],
        confirmed=view["environment_confirmed"],
        probe_id=(view["latest"] or {}).get("id"),
        discovery=info,
        profiles=[
            dict(
                p,
                bound_id=(pinned[p["network"]] or (p["docker_id"],))[0],
                free=len((free := available(db, p)) or []),
                free_confirmed=free is not None,
                reservations=_reservation_status(db, p, view, info),
            )
            for p in saved
        ],
    )


def options(db, scope, project, lab):
    out = []
    for p in profiles(db):
        server = registry.get(db, p["server"])
        if not set(server["allowed_projects"]) & {"*", scope}:
            continue
        free = available(db, p)
        if free is None:
            continue
        current = {
            r["hostname"]: r["ip"]
            for r in leases(db, p["domain"])
            if (r["server"], r["network"], r["project"], r["lab"])
            == (p["server"], p["network"], project, lab)
        }
        out.append(dict(profile=p, free=free, current=current))
    return out


def allocate(db, scope, project, lab, hosts, selection, actor=None):
    require(
        registry._id(project)
        and registry._id(lab)
        and hosts
        and all(registry._id(h) for h in hosts)
        and len(set(hosts)) == len(hosts),
        "Project、ラボ、機器名を確認してください。",
    )
    require(
        isinstance(selection, dict) and set(selection) == {"profile", "assignments"}
        and isinstance(selection["profile"], dict)
        and type(selection["profile"].get("external_access", False)) is bool,
        "管理網と割り当てを確認してください。",
    )
    option = next(
        (
            x
            for x in options(db, scope, project, lab)
            if x["profile"] == selection["profile"]
        ),
        None,
    )
    require(option, "利用可能な管理網を再選択してください。")
    p = option["profile"]
    current = option["current"]
    require(
        db.execute(
            "SELECT count(*) FROM lab_addresses WHERE project=? AND lab=?",
            (project, lab),
        ).fetchone()[0]
        == len(current)
        and set(current) <= set(hosts),
        "既存予約の移動・削除はできません。",
    )
    requested = selection["assignments"]
    require(
        isinstance(requested, dict)
        and set(requested) <= set(hosts)
        and all(isinstance(v, str) for v in requested.values()),
        "機器ごとの固定 IP を確認してください。",
    )
    fixed = {**current, **requested}
    require(
        not {p["address"], p["gateway"]}.intersection(fixed.values()),
        "保護対象 IP（Bridge IP・上流 Gateway）は機器に割り当てられません。",
    )
    require(
        len(set(fixed.values())) == len(fixed)
        and all(
            a == current[h] if h in current else a in option["free"]
            for h, a in fixed.items()
        ),
        "固定 IP が重複または使用中です。割り当てを再確認してください。",
    )
    used = set(fixed.values())
    free = iter(a for a in option["free"] if a not in used)
    assigned = {h: fixed.get(h) or next(free, None) for h in sorted(hosts)}
    require(all(assigned.values()), "固定 IP が不足しています。")
    result = dict(profile=p, assignments=assigned)
    if actor is not None:
        require(
            assigned == requested, "全機器の割り当てを確認してから予約してください。"
        )
        audit(db, actor, "reserve", dict(project=project, lab=lab, **result))
        db.executemany(
            "INSERT INTO lab_addresses VALUES(?,?,?,?,?,?,?)",
            [
                (p["domain"], a, p["server"], p["network"], project, lab, h)
                for h, a in assigned.items()
                if h not in current
            ],
        )
    return result


def release(db, server, data, revision, actor):
    require(
        isinstance(data, dict)
        and set(data) == {"project", "lab", "assignments", "confirmed"}
        and data["confirmed"] is True
        and all(registry._id(data[k]) for k in ("project", "lab")),
        "撤去確認、Project、ラボ、予約一覧が必要です。",
    )
    key = data["project"], data["lab"]
    view, info = observation(db, server)
    require(
        view["environment_confirmed"] and view["server"]["revision"] == revision,
        "実行サーバーを再診断してください。",
    )
    rows = db.execute(
        "SELECT hostname,ip,network FROM lab_addresses WHERE project=? AND lab=? AND server=?",
        (*key, server),
    ).fetchall()
    require(
        rows and {r[0]: r[1] for r in rows} == data["assignments"],
        "予約内容が変わりました。",
    )
    p = next(
        p for p in profiles(db) if p["server"] == server and p["network"] == rows[0][2]
    )
    require(
        recorded(db, p, view, info)
        and addresses_clear(p, data["assignments"].values(), info)
        and not db.execute(
            "SELECT 1 FROM lab_network_runs WHERE project=? AND lab=?", key
        ).fetchone(),
        "使用中または未確認の予約は解放できません。",
    )
    audit(db, actor, "release", data)
    db.execute(
        "DELETE FROM lab_addresses WHERE project=? AND lab=? AND server=?",
        (*key, server),
    )
    return dict(released=len(rows))


def management(selection):
    p = selection["profile"]
    return dict(ipv4_subnet=p["subnet"], gateway=p["gateway"], external=selection)


def topology_management(mgmt):
    if "external" not in mgmt:
        return {"ipv4-subnet": mgmt["ipv4_subnet"], "external-access": False}
    selection = mgmt["external"]
    p = selection["profile"]
    valid = set(addresses(p))
    values = list(selection["assignments"].values())
    require(
        type(p.get("external_access", False)) is bool
        and mgmt == management(selection)
        and name(p["bridge"])
        and name(p["network"])
        and values
        and len(set(values)) == len(values)
        and set(values) <= valid,
        "管理網と固定 IP の予約内容を確認してください。",
    )
    return {
        "network": p["network"],
        "bridge": p["bridge"],
        "ipv4-subnet": p["subnet"],
        "ipv4-range": p["dynamic"],
        "ipam": {"provider": "runtime"},
        "external-access": p.get("external_access", False),
    }


def external_nodes(topology):
    """Partition verified endpoints. Only a managed kind lab can also use dynamic Linux."""
    from .lab_kind_runtime import members
    from .lab_endpoint_routes import KIND_NETWORKS

    nodes = topology["topology"]["nodes"]
    guests = members(nodes)
    excluded = set(guests) | set(guests.values())
    dynamic = set()
    if guests:
        mgmt = topology["mgmt"]
        require(
            mgmt["network"] != "kind"
            and not any(Network(mgmt["ipv4-subnet"]).overlaps(net)
                        for _, net in KIND_NETWORKS if net.version == 4),
            "外部管理網の名前またはサブネットが kind の網と競合しています。",
        )
        dynamic = {h for h, n in nodes.items() if n.get("kind") == "linux" and "mgmt-ipv4" not in n}
        require(
            all(not {"mgmt-ipv4", "mgmt-ipv6", "network-mode"}.intersection(nodes[h])
                for h in excluded | dynamic),
            "kind と動的 Linux の管理網指定を確認してください。",
        )
    fixed = {h: n.get("mgmt-ipv4") for h, n in nodes.items() if h not in excluded | dynamic}
    return fixed, dynamic, guests


def current_profile(db, profile):
    """Follow only audited server rebindings of this exact network definition."""
    saved = next((p for p in profiles(db) if p["server"] == profile["server"]
                  and p["network"] == profile["network"]), None)
    if saved == profile:
        return True
    if not saved or dict(profile, server_revision=saved["server_revision"]) != saved:
        return False
    revision = profile["server_revision"]
    if type(revision) is not int or revision >= saved["server_revision"]:
        return False
    for row in db.execute("SELECT detail FROM lab_address_events WHERE action='server_rebind' ORDER BY rowid"):
        event = json.loads(row[0])
        if event["before"] == dict(profile, server_revision=revision):
            revision = event["after"]
            if revision == saved["server_revision"]:
                return True
    return False


def verify(db, selection, server, project, lab, topology):
    p = selection["profile"]
    require(
        p["server"] == server["id"]
        and current_profile(db, p)
        and dict(p, server_revision=server["revision"]) in profiles(db),
        "予約先のサーバー・管理網の版が異なります。",
    )
    assigned = selection["assignments"]
    actual, _, _ = external_nodes(topology)
    records = {
        r["hostname"]: r["ip"]
        for r in leases(db, p["domain"])
        if (r["server"], r["network"], r["project"], r["lab"])
        == (server["id"], p["network"], project, lab)
    }
    require(
        assigned == actual == records
        and topology["mgmt"] == topology_management(management(selection)),
        "生成内容と固定 IP の予約が一致しません。",
    )


def nx_config(text, address, mgmt):
    """Replace only management IPv4 directives and the management default route."""
    iface = IPv4Interface(f"{address}/{Network(mgmt['ipv4_subnet']).prefixlen}")
    gateway = IP(mgmt["gateway"])
    output = []
    seen = set()
    section = ""
    additions = {
        "interface mgmt0": [
            "  vrf member management",
            f"  ip address {iface}",
            "  no shutdown",
        ],
        "vrf context management": [f"  ip route 0.0.0.0/0 {gateway}"],
    }
    vrf = "vrf context management"
    if not any(" ".join(line.lower().split()) == vrf for line in text.splitlines()):
        output.extend([vrf, *additions[vrf], "!"])
        seen.add(vrf)
    for line in text.splitlines():
        if line and not line[0].isspace():
            section = " ".join(line.lower().split())
            if section in additions:
                require(section not in seen, "管理設定に重複するセクションがあります。")
                seen.add(section)
                output.extend([line, *additions[section]])
                continue
        cmd = " ".join(line.lower().split())
        if section == "interface mgmt0" and re.match(
            r"^(?:no )?(?:ip address|vrf member|shutdown)\b", cmd
        ):
            continue
        if section == "vrf context management" and re.match(
            r"^(?:no )?ip route (?:0\.0\.0\.0(?:/0)?|default)\b", cmd
        ):
            continue
        output.append(line)
    for section in reversed(additions):
        if section not in seen:
            output.extend(["!", section, *additions[section]])
    return "\n".join(output) + "\n"


def _placement_network(project, lab, generation, topology, selection, fixed):
    """Project the fixed inventory only after reproducing every added endpoint."""
    from .lab_bundle_endpoints import verified_nodes
    from .lab_project_diff import read_generation

    layout = topology["topology"]
    nodes = layout["nodes"]
    assigned = selection["assignments"]
    if set(nodes) == set(assigned):
        return topology
    fixed = fixed or read_generation(project, lab, generation)
    hosts = fixed["hosts"]
    require(
        assigned == {h: attrs.get("ansible_host") for h, attrs in hosts.items()}
        and set(hosts) <= nodes.keys(),
        "固定した機器台帳と管理 IP の割当が一致しません。",
    )
    endpoints, _ = verified_nodes(project, lab, generation, fixed, topology)
    require(
        endpoints.keys() == nodes.keys() - hosts.keys()
        and all(
            node["kind"] in {"linux", "k8s-kind", "ext-container"}
            and "mgmt-ipv4" not in node
            and "mgmt-ipv6" not in node
            for node in endpoints.values()
        ),
        "追加構成のノードと管理 IP の指定を確認してください。",
    )
    return dict(topology, topology=dict(layout, nodes={h: nodes[h] for h in hosts}))


def verify_transfer(db, server, project, lab, generation, *, for_start=False, fixed=None):
    from .project import load_text

    root = project.path(f"labs/{lab}/generations/{generation}")
    spec = load_text((root / "inputs/lab-parameters.yaml").read_text())["spec"]
    selection = spec.get("management", {}).get("external")
    topology = load_text((root / "generated/topology.clab.yaml").read_text())
    if not selection:
        require(
            not {"bridge", "ipam", "ipv4-range"}.intersection(topology.get("mgmt", {})),
            "共有管理網には固定 IP の予約が必要です。",
        )
        return
    require(
        db.execute("SELECT 1 FROM sqlite_master WHERE name='lab_addresses'").fetchone(),
        "管理網の予約台帳がありません。",
    )
    projected = _placement_network(project, lab, generation, topology, selection, fixed)
    if not for_start:
        topology = projected
    verify(db, selection, server, project.inspect()["project"]["id"], lab, topology)
    return selection


def addresses_clear(profile, assigned, observed):
    row = match(profile, observed)
    return bool(
        row
        and "hosts" in observed
        and (
            profile["docker_id"] != AUTO
            or not any(IP(a) in Network(profile["dynamic"]) for a in observed["hosts"])
        )
        and set(assigned).isdisjoint(
            [profile["address"], profile["gateway"], *row["used"], *observed["hosts"]]
        )
    )


def resolved(store, selection):
    """Keep the immutable generation and its observed runtime ID separate."""
    from .clab_registry_store import readonly

    p = selection["profile"]
    if p["docker_id"] != AUTO:
        return selection
    with readonly(store) as db:
        pinned = binding(db, p)
    if not pinned:
        return selection
    return dict(selection, profile=dict(p, docker_id=pinned[0]))


def check_deploy(store, run, selection, *, nodes=None, dynamic=(), recheck=False):
    """Inspect immediately before and after deploy, without holding DB locks over SSH."""
    from .clab_registry_store import transaction

    p = selection["profile"]
    if p["docker_id"] != AUTO:
        if nodes is None:
            return not (dynamic or recheck) or live(run, p, selection["assignments"].values(), dynamic=dynamic) == "PASS"
        return matches_nodes(nodes, selection, dynamic=dynamic)
    info = discover(run, run.endpoint)
    row = match(p, info)
    if not row:
        return False
    ident = row["docker_id"]
    if nodes is None:
        if live(run, p, selection["assignments"].values(), observed=info, dynamic=dynamic) != "PASS":
            return False
    elif ident == AUTO or not matches_nodes(
        nodes, dict(selection, profile=dict(p, docker_id=ident)), dynamic=dynamic
    ):
        return False
    with transaction(store) as db:
        if not current_profile(db, p):
            return False
        pinned = binding(db, p)
        if pinned:
            return ident == pinned[0]
        if ident != AUTO:
            pin_network(db, p, ident, (registry.view(db, p["server"])["latest"] or {}).get("id"), "containerlab")
    return True


def cleared(run, selection, store):
    selection = resolved(store, selection)
    if selection["profile"]["docker_id"] == AUTO:
        return False
    return addresses_clear(
        selection["profile"],
        selection["assignments"].values(),
        discover(run, run.endpoint),
    )


def live(run, profile, assigned, *, observed=None, dynamic=()):
    if observed is None:
        observed = discover(run, run.endpoint)
    if not addresses_clear(profile, assigned, observed):
        return "CONFLICT"
    if dynamic:
        pool = Network(profile["dynamic"])
        subnet = Network(profile["subnet"])
        used = set(match(profile, observed)["used"])
        blocked = set(observed["hosts"]) | set(profile["exclude"]) | {
            str(subnet.network_address), str(subnet.broadcast_address),
            profile["address"], profile["gateway"],
        }
        if any(IP(a) in pool for a in blocked - {str(subnet.network_address), str(subnet.broadcast_address)}):
            return "CONFLICT"
        if pool.num_addresses - sum(IP(a) in pool for a in used | blocked) < len(dynamic):
            return "INSUFFICIENT"
    from .clab_setup import output

    try:
        routes = json.loads(
            output(run, "ip", "-j", "-4", "route", "show", "table", "all")
        )
        if not routes or not any(
            r.get("dev") == profile["bridge"] and r.get("dst") == profile["subnet"]
            for r in routes
        ):
            return "UNKNOWN"
        for r in routes:
            if (
                r.get("dst") not in ("default", "0.0.0.0/0")
                and r.get("dev") != profile["bridge"]
                and Network(r["dst"], strict=False).overlaps(Network(profile["subnet"]))
            ):
                return "CONFLICT"
    except (ValueError, TypeError, KeyError, AttributeError):
        return "UNKNOWN"
    return "PASS"


def runner(server, session, check):
    from .lab_start_resources import Local, Remote

    options = dict(endpoint=server["docker_endpoint"], check=check)
    return Remote(session, **options) if session else Local(**options)


def matches_nodes(rows, selection, *, dynamic=()):
    p = selection["profile"]
    assigned = selection["assignments"]
    expected = set(assigned) | set(dynamic)
    if len(rows) != len(expected) or {r["hostname"] for r in rows} != expected:
        return False
    seen = set(assigned.values())
    for row in rows:
        if (
            row["state"] != "running"
            or len(row["networks"]) != 1
        ):
            return False
        network = row["networks"][0]
        if (
            network["network_id"] != p["docker_id"]
            or network["name"] != p["network"]
        ):
            return False
        host = row["hostname"]
        if host in dynamic:
            if row.get("kind") != "linux" or len(network["addresses"]) != 1:
                return False
            address = network["addresses"][0]
            subnet = Network(p["subnet"])
            try:
                addr = IP(address)
            except ValueError:
                return False
            if (address in seen or address in p["exclude"]
                    or address in {p["gateway"], p["address"]}
                    or addr not in Network(p["dynamic"])
                    or addr in {subnet.network_address, subnet.broadcast_address}):
                return False
            seen.add(address)
        elif not row["management_ip_matches"] or assigned[host] not in network["addresses"]:
            return False
    return True


def fixed_selection(control, ctx):
    from .project import load_text

    path = control.project.path(
        f"labs/{ctx['lab_id']}/generations/{ctx['generation_id']}/inputs/lab-parameters.yaml"
    )
    return load_text(path.read_text())["spec"]["management"]["external"]


def claim(control, ctx, topology, start):
    from .clab_registry_store import transaction

    key = (ctx["project_id"], ctx["lab_id"])
    selection = fixed_selection(control, ctx)
    with transaction(control.store) as db:
        verify(db, selection, control.server, *key, topology)
        if start:
            require(
                not db.execute(
                    "SELECT 1 FROM lab_network_runs WHERE project=? AND lab=?", key
                ).fetchone(),
                "同じ固定 IP を使用するラボが起動済みまたは確認中です。",
            )
            db.execute(
                "INSERT INTO lab_network_runs VALUES(?,?,?)", (*key, control.key)
            )
            return selection
        else:
            deleted = db.execute(
                "DELETE FROM lab_network_runs WHERE project=? AND lab=? AND runtime=?",
                (*key, control.key),
            )
            require(
                deleted.rowcount == 1,
                "固定 IP を使用したラボの実行記録が一致しません。",
            )
