"""Bounded pre-start checks. No writes, deployment or free-form command input."""

from datetime import datetime, timezone
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil

from .clab_environment import ProbeError, LocalProbeRunner
from .clab_ssh_probe import SSHProbeRunner
from .clab_servers import _path, CPU_RATIOS as SERVER_RATIOS
from .lab_sizing import LEGACY_ENV, cpu_limit, total
from .runtime_capacity import DEFAULT, inspect_capacity
from .lab_runtime_probe import response as checked_response

GIB = 1024**3
FRESH_SECONDS = 60
MANUAL_GUIDE_SECONDS = 24 * 60 * 60


class Fixed:
    networks = ()

    def expected(self, name):
        base = ("docker", "--host", self.endpoint)
        commands = {
            "memory": ("cat", "/proc/meminfo"),
            "load": ("cat", "/proc/loadavg"),
            "kvm": ("test", "-c", "/dev/kvm"),
            "routes": ("ip", "-j", "-4", "route", "show", "table", "all"),
            "names": (*base, "container", "ls", "--all", "--format", "{{json .Names}}"),
            "networks": (
                *base,
                "network",
                "ls",
                "--no-trunc",
                "--format",
                "{{json .ID}}",
            ),
        }
        if name == "subnets" and self.networks:
            return (
                *base,
                "network",
                "inspect",
                "--format",
                "[{{json .Id}},{{json .Name}},{{json .IPAM.Config}}]",
                *self.networks,
            )
        if name not in commands:
            raise ProbeError("未対応の起動前確認です。")
        return commands[name]


class Local(Fixed, LocalProbeRunner):
    def __init__(self, **options):
        super().__init__(**options)
        for cmd in ("cat", "test", "ip"):
            self.binaries[cmd] = shutil.which(cmd, path=os.defpath + ":/usr/sbin:/sbin")


class Remote(Fixed, SSHProbeRunner):
    pass


def requirements(topology, *, config=None):
    layout = topology["topology"]
    env = {
        **LEGACY_ENV,
        **layout.get("kinds", {}).get("cisco_n9kv", {}).get("env", {}),
    }
    allocations = []
    linux = 0
    guests = 0
    from .lab_delivery import mode
    startup = True
    delivery_mode = mode(layout)
    nodes = layout["nodes"]
    for name, node in nodes.items():
        if node["kind"] == "cisco_n9kv":
            values = {**env, **node.get("env", {})}
            allocations.append(dict(cpu=int(values["QEMU_SMP"]), memory_mib=int(values["QEMU_MEMORY"])))
            startup &= delivery_mode != "invalid" and not node.get("exec")
        elif node["kind"] == "arista_ceos":
            startup &= node.get("startup-config")==f"startup-config/{name}_run.txt" and not node.get("exec")
        elif node["kind"] == "linux":
            linux += 1
        else:
            guests += node["kind"] == "ext-container"
            startup &= node["kind"] in ("ext-container","k8s-kind")
    if guests or any(n["kind"]=="k8s-kind" for n in nodes.values()):
        from .lab_kind_runtime import members
        try:
            owners=members(nodes)
            startup &= bool(owners) and all(nodes[n].get("startup-config") and nodes[n].get("kubeconfig") for n in set(owners.values()))
        except ProbeError:
            startup=False
    need = total(len(allocations), dict(cpu=0, memory_mib=0), allocations, linux, guests, config)
    from .lab_composition_platforms import add_estimate
    add_estimate(need,layout)
    return dict(
        cpu=need["cpu"],
        memory_mib=need["memory_mib"],
        docker_bytes=need["docker_gib"] * GIB,
        execution_bytes=need["execution_gib"] * GIB,
        startup_config=bool(startup and nodes),
        kvm=not nodes or any(
            n["kind"] not in {"linux", "arista_ceos","ext-container","k8s-kind"} for n in nodes.values()
        ),
        no_public_ports=not any(
            "ports" in n for n in [*nodes.values(), *layout.get("kinds", {}).values()]
        ),
    )


def response(run, name):
    try:
        return checked_response(run, name)
    except ProbeError as exc:
        # A missing optional utility is unknown. Cancellation, authorisation
        # and the global deadline are still checked outside this projection.
        run.checkpoint()
        raise ValueError from exc


def networks(run):
    ids = [
        json.loads(line)
        for line in response(run, "networks").splitlines()
        if line.strip()
    ]
    if (
        not 1 <= len(ids) <= 128
        or any(
            not isinstance(v, str) or not re.fullmatch("[a-f0-9]{64}", v) for v in ids
        )
        or len(set(ids)) != len(ids)
    ):
        raise ValueError
    run.runner.networks = tuple(ids)
    rows = [
        json.loads(line)
        for line in response(run, "subnets").splitlines()
        if line.strip()
    ]
    if len(rows) != len(ids) or sorted(r[0] for r in rows) != sorted(ids):
        raise ValueError
    result = []
    for _, name, config in rows:
        if (
            not isinstance(name, str)
            or not name
            or not config
            and name not in ("none", "host")
        ):
            raise ValueError
        result.append(
            (name, [ipaddress.ip_network(entry["Subnet"]) for entry in config or []])
        )
    return result


def usage(run, root, directory, required):
    from .clab_image_load_capacity import remote_capacity

    paths = dict(docker=root, staging=str(directory))
    if isinstance(run.runner, Remote):
        capacity, relation = remote_capacity(paths, run, DEFAULT, run.checkpoint)
        same = relation == "same"
        if relation == "unknown":
            raise ValueError
    else:
        if any(
            Path(path).resolve() != Path(path) or not Path(path).is_dir()
            for path in paths.values()
        ):
            raise ValueError
        same = Path(root).stat().st_dev == Path(directory).stat().st_dev

        def capacity(role, amount):
            return inspect_capacity(paths[role], amount)

    docker = required["docker_bytes"]
    work = required["execution_bytes"]
    return dict(
        docker=capacity("docker", docker + work if same else docker),
        execution=capacity("staging", docker + work if same else work),
        shared=same,
    )


def available_cpu(count, loadavg):
    """Conservative headroom estimate shared by setup and lab inspection."""
    if not isinstance(loadavg, str):
        return None
    try:
        load = float(loadavg.split()[0])
    except (ValueError, IndexError):
        return None
    if type(count) is not int or count <= 0 or not math.isfinite(load) or load < 0:
        return None
    return max(count - math.ceil(load), 0)


def evaluate(topology, info, directory, run):
    required = requirements(topology)
    result = dict(required=required, observed={}, checks={})
    if isinstance(topology.get("mgmt"), dict):
        result["management_mode"] = "external" if "bridge" in topology["mgmt"] else "isolated"
    seen = result["observed"]
    checks = result["checks"]
    checks["startup_config"] = "PASS" if required["startup_config"] else "UNKNOWN"
    checks["host_ports"] = "NONE" if required["no_public_ports"] else "UNKNOWN"

    def cpu():
        free = available_cpu(info["NCPU"], response(run, "load"))
        if free is None:
            return "UNKNOWN"
        seen["cpu"] = free
        return "PASS" if seen["cpu"] >= required["cpu"] else "INSUFFICIENT"

    def memory():
        total = info["MemTotal"]
        m = re.findall(r"^MemAvailable:\s+([0-9]+) kB$", response(run, "memory"), re.M)
        if type(total) is not int or total <= 0 or len(m) != 1:
            raise ValueError
        seen["memory_mib"] = min(total // 1024**2, int(m[0]) // 1024)
        return (
            "PASS" if seen["memory_mib"] >= required["memory_mib"] else "INSUFFICIENT"
        )

    def kvm():
        code = run("kvm", run.expected("kvm"))["returncode"]
        return (
            {0: "PASS", 1: "UNAVAILABLE"}.get(code, "UNKNOWN")
            if type(code) is int
            else "UNKNOWN"
        )

    def names():
        prefix = "clab-" + topology["name"] + "-"
        values = [
            json.loads(line)
            for line in response(run, "names").splitlines()
            if line.strip()
        ]
        if any(not isinstance(v, str) or not v for v in values):
            raise ValueError
        return "CONFLICT" if any(v.startswith(prefix) for v in values) else "PASS"

    def management():
        mgmt = topology["mgmt"]
        subnet = ipaddress.IPv4Network(mgmt["ipv4-subnet"])
        seen["management_subnet"] = str(subnet)
        if "bridge" in mgmt:
            from .lab_management import external_nodes, live
            selection = info["external"]
            _, dynamic, _ = external_nodes(topology)
            return live(run, selection["profile"], selection["assignments"].values(), dynamic=dynamic)
        if any(
            name == mgmt.get("network", "clab")
            or any(n.version == 4 and n.overlaps(subnet) for n in subnets)
            for name, subnets in networks(run)
        ):
            return "CONFLICT"
        routes = json.loads(response(run, "routes"))
        if not isinstance(routes, list) or not routes:
            raise ValueError
        for row in routes:
            if row["dst"] not in ("default", "0.0.0.0/0") and ipaddress.IPv4Network(
                row["dst"], strict=False
            ).overlaps(subnet):
                return "CONFLICT"
        return "PASS"

    def storage():
        if not _path(info["DockerRootDir"]):
            raise ValueError
        values = usage(run, info["DockerRootDir"], directory, required)
        seen["shared_disk"] = values["shared"]
        for role in ("docker", "execution"):
            seen[role + "_bytes"] = values[role]["available_bytes"]
        statuses = {values[role]["status"] for role in ("docker", "execution")}
        if "unknown" in statuses:
            return "UNKNOWN"
        return "PASS" if statuses <= {"ok", "warning"} else "INSUFFICIENT"

    for key, fn in [
        ("cpu", cpu),
        ("memory", memory),
        ("kvm", kvm),
        ("runtime_name", names),
        ("management_network", management),
        ("storage", storage),
    ]:
        if key == "kvm" and not required["kvm"]:
            checks[key] = "NOT_REQUIRED"
            continue
        if run is None:
            checks[key] = "UNKNOWN"
            continue
        run.checkpoint()
        try:
            checks[key] = fn()
        except (
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            RecursionError,
            OSError,
        ):
            checks[key] = "UNKNOWN"
        run.checkpoint()
    return result


def guidance(report, project, now=None, *, expected_revision=..., managed=False):
    """Generate only at display time, never persisted with a Web job."""
    command, _ = guidance_decision(report, project, now, expected_revision=expected_revision, managed=managed)
    return command


def guidance_decision(report, project, now=None, *, expected_revision=..., managed=False):
    if report.get("phase") != "START_INSPECTED" or report.get("state") != "NO_EXISTING_RUNTIME":
        return None, ["対象ラボの稼働状態を照会してください。"]
    if not checks_pass(report):
        return None, ["起動条件の表で不足・競合・未確認の項目を確認してください。"]
    if not managed and any(n.get("cluster") for n in report.get("images", {}).get("nodes", {}).values()):
        return None, ["kind の手動起動には管理者による手動管理の確認が必要です。"]
    problems = context_blockers(report, project, now, expected_revision, manual=True)
    if problems:
        return None, problems
    return (
        "cd "
        + shlex.quote(report["context"]["execution_directory"])
        + " && env -u DOCKER_CONTEXT DOCKER_HOST=unix:///var/run/docker.sock containerlab deploy -t topology.clab.yaml"
    ), []


CPU_RATIOS = SERVER_RATIOS[1:]


def cpu_capacity(report, ratio):
    resources = report.get("resources", {})
    free = resources.get("observed", {}).get("cpu")
    need = resources.get("required", {}).get("cpu")
    if ratio not in SERVER_RATIOS or any(type(v) is not int or v <= 0 for v in (free, need)):
        return None
    return dict(limit=cpu_limit(free, float(ratio)), available=free, required=need,
                usage=round(need / free, 4))


def cpu_allowance(report, ratio):
    """A one-start ceiling, never a replacement for the measured CPU count."""
    capacity = cpu_capacity(report, ratio)
    if (not capacity or ratio not in CPU_RATIOS
            or float(ratio) <= float(report.get("cpu_policy", {}).get("ratio", "1"))
            or capacity["required"] > capacity["limit"]):
        return None
    return dict(ratio=ratio, limit=capacity["limit"], available=capacity["available"],
                required=capacity["required"])


def checks_pass(report, ratio=None):
    checks = report.get("resources", {}).get("checks", {})
    keys = {
        "startup_config",
        "host_ports",
        "cpu",
        "memory",
        "kvm",
        "runtime_name",
        "management_network",
        "storage",
    }
    expected = dict.fromkeys(keys, "PASS")
    expected["host_ports"] = "NONE"
    if report.get("resources", {}).get("required", {}).get("kvm") is False:
        expected["kvm"] = "NOT_REQUIRED"
    if "cpu_policy" in report:
        capacity = cpu_capacity(report, report["cpu_policy"]["ratio"])
        if not capacity or report.get("cpu_capacity") != capacity:
            return False
        if capacity["required"] > capacity["limit"]:
            if ratio is None:
                return False
            expected["cpu"] = "INSUFFICIENT"
        elif capacity["required"] > capacity["available"]:
            expected["cpu"] = "OVERCOMMIT"
    if ratio is not None:
        allowance = cpu_allowance(report, ratio)
        if not allowance:
            return False
        if "cpu_policy" not in report and allowance["required"] > allowance["available"]:
            expected["cpu"] = "INSUFFICIENT"
    return checks == expected


def readiness(report):
    """Summarize the inspection without turning it into a reusable approval."""
    images = report["images"]["images"]
    unpinned = sorted(ref for ref, row in images.items() if not row.get("pinned"))
    state = "BLOCKED"
    passed = checks_pass(report)
    if report["state"] == "EXISTING_RUNTIME":
        state = "EXISTING_RUNTIME"
    elif (
        report["state"] == "NO_EXISTING_RUNTIME"
        and passed
        and images
        and report["images"]["nodes"]
        and not unpinned
        and report.get("start_blockers") == []
        and report.get("startup_hash")
    ):
        state = "CHECKS_PASSED"
    return dict(
        state=state,
        image_count=len(images),
        unpinned=unpinned,
        node_count=len(report["images"]["nodes"]),
        checks_passed=passed,
    )


def inspection_window(report, now=None, *, manual=False):
    """Only manual instructions can outlive the managed launch freshness window."""
    current = now or datetime.now(timezone.utc)
    try:
        start = datetime.fromisoformat(report["environment"]["started_at"])
        finish = datetime.fromisoformat(report["observed_at"])
        if not start <= finish <= current:
            return 0, "確認時刻が一致しません。時刻を確認して再実行してください。"
        age = (current - (finish if manual else start)).total_seconds()
    except (ValueError, TypeError, KeyError):
        return 0, "確認時刻を取得できません。起動前確認をやり直してください。"
    if manual:
        if age >= MANUAL_GUIDE_SECONDS:
            return 0, "起動前確認の完了から 24 時間が経過しました。同じ転送記録で起動前確認をやり直してください。"
        return int(MANUAL_GUIDE_SECONDS - age), None
    if age >= FRESH_SECONDS:
        return 0, f"確認開始から {FRESH_SECONDS} 秒以上経過しました。同じ転送記録で起動前確認をやり直してください。"
    return int(FRESH_SECONDS - age), None


def context_blockers(report, project, now=None, expected_revision=..., *, manual=False):
    from .lab_runtime_bindings import active
    from .lab_project_inventory import verify_fixed_plan

    if report.get("phase") != "START_INSPECTED" or report.get("state") != "NO_EXISTING_RUNTIME":
        return ["対象ラボの稼働状態を照会してください。"]
    problems = []
    context = report["context"]
    with project.locked(readonly=True) as db:
        state = project._inspect(db)
        lab = state.get("lab")
        if not lab:
            problems.append("台帳が未公開です。対象世代の差分を確認し、台帳を公開してください。")
        elif (state["project"]["id"] != context["project_id"]
              or any(lab[k] != context[k] for k in ("generation_id", "lab_id"))
              or (expected_revision is not ... and state["current"] != expected_revision)):
            problems.append("公開台帳が対象世代と一致しません。ラボ一覧で公開中の世代を確認してください。")
        if state["pending"]:
            problems.append("台帳の更新が未完了です。更新状態を確認してください。")
        if state["drift"]:
            problems.append("公開台帳と現在の内容に差異があります。差分を確認してください。")
        if active(project):
            problems.append("稼働先が登録済みです。稼働状態を照会してください。")
        if not problems:
            verify_fixed_plan(project, db, lab)
    _, issue = inspection_window(report, now, manual=manual)
    if issue:
        problems.append(issue)
    if context["docker_endpoint"] != "unix:///var/run/docker.sock":
        problems.append("標準の Docker socket を使用する実行先を選んでください。")
    if not _path(context["execution_directory"]):
        problems.append("実行用フォルダーのパスを確認してください。")
    return problems
