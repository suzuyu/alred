"""Explicit lifecycle for a completed transfer. No automatic retries or privilege escalation."""

from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import time

import yaml

from .clab_environment import LocalProbeRunner, ProbeError
from .clab_ssh_probe import SSHProbeRunner
from .lab_runtime_probe import ID, encoded
from .webui.config import private_directory, read_private, atomic_private

FILE = "alred-run.clab.yaml"


def require(ok, message):
    if not ok:
        raise ProbeError(message)


def digest(data):
    return hashlib.sha256(encoded(data)).hexdigest()


def startup_hash(report, ratio=None):
    identity = [report["context"], report["images"], report["environment"]["containerlab_version"]]
    if "cpu_policy" in report:
        identity.append(dict(policy=report["cpu_policy"], required=report["resources"]["required"]["cpu"]))
    if ratio is not None:
        identity.append(dict(cpu_overcommit=ratio, required=report["resources"]["required"]["cpu"]))
    return digest(identity)


def next_operation(report, project):
    if not report.get("managed") or not report["nodes"]:
        return
    states = {n["state"] for n in report["nodes"]}
    if (
        states - {"running", "exited"}
        or report["missing_nodes"]
        or report["unsupported_nodes"]
    ):
        return
    action = "stop" if "running" in states else "destroy"
    binding_id = None
    if action == "destroy":
        from .lab_runtime_bindings import active

        binding = active(project)
        if binding:
            observed = binding["record"]["observation"]
            if (
                observed["context"] == report["context"]
                and observed["daemon_id"] == report["daemon_id"]
                and sorted(n["container_id"] for n in observed["nodes"])
                == sorted(n["container_id"] for n in report["nodes"])
            ):
                binding_id = binding["id"]
    report.update(
        next_action=action,
        release_binding=binding_id,
        action_hash=digest(
            [
                action,
                report["identity_sha256"],
                binding_id,
                sorted((n["container_id"], n["state"]) for n in report["nodes"]),
            ]
        ),
    )


def release_binding(project, ident, attempt):
    from .lab_runtime_bindings import active

    with project.locked() as db:
        current = active(project)
        require(
            current and current["id"] == ident,
            "稼働先が変更されました。撤去後の公開状態を確認してください。",
        )
        pointer = project.path(".alred/lab-runtime/current.json")
        db.execute(
            "INSERT INTO audit VALUES(?,?,?,?)",
            (time.time(), "lab-lifecycle", "lab.runtime.release.intent", ident),
        )
        db.commit()
        os.replace(pointer, pointer.with_name(f"released-{attempt}.json"))
        fd = os.open(pointer.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def local_clab_member():
    import grp

    try:
        gid = grp.getgrnam("clab_admins").gr_gid
        return gid > 0 and gid in {*os.getgroups(), os.getegid()}
    except KeyError:
        return False


def local_launch_privileged():
    import shutil
    import stat

    binary = shutil.which("containerlab")
    if not binary:
        return False
    info = os.stat(binary)
    return os.geteuid() == 0 or (
        info.st_uid == 0 and bool(info.st_mode & stat.S_ISUID) and local_clab_member()
    )


def apply_cpu_policy(report, policy):
    """Bind the server policy, but remeasure free vCPUs before deployment."""
    from .lab_start_resources import cpu_capacity

    report["cpu_policy"] = policy
    checks = report["resources"]["checks"]
    capacity = cpu_capacity(report, policy["ratio"])
    report["cpu_capacity"] = capacity
    if (checks.get("cpu") == "INSUFFICIENT" and capacity
            and capacity["available"] < capacity["required"] <= capacity["limit"]):
        checks["cpu"] = "OVERCOMMIT"
    report["startup_hash"] = startup_hash(report)


def assess_start(report, project, session, check, kind_errors):
    """Keep the strict decision and offer a separate, bounded approval if eligible."""
    from .lab_start_resources import CPU_RATIOS, checks_pass, cpu_allowance

    ratio = None
    if report["resources"]["checks"].get("cpu") == "INSUFFICIENT":
        ratio = next((r for r in CPU_RATIOS if checks_pass(report, r)), None)
    problems = blockers(report, project, session, check, ratio)
    problems.extend(kind_errors)
    if ratio:
        if not problems:
            report["cpu_overcommit"] = dict(
                cpu_allowance(report, ratio), startup_hash=startup_hash(report, ratio)
            )
        problems.append("実行サーバーの CPU 許容上限を超えています。")
    report["start_blockers"] = problems


def blockers(report, project, session, check, ratio=None):
    """Advisory at inspection, recomputed inside the execution lock on start."""
    from .lab_start_resources import checks_pass, context_blockers

    problems = context_blockers(report, project)
    if not checks_pass(report, ratio):
        if report["resources"]["checks"].get("cpu") == "INSUFFICIENT":
            capacity = report.get("cpu_capacity")
            if report["resources"].get("observed", {}).get("cpu") == 0:
                problems.append("空きが 0 vCPU のため、特別許可は利用できません。負荷が下がってから再確認してください。")
            elif capacity and capacity["required"] > 4 * capacity["available"]:
                problems.append(f"空きの 4 倍（{4 * capacity['available']} vCPU）を超えています。台数や割り当てを減らしてください。")
            else:
                problems.append("CPU の許容上限を超えています。ほかの保留条件がある場合は特別許可を利用できません。")
        else:
            problems.append("起動条件の表で不足・競合・未確認の項目を確認してください。")
    if not report["images"]["nodes"] or not report["images"]["images"] or not all(
        v.get("pinned") for v in report["images"]["images"].values()
    ):
        problems.append(
            "同じ repository の digest を確認できない Image があります。実行サーバーの Image を確認してください。"
        )
    privileged = False
    advice = ""
    try:
        if session:
            runner = SSHProbeRunner(session, check=check)
            result = runner._execute(("id", "-u"))
            from .clab_operator import launch_advice, launch_diagnosis

            uid = result["stdout"].strip()
            if result["returncode"] == 0 and re.fullmatch(r"[0-9]{1,10}", uid):
                access, details = launch_diagnosis(runner, int(uid))
                privileged = access in ("ROOT", "GROUP_AND_SUID")
                if not privileged:
                    advice = launch_advice(details)
        else:
            privileged = local_launch_privileged()
    except (ProbeError, TimeoutError, OSError, EOFError):
        check()
        privileged = False
    if not privileged:
        problems.append(
            "実行ユーザーの Containerlab 起動権限を確認できません。"
            + (advice or "標準導入の SUID 設定と clab_admins 所属を確認してください。")
            + "起動時に sudo は実行しません。"
        )
    return problems


def derived(topology, record):
    """Reconstruct from authenticated bundle bytes, never execute stored command text."""
    from copy import deepcopy

    result = deepcopy(topology)
    for name,item in record["nodes"].items():
        node=result["topology"]["nodes"][item.get("cluster",name)]
        ref = item["reference"]
        node["image"] = record["images"][ref].get("pinned")
        require(
            node["image"],
            "ローカルの Image に対応する repository digest が未確認です。管理起動を保留しました。",
        )
        node["image-pull-policy"] = "Never"
    data = yaml.safe_dump(result, sort_keys=True, allow_unicode=True).encode()
    require(
        hashlib.sha256(data).hexdigest() == record["derived_topology_sha256"],
        "起動用 topology が変わりました。再確認してください。",
    )
    return data


def run_action(action, directory, ids, session, check, *, cleanup=False, shared=False, delay=0, kind_env=None):
    from .lab_bundle_endpoints import execution_path
    from .lab_startup import MAX_MINUTES

    require(type(delay) is int and 0 <= delay <= (MAX_MINUTES * 60 if action == "start" else 0),
            "N9Kv の起動待ち時間を確認してください。")
    wait = {"timeout": 120 + delay} if delay else {}
    if kind_env is not None:
        wait={"timeout":600+delay}
    path = execution_path(str(directory)) + "/" + FILE
    if action == "stop":
        require(
            0 < len(ids) <= 512 and all(ID.fullmatch(i) for i in ids),
            "停止対象の完全な ID を確認してください。",
        )
        argv = (
            "docker",
            "--host",
            "unix:///var/run/docker.sock",
            "container",
            "stop",
            "--time",
            "20",
            *ids,
        )
    elif action in ("start", "destroy"):
        argv = (
            "containerlab",
            "deploy" if action == "start" else "destroy",
            "-t",
            path,
            *(("--keep-mgmt-net",) if action == "destroy" and shared else ()),
            *(("--cleanup",) if action=="destroy" and cleanup else ()),
        )
    else:
        raise ProbeError("未対応の操作です。")
    run = (
        SSHProbeRunner(session, timeout=120, check=check)
        if session
        else LocalProbeRunner(timeout=120, check=check)
    )
    check()
    try:
        if session:
            reply = run._execute(
                ("env", *(("-u", "KIND_EXPERIMENTAL_DOCKER_NETWORK") if kind_env is not None else ()),
                 "DOCKER_HOST=unix:///var/run/docker.sock", *(k+"="+v for k,v in (kind_env or {}).items()), *argv), **wait
            )
        else:
            if kind_env:
                wait["proxy_env"]=kind_env
            reply = run._execute(argv, **wait)
    except (TimeoutError, OSError, EOFError, ProbeError) as exc:
        raise ProbeError(
            "操作の応答を確認できません。再送せず稼働状態を照会してください。"
        ) from exc
    require(
        reply["returncode"] == 0,
        "実行サーバーの操作に失敗しました。実行権限と稼働状態を確認してください。自動再送は行いません。",
    )


# Only observe the exact managed container, never parse or return process arguments.
# Newer vrnetlab images ship Python only in their virtual environment.
WRAPPER_PYTHON = (
    "/bin/sh", "-c",
    'if [ -x /.venv/bin/python3 ]; then exec /.venv/bin/python3 "$@"; '
    'else exec /usr/bin/python3 "$@"; fi', "alred-probe",
)


KVM_PROBE = """
import os, glob
for proc in glob.glob('/proc/[0-9]*'):
    try:
        with open(proc+'/comm') as f:
            if not f.read().startswith('qemu-system-'):
                continue
        for fd in glob.glob(proc+'/fd/*'):
            if os.readlink(fd).startswith('anon_inode:kvm-vm'):
                print('kvm-vm')
                raise SystemExit
    except OSError:
        continue
"""


def observe_kvm(session, endpoint, nodes, check):
    ids = [
        n["container_id"]
        for n in nodes
        if n.get("kind") == "cisco_n9kv"
        and n["state"] == "running"
        and ID.fullmatch(n["container_id"])
    ]
    if not ids:
        return []
    runner = (
        SSHProbeRunner(session, check=check, timeout=3)
        if session
        else LocalProbeRunner(check=check, timeout=3)
    )
    deadline = time.monotonic() + 10
    results = []
    for ident in ids:
        check()
        if time.monotonic() >= deadline:
            break
        try:
            result = runner._execute(
                (
                    "docker",
                    "--host",
                    endpoint,
                    "exec",
                    ident,
                    *WRAPPER_PYTHON,
                    "-I",
                    "-S",
                    "-c",
                    KVM_PROBE,
                )
            )
            observed = (
                result["returncode"] == 0 and result["stdout"].strip() == "kvm-vm"
            )
        except (ProbeError, TimeoutError, OSError, EOFError):
            check()
            observed = False
        results.append(
            dict(container_id=ident, state="OBSERVED" if observed else "UNCONFIRMED")
        )
    return results


def usage(session, endpoint, nodes, check):
    ids = [n["container_id"] for n in nodes if n["state"] == "running"]
    if not ids or len(ids) > 64:
        return []
    run = (
        SSHProbeRunner(session, check=check)
        if session
        else LocalProbeRunner(check=check)
    )
    try:
        reply = run._execute(
            (
                "docker",
                "--host",
                endpoint,
                "stats",
                "--no-stream",
                "--no-trunc",
                "--format",
                "{{json .}}",
                *ids,
            )
        )
        rows = [json.loads(v) for v in reply["stdout"].splitlines()]
        if reply["returncode"] or sorted(r["ID"] for r in rows) != sorted(ids):
            return []
        return [
            dict(container_id=r["ID"], cpu=r["CPUPerc"][:32], memory=r["MemUsage"][:72])
            for r in rows
            if isinstance(r["CPUPerc"], str) and isinstance(r["MemUsage"], str)
        ]
    except (KeyError, TypeError, ValueError, TimeoutError, OSError, EOFError):
        check()
        return []


def validate_request(args):
    action = getattr(args, "runtime_action", None)
    confirmation = getattr(args, "runtime_confirmation", None)
    from .lab_start_resources import CPU_RATIOS

    ratio = getattr(args, "cpu_overcommit", None)
    require(ratio is None or (action == "start" and ratio in CPU_RATIOS),
            "CPU 超過は管理起動時に提示された倍率で指定してください。")
    if not action and not confirmation:
        return
    require(
        action in {"start", "stop", "destroy"}
        and ID.fullmatch(confirmation or "")
        and getattr(args, "transfer_id", None)
        and args.prepare_execution
        and not any(
            getattr(args, n, False)
            for n in (
                "reconcile_completed",
                "inspect_start",
                "inspect_runtime",
                "bind_runtime",
                "inspect_incomplete",
                "unlock_incomplete",
                "confirm_runtime_binding",
                "runtime_identity_sha256",
            )
        )
        and 1 <= len((getattr(args, "reason", None) or "").strip()) <= 500
        and not any(ord(c) < 32 for c in args.reason),
        "元転送、実行コピー、直前の確認値と操作理由を指定してください。照会・公開・復旧とは別操作です。",
    )


class Lifecycle:
    def __init__(self, args, project, server, name):
        self.action = getattr(args, "runtime_action", None)
        self.confirmation = getattr(args, "runtime_confirmation", None)
        self.cpu_ratio = getattr(args, "cpu_overcommit", None)
        self.cpu_policy = None
        self.reason = getattr(args, "reason", None)
        self.stats = not getattr(args, "_binding_check", False)
        self.project = project
        self.store = args.store
        self.server = server
        self.root = Path(args.store).absolute().parent / "lab-lifecycle"
        self.key = digest([server["id"], name])
        self.receipt = self.root / (self.key + ".json")

    @contextmanager
    def exclusive(self):
        from .runtime_locks import LockRoot

        private_directory(self.root)
        lease = LockRoot(self.root / ".locks").acquire(
            ["output:lab-server-" + digest(self.server["id"])], "offline-analysis"
        )
        try:
            yield
        finally:
            lease.release()

    def record(self):
        if not self.receipt.exists() and not self.receipt.is_symlink():
            return None
        try:
            value = json.loads(
                read_private(self.receipt, maximum=16 * 1024**2, single_link=True)
            )
            if value["phase"] not in {"starting", "running", "removed"}:
                raise ValueError
            ctx, images = value["context"], value["images"]
            if (
                ctx["server_id"] != self.server["id"]
                or images["schema_version"] != 1
                or images["state"] != "IMAGES_FIXED"
                or any(
                    images[k] != ctx[k]
                    for k in ("server_id", "server_revision", "docker_endpoint")
                )
                or not images["daemon_id"]
                or not ID.fullmatch(images["derived_topology_sha256"])
                or not isinstance(images["nodes"], dict)
                or not 1 <= len(images["nodes"]) <= 512
                or not isinstance(images["images"], dict)
            ):
                raise ValueError
            for node in images["nodes"].values():
                image = images["images"][node["reference"]]
                if not re.fullmatch(
                    r"sha256:[a-f0-9]{64}", image["id"]
                ) or not re.fullmatch(r"[^@\s]+@sha256:[a-f0-9]{64}", image["pinned"]):
                    raise ValueError
            if any(node.get("cluster") for node in images["nodes"].values()):
                mirrors=value["kind_mirrors"]
                volumes=value["kind_volumes_before"]
                if (not isinstance(mirrors,list) or len(mirrors)>16
                        or not all(isinstance(s,str) for s in mirrors)
                        or mirrors!=sorted(set(mirrors))
                        or not isinstance(volumes,list) or not all(ID.fullmatch(v) for v in volumes)
                        or volumes!=sorted(set(volumes))
                        or value["phase"]!="starting" and not ID.fullmatch(value["kind_network"])):
                    raise ValueError
            if value["phase"] != "starting":
                ids = value["ids"]
                if (
                    len(ids) != len(images["nodes"])
                    or ids != sorted(set(ids))
                    or not all(ID.fullmatch(i) for i in ids)
                ):
                    raise ValueError
            return value
        except (ValueError, KeyError, TypeError) as exc:
            raise ProbeError("起動記録を確認できません。操作を保留しました。") from exc

    def operate(
        self, *, report, topology, directory, session, files, observe, check, checkpoint
    ):
        action = self.action
        previous = self.record()
        start = action == "start"
        require(
            self.server["docker_endpoint"] == "unix:///var/run/docker.sock",
            "標準 Docker socket のみ操作できます。",
        )
        from .lab_management import check_deploy, claim, external_nodes, fixed_selection, runner
        from .lab_kind_runtime import members, approval, inventory, volume_ids
        guests=members(topology["topology"]["nodes"])
        if guests and start:
            errors=approval(report,getattr(self,"kind_profile",None))
            if errors:
                raise ProbeError(errors[0])
        path = directory / FILE
        allowance = None
        if start:
            if self.cpu_ratio is not None:
                from .lab_start_resources import cpu_allowance
                allowance = cpu_allowance(report, self.cpu_ratio)
                require(allowance, "再計測した CPU の空きが不明か、承認倍率の上限を超えています。起動前確認をやり直してください。")
            require(
                not blockers(report, self.project, session, checkpoint, self.cpu_ratio)
                and self.confirmation == startup_hash(report, self.cpu_ratio),
                "起動前の確認値・台帳・競合・リソースを再確認してください。",
            )
            require(
                not previous or previous["phase"] == "removed",
                "前回の起動記録があります。稼働状態を確認してください。",
            )
            require(
                len(topology["topology"]["nodes"]) <= 512, "管理操作は 512 台までです。"
            )
            from .lab_startup import max_delay
            delay = max_delay(topology["topology"]["nodes"])
            data = derived(topology, report["images"])
            require(
                not (
                    files.exists(path) if files else path.exists() or path.is_symlink()
                ),
                "実行済みの場所です。新しい Instance ID を指定してください。",
            )
            previous = dict(
                context=report["context"], images=report["images"], phase="starting"
            )
            if guests:
                probe=runner(self.server,session,checkpoint)
                previous["kind_volumes_before"] = volume_ids(probe, checkpoint)
                previous["kind_mirrors"] = sorted(self.kind_profile["mirrors"])
            ids = []
        else:
            require(
                previous
                and previous["phase"] == "running"
                and previous["context"] == report["context"]
                and report.get("managed")
                and report.get("next_action") == action
                and self.confirmation == report["action_hash"],
                "管理対象または確認値が一致しません。稼働状態を更新してください。",
            )
            ids = sorted(n["container_id"] for n in report["nodes"])
            require(
                ids
                and ids == previous["ids"]
                and report["daemon_id"] == previous["images"]["daemon_id"]
                and not report["missing_nodes"]
                and not report["unsupported_nodes"],
                "起動時のコンテナ集合が一致しません。",
            )
            require(
                all(n["state"] == "exited" for n in report["nodes"])
                if action == "destroy"
                else all(n["state"] in ("running", "exited") for n in report["nodes"])
                and any(n["state"] == "running" for n in report["nodes"]),
                "停止は稼働中、撤去は全台停止後に実施してください。",
            )
            data = derived(topology, previous["images"])
        shared = "bridge" in topology.get("mgmt", {})
        if start and shared:
            probe = runner(self.server, session, checkpoint)
            selection = fixed_selection(self, report["context"])
            fixed, dynamic, _ = external_nodes(topology)
            require(
                fixed == selection["assignments"]
                and check_deploy(self.store, probe, selection, dynamic=dynamic, recheck=bool(guests)),
                "外部管理網の設定・ID・固定 IP が変わりました。起動を中止します。",
            )
        check()
        attempt = secrets.token_hex(16)
        journal = self.root / (attempt + ".request.json")
        atomic_private(
            journal,
            encoded(
                dict(
                    action=action,
                    context=report["context"],
                    confirmation=self.confirmation,
                    **({"cpu_overcommit": allowance} if allowance else {}),
                    **({"cpu_policy": report["cpu_policy"], "cpu_capacity": report["cpu_capacity"]}
                       if start and "cpu_policy" in report else {}),
                    reason=self.reason,
                    at=time.time(),
                )
            ),
        )
        if start:
            if files:
                files.write_new(
                    path, io.BytesIO(data), len(data), hashlib.sha256(data).hexdigest()
                )
            else:
                with os.fdopen(
                    os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
                ) as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
            atomic_private(self.receipt, encoded(previous))
        actual = (
            files.read(path, 16 * 1024**2)
            if files
            else read_private(path, maximum=16 * 1024**2, single_link=True)
        )
        require(actual == data, "実行用 topology が変更されました。操作しません。")
        check()
        if not start:
            refreshed = observe()
            require(
                refreshed.get("action_hash") == self.confirmation,
                "操作前に状態が変わりました。再照会してください。",
            )
        if start and shared:
            selection = claim(self, report["context"], topology, True)
        options = {"shared": True} if shared else {}
        if start and delay:
            options["delay"] = delay
        if guests and start:
            from .lab_kind_options import proxy_vars
            require(volume_ids(probe,checkpoint)==previous["kind_volumes_before"],"Docker volume の構成が変わりました。")
            require(inventory(probe,checkpoint,guests)==({},[]),"既存の kind 網またはクラスタがあります。専用の実行先を指定してください。")
            options["kind_env"]=proxy_vars(self.kind_profile,topology)
        elif guests and action == "destroy":
            # Keep the remote kind network selection deterministic during teardown too.
            options["kind_env"] = {}
        run_action(action, directory, ids, session, checkpoint, **options)
        if guests and action == "destroy":
            from .lab_kind_runtime import remove_empty_network
            remove_empty_network(runner(self.server,session,checkpoint), checkpoint, guests, previous)
        after = observe()
        if start:
            require(
                after["daemon_id"] == previous["images"]["daemon_id"]
                and after["nodes"]
                and not after["missing_nodes"]
                and not after["unsupported_nodes"]
                and all(n["state"] == "running" for n in after["nodes"]),
                "起動後の一部の node が未確認です。稼働状態を照会してください。",
            )
            if shared:
                require(
                    {n["hostname"] for n in after["nodes"] if n.get("kind") == "ext-container"} == set(guests)
                    and (not guests or all(
                        net["network_id"] != after.get("kind_network")
                        for n in after["nodes"] if n["hostname"] not in guests
                        for net in n["networks"]
                    ))
                    and check_deploy(
                        self.store, probe, selection, dynamic=dynamic,
                        nodes=[n for n in after["nodes"] if n["hostname"] not in guests],
                    ),
                    "起動後の管理 IP または Network ID が一致しません。稼働状態と撤去を確認してください。",
                )
            if guests:
                require(after.get("kind_network"),"kind の専用網を確認できません。")
                previous["kind_network"]=after["kind_network"]
            previous.update(
                phase="running", ids=sorted(n["container_id"] for n in after["nodes"])
            )
        elif action == "stop":
            require(
                sorted(n["container_id"] for n in after["nodes"]) == ids
                and all(n["state"] == "exited" for n in after["nodes"]),
                "停止後の照合が未完了です。稼働状態を再確認してください。",
            )
        else:
            require(
                after["daemon_id"] == previous["images"]["daemon_id"]
                and after["state"] == "NOT_STARTED",
                "撤去後も対象が残っています。稼働状態を確認してください。",
            )
            if shared:
                from .lab_management import cleared

                require(
                    cleared(
                        runner(self.server, session, checkpoint),
                        fixed_selection(self, report["context"]),
                        self.store,
                    ),
                    "撤去後の共有管理網と固定 IP の解放を確認できません。予約を維持します。",
                )
            if report.get("release_binding"):
                release_binding(self.project, report["release_binding"], attempt)
                after["released_binding"] = report["release_binding"]
            previous.update(phase="removed")
            if shared:
                claim(self, report["context"], topology, False)
        atomic_private(self.receipt, encoded(previous))
        atomic_private(
            self.root / (attempt + ".result.json"),
            encoded(dict(action=action, state=after["state"], at=time.time())),
        )
        if start and guests:
            from .lab_kind_runtime import ready
            after["kind_ready"]=ready(probe,checkpoint,after["nodes"])
        if start:
            after["kvm"] = observe_kvm(
                session, self.server["docker_endpoint"], after["nodes"], checkpoint
            )
            after["usage"] = usage(
                session, self.server["docker_endpoint"], after["nodes"], checkpoint
            )
        if start and "cpu_policy" in report:
            after.update(cpu_policy=report["cpu_policy"], cpu_capacity=report["cpu_capacity"])
        if allowance:
            after["cpu_overcommit"] = allowance
        after.update(action=action, attempt=attempt, managed=action != "destroy")
        next_operation(after, self.project)
        return after


def verified_operation(
    control,
    server,
    request,
    bundle,
    directory,
    *,
    verify,
    revalidate,
    check,
    session=None,
    files=None,
):
    from .lab_runtime_observation import observe
    from .lab_start_inspection import inspect_start
    from .project import load_text

    def guard():
        check()
        revalidate()
        verify()

    def current():
        return observe(
            server,
            request,
            bundle,
            directory,
            verify=verify,
            revalidate=revalidate,
            check=check,
            session=session,
            control=control,
        )

    with control.exclusive():
        if control.action == "start":
            before = inspect_start(
                server,
                request,
                bundle,
                directory,
                verify=verify,
                revalidate=revalidate,
                check=check,
                session=session,
            )
            if control.cpu_policy is not None:
                apply_cpu_policy(before, control.cpu_policy)
        else:
            before = current()
        return control.operate(
            report=before,
            topology=load_text((bundle["folder"] / "topology.clab.yaml").read_text()),
            directory=directory,
            session=session,
            files=files,
            observe=current,
            check=guard,
            checkpoint=check,
        )
