"""Private, bounded Docker queries for verified kind placement and observations."""

import json
import hashlib
import re

from .clab_environment import MAX_OUTPUT, ProbeError
from .lab_endpoint_csv import NAME, member_roles

FULL = re.compile("[0-9a-f]{64}")
LABEL = "io.x-k8s.kind.cluster"
ROLE = "io.x-k8s.kind.role"
INSPECT = (
    '{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Image}},'
    '"cluster":{{json (index .Config.Labels "' + LABEL + '")}},'
    '"role":{{json (index .Config.Labels "' + ROLE + '")}},'
    '"mounts":{{json .Mounts}},"networks":{{json .NetworkSettings.Networks}},'
    '"state":{{json .State.Status}}}'
)


def require(ok):
    if not ok:
        raise ProbeError(
            "kind の専用網・コンテナ・Image・マウントを照合できません。既存クラスタと残留資源を確認してください。"
        )


def members(nodes):
    result = {}
    for key, node in nodes.items():
        if not isinstance(node, dict) or node.get("kind") != "k8s-kind":
            continue
        require(
            isinstance(key, str)
            and NAME.fullmatch(key)
            and len(key) <= 49
            and "extras" not in node
        )
        group = {
            n
            for n, v in nodes.items()
            if isinstance(v, dict)
            and v.get("kind") == "ext-container"
            and isinstance(n, str)
            and n.startswith(key + "-")
            and re.fullmatch("control-plane|worker[0-9]*", n[len(key) + 1 :])
        }
        require(
            2 <= len(group) <= 512
            and group == {key + "-" + role for role in member_roles(len(group))}
        )
        for n in group:
            require(
                not set(nodes[n]).intersection({"binds", "image", "ports", "mgmt-ipv4"})
            )
            result[n] = key
    require(
        all(
            k in result
            for k, n in nodes.items()
            if isinstance(n, dict) and n.get("kind") == "ext-container"
        )
    )
    return result


def docker(run, check, *argv):
    check()
    reply = run._execute(("docker", "--host", run.endpoint, *argv), timeout=10)
    check()
    require(
        reply.get("returncode") == 0
        and isinstance(reply.get("stdout"), str)
        and len(reply["stdout"].encode()) <= MAX_OUTPUT
    )
    return reply["stdout"]


def inventory(run, check, guests):
    names = {}
    command = (
        "container",
        "ls",
        "--all",
        "--no-trunc",
        "--format",
        '{{.ID}} {{.Names}} {{.Label "' + LABEL + '"}}',
    )
    for line in docker(run, check, *command).splitlines():
        fields = line.split()
        require(len(fields) in (2, 3) and FULL.fullmatch(fields[0]))
        if len(fields) == 3 or fields[1] in guests:
            require(
                len(fields) == 3
                and guests.get(fields[1]) == fields[2]
                and fields[1] not in names
            )
            names[fields[1]] = fields[0]
    nets = docker(
        run,
        check,
        "network",
        "ls",
        "--no-trunc",
        "--filter",
        "name=^kind$",
        "--format",
        "{{.ID}}",
    ).splitlines()
    require(len(nets) <= 1 and all(FULL.fullmatch(n) for n in nets))
    return names, nets


def volume_ids(run, check):
    values = docker(run, check, "volume", "ls", "--format", "{{.Name}}").splitlines()
    require(
        len(values) <= 10000
        and len(values) == len(set(values))
        and all(re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]*", v) for v in values)
    )
    return sorted(hashlib.sha256(v.encode()).hexdigest() for v in values)


def observe(run, check, guests, directory, record):
    names, nets = inventory(run, check, guests)
    if not names and not nets:
        if record:
            require(record.get("kind_volumes_before") == volume_ids(run, check))
        return [], None
    require(record and names.keys() == guests.keys() and len(nets) == 1)
    require(
        record.get("phase") in ("starting", "running")
        and isinstance(record.get("kind_volumes_before"), list)
        and isinstance(record.get("kind_mirrors"), list)
        and len(set(names.values())) == len(guests)
    )
    network = nets[0]
    if record["phase"] == "running":
        require(
            network == record.get("kind_network")
            and set(names.values()) <= set(record["ids"])
        )
    try:
        attached = json.loads(
            docker(
                run,
                check,
                "network",
                "inspect",
                "--format",
                "{{json .Containers}}",
                network,
            )
        )
        require(isinstance(attached, dict) and set(attached) <= set(names.values()))
        nodes = []
        owned_volumes = set()
        for member, ident in sorted(names.items()):
            row = json.loads(
                docker(run, check, "container", "inspect", "--format", INSPECT, ident)
            )
            item = record["images"]["nodes"][member]
            pin = record["images"]["images"][item["reference"]]
            require(
                isinstance(row, dict)
                and row["id"] == ident
                and row["name"] == "/" + member
                and row["cluster"] == item["cluster"] == guests[member]
                and row["role"]
                == ("control-plane" if member.endswith("-control-plane") else "worker")
                and row["image"] == pin["id"]
                and row["state"] in ("running", "exited")
                and isinstance(row["mounts"], list)
                and all(
                    isinstance(m, dict) and isinstance(m.get("Destination"), str)
                    for m in row["mounts"]
                )
                and isinstance(row["networks"], dict)
                and set(row["networks"]) == {"kind"}
                and (
                    row["state"] == "exited"
                    or (
                        ident in attached
                        and row["networks"]["kind"]["NetworkID"] == network
                    )
                )
            )
            for mount in row["mounts"]:
                if mount["Type"] == "volume":
                    volume = mount["Name"]
                    require(isinstance(volume, str) and FULL.fullmatch(volume))
                    token = hashlib.sha256(volume.encode()).hexdigest()
                    require(
                        token not in owned_volumes
                        and token not in record.get("kind_volumes_before", [])
                    )
                    owned_volumes.add(token)
            registry_mounts = [
                m
                for m in row["mounts"]
                if m["Destination"].startswith("/etc/containerd/certs.d/")
            ]
            require(len(registry_mounts) == len(record["kind_mirrors"]))
            for index, origin in enumerate(record["kind_mirrors"]):
                require(
                    any(
                        m["Destination"]
                        == f"/etc/containerd/certs.d/{origin}/hosts.toml"
                        and m["Type"] == "bind"
                        and m["RW"] is False
                        and m["Source"] == f"{directory}/.alred/registry-{index}.toml"
                        for m in registry_mounts
                    )
                )
            mounts = [m for m in row["mounts"] if m["Destination"] == "/scripts"]
            require(
                len(mounts) == 1
                and mounts[0]["Source"] == directory + "/.alred/linux"
                and mounts[0]["RW"] is False
                and mounts[0]["Type"] == "bind"
            )
            nodes.append(
                dict(
                    hostname=member,
                    container_id=ident,
                    image=item["reference"],
                    image_id=row["image"],
                    kind="ext-container",
                    state=row["state"],
                    health="UNKNOWN",
                    networks=[],
                    management_ip=None,
                    management_ip_matches=None,
                    connection_verified=False,
                )
            )
        require(
            set(volume_ids(run, check))
            == set(record.get("kind_volumes_before", [])) | owned_volumes
        )
        require(inventory(run, check, guests) == (names, nets))
        return nodes, network
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise ProbeError("kind の実行先の照会結果が不完全です。") from exc


def remove_empty_network(run, check, guests, record):
    """Remove only the same dedicated, empty network after a successful destroy."""

    net = record["kind_network"]
    require(FULL.fullmatch(net) and record["phase"] == "running")
    names, nets = inventory(run, check, guests)
    require(not names)
    if not nets:
        return
    require(nets == [net] and volume_ids(run, check) == record["kind_volumes_before"])
    attached = docker(
        run, check, "network", "inspect", "--format", "{{json .Containers}}", net
    )
    require(attached.strip() == "{}")
    current = docker(run, check, "info", "--format", "{{json .ID}}")
    require(current.strip() == json.dumps(record["images"]["daemon_id"]))
    require(inventory(run, check, guests) == ({}, [net]))
    docker(run, check, "network", "rm", net)


def pull_issue(text):
    # Return fixed categories only. Never send kubelet messages to the UI or audit log.
    message = text.lower()
    for pattern, hint in (
        (r"proxyconnect|proxy authentication", "Proxy"),
        (
            r"no such host|temporary failure in name resolution|server misbehaving",
            "DNS",
        ),
        (r"x509|tls:|certificate signed", "TLS・CA"),
        (
            r"unauthorized|forbidden|pull access denied|imagepullsecret",
            "Registry 認証・権限",
        ),
        (r"manifest unknown|not found", "Image 名・タグ"),
        (r"errimagepull|imagepullbackoff", "Registry 接続・Image 取得"),
    ):
        if re.search(pattern, message):
            return hint
    return None


def ready(run, check, nodes):
    guests = {n["hostname"]: n for n in nodes if n["kind"] == "ext-container"}
    cp = next(n for k, n in guests.items() if k.endswith("-control-plane"))
    cmd = (
        "exec",
        cp["container_id"],
        "kubectl",
        "--request-timeout=6s",
        "--kubeconfig=/etc/kubernetes/admin.conf",
        "get",
    )

    def rows(what, opts):
        # No Secret values, pod specs or kubeconfig leave the control plane.
        template = '{range .items[*]}{.metadata.name}{" "}{.spec.nodeName}{" "}{.status.conditions[?(@.type=="Ready")].status}{"\\n"}{end}'
        return [
            v.split()
            for v in docker(
                run, check, *cmd, what, *opts, "-o", "jsonpath=" + template
            ).splitlines()
        ]

    result = dict(nodes="UNKNOWN", system_pods="UNKNOWN")
    if not all(v["state"] == "running" for v in guests.values()):
        return result
    try:
        values = rows("nodes", ())
        result["nodes"] = (
            "PASS"
            if sorted(values) == [[h, "True"] for h in sorted(guests)]
            else "PENDING"
        )
        pods = rows("pods", ("-n", "kube-system"))
        targets = [
            (p, cp["hostname"])
            for p in (
                "kube-apiserver",
                "kube-scheduler",
                "kube-controller-manager",
                "etcd",
            )
        ]
        targets.extend((p, h) for p in ("kube-proxy", "kindnet") for h in guests)
        targets.append(("coredns", None))

        def ok(prefix, host):
            matching = [
                v
                for v in pods
                if v
                and v[0].startswith(prefix + "-")
                and (host is None or len(v) > 1 and v[1] == host)
            ]
            return matching and all(
                len(v) == 3 and v[1] in guests and v[-1] == "True" for v in matching
            )

        result["system_pods"] = "PASS" if all(ok(*v) for v in targets) else "PENDING"
        if result["system_pods"] == "PENDING":
            query = r'jsonpath={range .items[*].status.containerStatuses[*]}{.state.waiting.reason}{" "}{.state.waiting.message}{"\n"}{end}'
            issue = pull_issue(
                docker(run, check, *cmd, "pods", "-n", "kube-system", "-o", query)
            )
            if issue:
                result["issue"] = issue
    except (ProbeError, TimeoutError, OSError, EOFError):
        check()
    return result


def approval(report, profile):
    guests = [item for item in report["images"]["nodes"].values() if "cluster" in item]
    pin = (profile or {}).get("approved_image")
    if (
        not pin
        or len({item["cluster"] for item in guests}) != 1
        or report["resources"].get("management_mode") not in ("isolated", "external")
        or (report["resources"].get("management_mode") == "external"
            and report["resources"].get("checks", {}).get("management_network") != "PASS")
        or any(
            report["images"]["images"][i["reference"]].get("pinned") != pin
            for i in guests
        )
    ):
        return ["管理網の確認結果と取得設定の承認済み Node Image digest を確認してください。"]
    if report["environment"].get("containerlab_version") not in ("0.83.0", "v0.83.0"):
        return ["kind の管理起動は Containerlab 0.83.0 での受入を想定しています。"]
    return []
