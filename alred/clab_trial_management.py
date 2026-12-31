"""Opt-in external connectivity for fixed trial topologies only."""

from ipaddress import IPv4Network
import subprocess

from . import lab_management as net
from .clab_registry_store import transaction
from .lab_lifecycle import require


def select(db, server, scope, identity, pattern, label, nonce):
    from .clab_servers import ServerError
    from .clab_trials import topology

    top, _ = topology("preview", pattern, "preview")
    lab = "trial-" + nonce
    option = next(
        (
            o
            for o in net.options(db, scope, identity, lab)
            if o["profile"]["server"] == server["id"]
            and o["profile"]["network"] == label
        ),
        None,
    )
    if (
        server["transport"] != "ssh"
        or not option
        or option["current"]
        or IPv4Network(option["profile"]["subnet"]).overlaps(
            IPv4Network("192.0.2.0/30")
        )
    ):
        raise ServerError(
            "SSH 実行サーバーの利用可能な管理網を選択してください。試験データ網との重複は使用できません。"
        )
    return net.allocate(
        db,
        scope,
        identity,
        lab,
        list(top["topology"]["nodes"]),
        dict(profile=option["profile"], assignments={}),
    )


def apply(top, configs, external):
    management = net.management(external)
    top["mgmt"] = net.topology_management(management)
    for host, node in top["topology"]["nodes"].items():
        del node["network-mode"]
        address = external["assignments"][host]
        node["mgmt-ipv4"] = address
        if host in configs:
            configs[host] = net.nx_config(configs[host], address, management)
            node["env"]["CLAB_MGMT_PASSTHROUGH"] = "true"


def data_routes(routes, host, external):
    """Remove only the expected management routes before checking the data link."""
    profile = external["profile"]
    connected = default = False
    data = []
    for line in routes:
        fields = line.split()
        if "eth0" not in fields:
            data.append(line)
            continue
        if fields[:5] == ["default", "via", profile["address"], "dev", "eth0"]:
            require(not default, "管理用の既定経路が重複しています。")
            default = True
        else:
            require(
                not connected
                and fields[:3] == [profile["subnet"], "dev", "eth0"]
                and "src" in fields
                and fields[fields.index("src") + 1 : fields.index("src") + 2]
                == [external["assignments"][host]],
                "管理用の直結経路と固定 IP を確認できません。データ疎通試験を中止します。",
            )
            connected = True
    require(connected, "管理用の直結経路が見つかりません。")
    return data


def reserve(store, state, external):
    key = state["project_identity"], "trial-" + state["test_id"]
    with transaction(store) as db:
        require(
            not db.execute(
                "SELECT 1 FROM lab_addresses WHERE project=? AND lab=?", key
            ).fetchone(),
            "試験 ID に既存の予約があります。",
        )
        net.allocate(
            db, state["project"], *key, list(external["assignments"]), external, "trial"
        )
        db.execute(
            "INSERT INTO lab_network_runs VALUES(?,?,?)", (*key, state["runtime_name"])
        )


def release(store, run, state, external):
    p = external["profile"]
    require(
        net.cleared(run, external, store),
        "共有管理網と試験 IP の撤去を確認してください。",
    )
    key = state["project_identity"], "trial-" + state["test_id"]
    with transaction(store) as db:
        found = db.execute(
            "SELECT runtime FROM lab_network_runs WHERE project=? AND lab=?", key
        ).fetchone()
        if not found:
            return
        require(
            found[0] == state["runtime_name"], "試験の管理 IP の所有者が変わりました。"
        )
        records = db.execute(
            "SELECT hostname,ip FROM lab_addresses WHERE project=? AND lab=? AND server=? AND network=?",
            (*key, p["server"], p["network"]),
        ).fetchall()
        require(
            dict(records) == external["assignments"], "試験 IP の予約が変更されました。"
        )
        net.audit(
            db,
            "trial",
            "release",
            dict(project=key[0], lab=key[1], assignments=external["assignments"]),
        )
        db.execute("DELETE FROM lab_network_runs WHERE project=? AND lab=?", key)
        db.execute("DELETE FROM lab_addresses WHERE project=? AND lab=?", key)


def reachable(run, rows, external):
    assigned = external["assignments"]
    net.topology_management(net.management(external))
    require(
        1 <= len(rows) <= 3 and net.matches_nodes(rows, external),
        "起動先の Network ID と管理 IP を確認できません。",
    )
    results = {}
    for host, address in sorted(assigned.items()):
        run.check()
        try:
            result = subprocess.run(
                ["/usr/bin/ping", "-4", "-n", "-c", "3", "-W", "2", "-w", "8", address],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env={"LC_ALL": "C"},
                timeout=10,
                check=False,
            )
            results[host] = (
                result.returncode == 0
                and b"3 packets transmitted, 3 received," in result.stdout
            )
        except (OSError, subprocess.TimeoutExpired):
            results[host] = False
    return results
