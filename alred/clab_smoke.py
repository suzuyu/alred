"""Fixed, isolated trial templates. Never authorize a normal lab, arbitrary topology or command."""

from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
from types import SimpleNamespace

import yaml

from . import clab_setup as setup, lab_lifecycle as life, lab_runtime_probe as runtime
from .clab_environment import ProbeError
from .clab_remote_files import RemoteFiles
from .clab_servers import ServerError, _id
from .lab_runtime_identity import runtime_name
from .lab_start_inspection import inspect_start
from .webui.config import private_directory, atomic_private, read_private

from .constants import DEFAULT_LINUX_KIND_IMAGE as IMAGE

APPROVED = "sha256:fbda2f8260f4888d4a98a40ba3f5423a1953aabaaa6f1a26c63fc59fcc49f426"
SOCKET = "unix:///var/run/docker.sock"
BATCH = dict(stage="smoke", action="run", approve="start-ping-stop-destroy")
MUTATIONS = ("start", "ping", "stop", "destroy")
require = life.require


class SmokeError(ServerError):
    pass


def validate(plan):
    if "pattern" in plan:
        from .clab_trials import validate as trial

        return trial(plan)
    if plan == BATCH:
        return dict(plan)
    action = plan.get("action")
    setup.require(
        action in ("prepare", "inspect", *MUTATIONS)
        and set(plan)
        == (
            {"stage", "action"}
            if action == "prepare"
            else {"stage", "action", "test_id"}
        )
        and (
            action == "prepare"
            or isinstance(plan["test_id"], str)
            and re.fullmatch("[0-9a-f]{32}", plan["test_id"])
        ),
        "Linux 動作確認の操作と試験 ID を確認してください。",
    )
    return dict(plan)


def lab(root, expected):
    from .project import Project

    project = Project(Path(root))
    with project.locked(readonly=True) as db:
        meta = project.meta(db)
        setup.require(
            meta["id"] == expected and meta["environment"].lower() == "lab",
            "登録された lab Project の直下で実施してください。",
        )


def recipe(name):
    return {
        "name": name,
        "mgmt": {
            "network": name,
            "ipv4-subnet": "198.18.255.240/28",
            "external-access": False,
        },
        "topology": {
            "nodes": {
                k: {"kind": "linux", "image": IMAGE, "network-mode": "none"}
                for k in ("left", "right")
            },
            "links": [{"endpoints": ["left:eth1", "right:eth1"]}],
        },
    }


def command(run, *args):
    code, text = setup.read(run, *args)
    require(
        code == 0,
        "実行先の応答を取得できません。同じ試験 ID で状態を照会してください。",
    )
    return text


def preflight(run, session, server, project, resources, workspace, top, tid):
    from .clab_operator import launch_diagnosis

    if not session:
        require(
            all(
                run.binaries[k] and run.binaries[k] == shutil.which(k)
                for k in ("containerlab", "docker")
            ),
            "実行時の PATH と診断の実行ファイルが異なります。優先パスを確認してください。",
        )
    others, profiles, catalog = resources()
    root = server["runtime_root"]
    diag = setup.inspect(
        run,
        server,
        setup.validate(dict(account="existing", root=root)),
        [],
        others,
        profiles,
        catalog,
        project,
    )
    prep = setup.preparation(diag, server)
    require(
        prep == "ready",
        "登録した作業ディレクトリの存在と書き込み権限を確認してください。"
        if prep == "workspace"
        else "サーバーを再診断し、運用ユーザー・Docker・作業場所を確認してください。未完了項目 "
        + prep,
    )
    login = diag["login"]
    access = diag.get("launch_access") or launch_diagnosis(run, login["uid"])[0]
    inst = diag["installation"]
    require(
        access in ("ROOT", "GROUP_AND_SUID")
        and inst["binary"]
        and inst["state"] not in ("照合不能", "併存・別実体が優先"),
        "導入状況と運用ユーザーの起動権限を確認し、本人で再診断してください。",
    )
    binary_hash = command(run, "sha256sum", "--", inst["binary"]).split(" ")[0]
    require(
        re.fullmatch("[a-f0-9]{64}", binary_hash),
        "Containerlab の実体を確認できません。",
    )
    source = yaml.safe_dump(top).encode()
    path = workspace / "topology.clab.yaml"
    sha = hashlib.sha256(source).hexdigest()

    def verify():
        require(
            read_private(path, 65536, single_link=True) == source,
            "固定構成が変わりました。",
        )

    bundle = dict(
        folder=workspace,
        manifest=dict(
            execution_directory=root,
            runtime_name=top["name"],
            files=[dict(path=path.name, sha256=sha)],
        ),
    )
    request = dict(
        project_id=project,
        workspace_id="smoke",
        lab_id="linux",
        instance_id=tid,
        generation_id=tid,
        transfer_id=tid,
        sha256=sha,
    )
    report = inspect_start(
        server,
        request,
        bundle,
        root,
        verify=verify,
        revalidate=run.check,
        session=session,
    )
    require(
        report["state"] == "NO_EXISTING_RUNTIME",
        "同名の試験が存在します。状態を照会してください。",
    )
    checks = report["resources"]["checks"]
    bad = [k for k, v in checks.items() if v not in ("PASS", "NONE", "NOT_REQUIRED")]
    require(
        not bad,
        "容量・競合の確認が必要です。診断に戻って確認してください。 " + ", ".join(bad),
    )
    images = report["images"]
    for ref, img in images["images"].items():
        if ref.startswith(IMAGE.rsplit(":", 1)[0] + ":"):
            require(
                img.get("pinned") == IMAGE.rsplit(":", 1)[0] + "@" + APPROVED,
                "承認済み digest の Linux Image が必要です。Container image 管理で配置を確認してください。",
            )
        else:
            require(
                ref.startswith("vrnetlab/cisco_n9kv:"),
                "N9Kv Image を確認してください。",
            )
            img.setdefault("pinned", img["id"])
    return dict(
        images=images,
        login=login,
        installation=inst,
        binary_sha256=binary_hash,
        version=diag["containerlab"]["version"],
        docker_version=diag["docker"]["version"],
        checks=checks,
    )


def private_parents(root, parent, create):
    current = root
    for part in (None, *parent.relative_to(root).parts):
        if part is not None:
            current /= part
            if create:
                current.mkdir(mode=0o700, exist_ok=True)
        info = current.lstat()
        require(
            current.resolve(strict=True) == current
            and current.is_dir()
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o077,
            "試験先の親ディレクトリの所有者・権限・種類を確認してください。",
        )


def transfer(session, folder, data, check, mode, *, root, configs=None):
    """Write only the verified recipe and fixed startup files in an exclusively created directory."""
    config_dir = folder / "startup-config"
    extra = {
        config_dir / (name + "_run.txt"): value.encode()
        for name, value in (configs or {}).items()
    }
    expected = {life.FILE} | ({"startup-config"} if extra else set())
    path = folder / life.FILE
    sha = hashlib.sha256(data).hexdigest()
    check()
    if session:
        with RemoteFiles(session, str(root), check=check) as files:
            if mode == "create":
                files.mkdir_new(folder)
                files.write_new(path, io.BytesIO(data), len(data), sha)
            files.directory(folder)
            files.verify(path, len(data), sha, 0o600)
            for f, value in extra.items():
                if mode == "create":
                    files.write_new(
                        f,
                        io.BytesIO(value),
                        len(value),
                        hashlib.sha256(value).hexdigest(),
                    )
                require(files.read(f, 65536) == value, "起動設定が変わりました。")
            if mode == "remove":
                require(
                    set(files.client.listdir(str(folder))) == expected
                    and (
                        not extra
                        or set(files.client.listdir(str(config_dir)))
                        == {f.name for f in extra}
                    ),
                    "試験ディレクトリに残存物があります。管理者が確認してください。",
                )
                files.checkpoint()
                for f in extra:
                    files.checkpoint()
                    files.client.remove(str(f))
                if extra:
                    files.client.rmdir(str(config_dir))
                files.client.remove(str(path))
                files.client.rmdir(str(folder))
                require(
                    not files.exists(folder), "試験フォルダーの撤去を確認できません。"
                )
    else:
        private_parents(root, folder.parent, mode == "create")
        if mode == "create":
            folder.mkdir(mode=0o700)
            with os.fdopen(
                os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
            ) as out:
                out.write(data)
        require(
            folder.resolve() == folder
            and folder.stat().st_uid == os.getuid()
            and not folder.stat().st_mode & 0o077
            and read_private(path, 65536, single_link=True) == data,
            "試験用の配置先・構成を確認してください。",
        )
        if extra:
            private_parents(root, config_dir, mode == "create")
            for f, value in extra.items():
                if mode == "create":
                    with os.fdopen(
                        os.open(f, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
                    ) as out:
                        out.write(value)
                require(
                    read_private(f, 65536, single_link=True) == value,
                    "起動設定が変わりました。",
                )
        if mode == "remove":
            require(
                {f.name for f in folder.iterdir()} == expected
                and (not extra or set(config_dir.iterdir()) == set(extra)),
                "試験フォルダーに残存物があります。",
            )
            check()
            for f in extra:
                f.unlink()
            if extra:
                config_dir.rmdir()
            path.unlink()
            folder.rmdir()


def absent(session, folder, check, *, root=None):
    """Require a verified parent and ENOENT. test -e also fails on access denial."""
    check()
    root = root or folder.parent
    if session:
        with RemoteFiles(session, str(root), check=check) as files:
            files.directory(folder.parent)
            return not files.exists(folder)
    private_parents(root, folder.parent, False)
    require(
        folder.parent.resolve(strict=True) == folder.parent,
        "作業場所が変更されています。",
    )
    try:
        folder.lstat()
    except FileNotFoundError:
        return True
    return False


def observe(run, session, top, folder, state):
    opts = dict(runtime_name=top["name"], check=run.check)
    runner = (
        runtime.SSHRuntimeRunner(session, **opts)
        if session
        else runtime.LocalRuntimeRunner(**opts)
    )
    obs = runtime.inspect(
        runner,
        top,
        context=dict(execution_directory=str(folder)),
        managed=state["fixed"],
        check=run.check,
    )
    require(
        obs["daemon_id"] == state["fixed"]["images"]["daemon_id"],
        "Docker daemon が変更されています。",
    )
    rows = obs["nodes"]
    found = {row["hostname"]: row["container_id"] for row in rows}
    ids = state.get("ids", {})
    require(
        not ids or all(ids.get(k) == v for k, v in found.items()),
        "対象の完全な ID が変わりました。操作を保留します。",
    )
    if found and not ids:
        state["ids"] = found
    network = command(
        run,
        "docker",
        "--host",
        SOCKET,
        "network",
        "ls",
        "--no-trunc",
        "--filter",
        "name=^" + top["name"] + "$",
        "--format",
        "{{.ID}}",
    )
    if "network" not in state and state["phase"] == "starting":
        state["network"] = network
    require(
        not network
        or runtime.ID.fullmatch(network)
        and network == state.get("network"),
        "管理ネットワークの ID が変わりました。",
    )
    return rows, network


def isolate(run, rows, configure, bridge=None, *, external=None):
    require(
        len(rows) == 2 and all(row["state"] == "running" for row in rows),
        "両台の起動が未確認です。",
    )
    links = []
    for i, row in enumerate(rows, 1):
        cid = row["container_id"]
        prefix = ("docker", "--host", SOCKET)
        require(
            command(
                run,
                *prefix,
                "inspect",
                "--format",
                "{{.HostConfig.NetworkMode}} {{len .HostConfig.PortBindings}}",
                cid,
            )
            == ((external["profile"]["network"] if external else "none") + " 0"),
            "管理接続または公開ポートがあります。送信しません。",
        )

        def ip(*args):
            return command(run, *prefix, "exec", cid, "ip", *args)

        require(
            external or (not ip("route", "show", "default")
            and not ip("-6", "route", "show", "default")),
            "外部経路があります。送信しません。",
        )
        lines = ip("-o", "link", "show").splitlines()
        match = re.search(r"^(\d+): eth1@if(\d+):", "\n".join(lines), re.M)
        require(
            len(lines) == (3 if external else 2) and match and any(": lo:" in v for v in lines),
            "eth1 の直結を確認できません。送信しません。",
        )
        links.append(match.groups())
        if configure:
            ip("addr", "add", f"192.0.2.{i}/30", "dev", "eth1")
            ip("link", "set", "eth1", "up")
        routes = ip("-4", "route", "show").splitlines()
        if external:
            from .clab_trial_management import data_routes

            routes = data_routes(routes, row["hostname"], external)
        require(
            len(routes) == 1
            and routes[0].startswith("192.0.2.0/30 dev eth1 ")
            and f"src 192.0.2.{i}" in routes[0],
            "試験用の直結経路を確認できません。",
        )
    if bridge:
        for i, link in enumerate(links, 1):
            text = command(
                run,
                "docker",
                "--host",
                SOCKET,
                "exec",
                bridge,
                "ip",
                "-o",
                "link",
                "show",
                "eth" + str(i),
            )
            peer = re.search(r"^(\d+): eth" + str(i) + r"@if(\d+):", text)
            require(
                peer and peer.groups() == link[::-1], "N9Kv との結線を確認できません。"
            )
        return
    require(
        links[0] == links[1][::-1], "両端の interface が一致しません。送信しません。"
    )


def ping(run, left):
    code, text = setup.read(
        run,
        "docker",
        "--host",
        SOCKET,
        "exec",
        left,
        "ping",
        "-I",
        "eth1",
        "-c",
        "3",
        "-W",
        "2",
        "192.0.2.2",
    )
    counts = re.findall(
        r"^(\d+) packets transmitted, (\d+) (?:packets )?received,", text, re.M
    )
    if code is None:
        return dict(status="送信不明")
    if len(counts) != 1:
        return dict(status="欠測")
    sent, received = map(int, counts[0])
    if not 0 <= received <= sent <= 3:
        return dict(status="欠測")
    return dict(
        status="合格"
        if sent == received == 3 and code == 0
        else "損失"
        if received < sent
        else "欠測",
        sent=sent,
        received=received,
        lost=sent - received,
    )


def choices(state):
    return {
        "prepared": ["start"],
        "running": ["ping", "stop"],
        "tested": ["stop"],
        "partial": ["stop"],
        "stopped": ["destroy"],
    }.get(state["phase"], [])


def execute(
    run,
    server,
    plan,
    confirmation,
    context,
    store,
    resources,
    project,
    *,
    session,
    reason,
    identity=None,
    assigned_id=None,
    progress=None,
    directory=None,
    lock_root=None,
    connection=None,
):
    from .runtime_locks import LockError

    from . import clab_trials as trials, clab_trial_guest as guest
    from .clab_registry_store import readonly

    action = validate(plan)["action"]
    setup.require(action != "preview")
    setup.require(
        bool(project)
        and server["enabled"]
        and ("*" in server["allowed_projects"] or project in server["allowed_projects"])
        and server["docker_endpoint"] == SOCKET
        and bool(session) == (server["transport"] == "ssh"),
        "許可された lab Project と標準 Docker socket が必要です。",
    )
    setup.require(
        isinstance(reason, str)
        and 0 < len(reason.strip()) <= 512
        and not any(ord(c) < 32 for c in reason)
        and (action in MUTATIONS) == (confirmation is not None),
        "操作理由と今回の確認値を指定してください。",
    )
    identity = project if identity is None else identity
    setup.require(_id(identity), "Project ID を確認してください。")
    tid = (
        plan.get("test_id") or plan.get("nonce") or assigned_id or secrets.token_hex(16)
    )
    setup.require(isinstance(tid, str) and re.fullmatch("[0-9a-f]{32}", tid))
    root = Path(server["runtime_root"])
    name = runtime_name(project, "smoke", "linux", tid)
    lock = life.Lifecycle(SimpleNamespace(store=store), None, server, name)

    selection = None
    if "pattern" in plan:
        with readonly(store) as db:
            selection = trials.preview(db, server, project, identity, plan)["selected"]
    scope = life.digest(
        [server, project, context, session.username if session else os.getuid()]
    )
    workspace = lock.root / "smoke" / tid
    record = workspace / "state.json"

    def step(action, confirmation=None):
        if progress:
            progress(tid, action)

        def structure(pattern, selected):
            if not selected:
                return recipe(name), {}
            return trials.structure(name, pattern, selected)

        def save():
            run.check()
            state["updated"] = datetime.now(timezone.utc).isoformat()
            state["sequence"] += 1
            data = runtime.encoded(state)
            atomic_private(
                workspace
                / (f"{state['sequence']:06d}-" + secrets.token_hex(8) + ".json"),
                data,
            )
            atomic_private(record, data)

        def pending(value):
            state["phase"] = value
            state["operation"] = action
            state["reason"] = reason.strip()
            save()

        def snapshot():
            return observe(run, session, top, folder, state)

        def copy(mode):
            transfer(session, folder, data, run.check, mode, root=root, configs=configs)

        run.check()
        private_directory(workspace.parent)
        if action == "prepare":
            require(
                not workspace.exists(),
                "試験 ID は使用済みです。新しい計画で確認してください。",
            )
            workspace.mkdir(mode=0o700)
            selected = selection
            pattern = plan.get("pattern", "linux")
            top, configs = structure(pattern, selected)
            source = yaml.safe_dump(top).encode()
            receipt = "導入済み Image のみ使用"
            transfers = (
                [item for item in trials.members(selected) if "archive" in item]
                if selected
                else []
            )
            if transfers:
                attempts = [tid] + [secrets.token_hex(16) for _ in transfers[1:]]
                atomic_private(
                    workspace / "transfer.json",
                    runtime.encoded(
                        dict(
                            server_id=server["id"],
                            revision=server["revision"],
                            test_id=tid,
                            project=project,
                            phase="transferring",
                            image=selected,
                            attempts=dict(
                                zip(attempts, [item["archive"] for item in transfers])
                            ),
                            reason=reason,
                        )
                    ),
                )
                try:
                    receipts = []
                    for item, attempt in zip(transfers, attempts):
                        result = trials.stage_image(
                            server,
                            item,
                            attempt,
                            store,
                            session,
                            run.check,
                            directory,
                            str(context[1]),
                            reason,
                            lock_root,
                            connection,
                        )
                        receipts.append(item["reference"] + "　" + result)
                        atomic_private(
                            workspace / ("image-" + attempt + ".json"),
                            runtime.encoded(
                                dict(status=result, archive=item["archive"])
                            ),
                        )
                    receipt = " ／ ".join(receipts)
                except (ProbeError, ServerError, OSError, EOFError) as exc:
                    raise SmokeError(
                        f"試験 ID {tid} の Image 転送・導入記録を確認してください。自動再送しません。",
                        "CLAB_SMOKE_UNKNOWN",
                    ) from exc
                atomic_private(
                    workspace / "image-result.json",
                    runtime.encoded(dict(status=receipt)),
                )
            atomic_private(workspace / "topology.clab.yaml", source)
            if selected and selected.get("external"):
                atomic_private(workspace / "lab-transform-parameters.yaml", yaml.safe_dump(
                    {"spec":{"management":{"external":selected["external"]}}}).encode())
            fixed = preflight(
                run, session, server, project, resources, workspace, top, tid
            )
            state = dict(
                schema_version=2,
                pattern=pattern,
                selection=selected,
                image_status=receipt,
                started=datetime.now(timezone.utc).isoformat(),
                layout="project",
                project_identity=identity,
                scope=scope,
                test_id=tid,
                runtime_name=name,
                project=project,
                server_id=server["id"],
                revision=server["revision"],
                fixed=fixed,
                phase="prepared",
                sequence=0,
                operation=action,
                reason=reason.strip(),
                startup="未実行",
                ping=dict(status="未送信"),
                stop="未実行",
                cleanup="未実行",
            )
            save()
        else:
            require(
                workspace.is_dir() and not workspace.is_symlink(),
                "試験 ID と管理データを確認してください。",
            )
            private_directory(workspace)
            state = json.loads(read_private(record, 131072, single_link=True))
            require(
                isinstance(state, dict)
                and state.get("scope") == scope
                and state.get("test_id") == tid
                and state.get("runtime_name") == name
                and state.get("project") == project
                and state.get("server_id") == server["id"]
                and state.get("revision") == server["revision"]
                and state.get("schema_version") in (1, 2),
                "試験の所有者・経路・Project・登録 revision を確認してください。",
            )
            pattern = state.get("pattern", "linux")
            selected = state.get("selection")
            require(
                pattern in trials.PATTERNS and (pattern == "linux" or selected),
                "試験パターンの記録を確認してください。",
            )
            if (
                selected
                and not selected.get("tag_comments")
                and pattern not in ("linux", "image")
            ):
                # Recover the exact pre-VL-SRV-11 allocation without guessing it from the tag.
                raw = read_private(
                    workspace / "topology.clab.yaml", 65536, single_link=True
                )
                require(
                    hashlib.sha256(raw).hexdigest()
                    == state["fixed"]["images"]["source_topology_sha256"],
                    "旧試験の固定構成を確認してください。",
                )
                env = yaml.safe_load(raw)["topology"]["nodes"]["nx1"]["env"]
                selected = dict(
                    selected,
                    allocation={k: env[v] for k, v in trials.lab_sizing.KEYS.items()},
                )
            top, configs = structure(pattern, selected)
            source = yaml.safe_dump(top).encode()
            require(
                read_private(workspace / "topology.clab.yaml", 65536, single_link=True)
                == source,
                "固定構成が変更されています。",
            )
        if state["schema_version"] == 1:
            require(
                "layout" not in state and "project_identity" not in state,
                "旧試験の配置記録を確認してください。",
            )
            folder = root / ("smoke-" + tid)
        else:
            require(
                state.get("layout") == "project"
                and state.get("project_identity") == identity,
                "試験先の Project が変更されています。",
            )
            folder = root / identity / "smoke" / tid
        from . import clab_trial_management as network
        from .lab_management import check_deploy, resolved
        external = (selected or {}).get("external")
        data = life.derived(top, state["fixed"]["images"])
        view = None
        if selected:
            if selected.get("tag_comments"):
                data = trials.annotated(data, top)
            view = trials.drawing(name, pattern, selected)
            actual = state["fixed"]["images"]
            require(
                view["yaml"].encode() == data
                and all(
                    (
                        not item["image_id"]
                        or actual["images"][item["reference"]]["id"] == item["image_id"]
                    )
                    and (not item["daemon"] or actual["daemon_id"] == item["daemon"])
                    for item in trials.members(selected)
                ),
                "承認した試験の YAML・Image ID・daemon と一致しません。",
            )
        if action in MUTATIONS:
            require(
                action in choices(state)
                and confirmation == life.digest([state, action]),
                "確認値が失効しました。同じ試験 ID で照会してください。",
            )
        if action == "start":
            require(
                preflight(run, session, server, project, resources, workspace, top, tid)
                == state["fixed"],
                "実行対象・版・権限・Image が変更されました。再確認してください。",
            )
            if external:
                require(check_deploy(store, run, external),
                        "外部管理網の設定・ID・固定 IP が変わりました。試験を中止します。")
                network.reserve(store,state,external)
            pending("starting")
            copy("create")
            copy("verify")
            life.run_action("start", folder, [], session, run.check)
            rows, _ = snapshot()
            if external:
                require(check_deploy(store, run, external, nodes=rows),
                        "試験の管理 IP と共有 Network の実体を確認できません。")
            require(
                len(rows) == len(top["topology"]["nodes"])
                and all(r["state"] == "running" for r in rows),
                "一部の起動が未確認です。状態を照会してください。",
            )
            if configs:
                pending("booting")

                def report(nodes):
                    if state.get("guests") != nodes:
                        state.update(guests=nodes)
                        save()

                if not external:
                    guest.isolated_management(run, rows, pattern)
                guest.wait(run, session, snapshot, pattern, report)
            state.update(phase="running", startup="起動確認済み")
            save()
        elif action == "ping":
            rows, _ = snapshot()
            pending("checking")
            if external:
                state["external_ping"] = network.reachable(run,rows,resolved(store,external))
                save()

            def check_links(rows, configure):
                if pattern == "l2":
                    by_name = {r["hostname"]: r for r in rows}
                    require(
                        set(by_name) == {"nx1", "left", "right"},
                        "L2 試験の構成が変化しました。",
                    )
                    isolate(
                        run,
                        [by_name["left"], by_name["right"]],
                        configure,
                        by_name["nx1"]["container_id"],
                        **({"external": external} if external else {}),
                    )
                elif pattern == "link":
                    require(
                        len(rows) == 2 and all(r["state"] == "running" for r in rows),
                        "N9Kv の稼働を再確認してください。",
                    )
                    peers = []
                    for row in rows:
                        text = command(
                            run,
                            "docker",
                            "--host",
                            SOCKET,
                            "exec",
                            row["container_id"],
                            "ip",
                            "-o",
                            "link",
                            "show",
                            "eth1",
                        )
                        match = re.match(r"(\d+): eth1@if(\d+):", text)
                        require(match, "N9Kv の直結を確認できません。")
                        peers.append(match.groups())
                    require(peers[0] == peers[1][::-1], "N9Kv の両端が一致しません。")
                else:
                    isolate(run, rows, configure, **({"external": external} if external else {}))

            if pattern == "boot":
                state["ping"] = dict(status="対象外")
            else:
                check_links(rows, True)
                rows, _ = snapshot()
                check_links(rows, False)
                state["ping"] = dict(status="送信不明")
                pending("sending")
                run.check()
                if pattern == "link":
                    state["ping"] = guest.guest_ping(
                        guest.guest(
                            run,
                            next(r for r in rows if r["hostname"] == "nx1"),
                            "ping 192.0.2.2 count 3",
                        )
                    )
                else:
                    state["ping"] = ping(
                        run,
                        next(r for r in rows if r["hostname"] == "left")[
                            "container_id"
                        ],
                    )
            state["phase"] = "tested"
            save()
        elif action in ("stop", "destroy"):
            copy("verify")
            rows, net = snapshot()
            require(
                rows
                and len(rows) == len(state["ids"])
                and net == state.get("network", ""),
                "試験資源の集合が変わりました。再照会してください。",
            )
            ids = [r["container_id"] for r in rows]
            if action == "destroy":
                require(
                    all(r["state"] == "exited" for r in rows),
                    "停止確認前の撤去はできません。",
                )
                pending("removing")
                life.run_action(
                    "destroy", folder, ids, session, run.check, cleanup=True, **({"shared": True} if external else {})
                )
                rows, net = snapshot()
                require(
                    not rows and not net,
                    "コンテナまたはネットワークが残っています。",
                )
                copy("remove")
                require(
                    absent(session, folder, run.check, root=root),
                    "試験用フォルダーが残っています。",
                )
                if external:
                    network.release(store,run,state,external)
                state.update(phase="removed", cleanup="撤去確認済み")
            else:
                pending("stopping")
                life.run_action("stop", folder, ids, session, run.check)
                rows, _ = snapshot()
                require(
                    len(rows) == len(ids) and all(r["state"] == "exited" for r in rows),
                    "停止を確認できません。",
                )
                state.update(phase="stopped", stop="停止確認済み")
            save()
        elif action == "inspect" and state["phase"] != "prepared":
            rows, net = snapshot()
            before = state["phase"]
            if not rows:
                if (
                    before in ("removing", "removed")
                    and not net
                    and absent(session, folder, run.check, root=root)
                ):
                    if external:
                        network.release(store,run,state,external)
                    state.update(phase="removed", cleanup="撤去確認済み")
                else:
                    state.update(phase="unresolved", cleanup="撤去未確認")
            elif before == "removed":
                state.update(phase="unresolved", cleanup="撤去後に残存を検出")
            elif (
                all(r["state"] == "exited" for r in rows)
                and len(rows) == len(state["ids"])
                and before != "removing"
            ):
                state.update(phase="stopped", stop="停止確認済み")
            elif before in (
                "starting",
                "booting",
                "checking",
                "sending",
                "running",
                "tested",
            ):
                if before == "checking":
                    state.update(
                        phase="partial", ping=dict(status="隔離未確認・未送信")
                    )
                if before == "sending":
                    state["phase"] = "tested"
                if (
                    before in ("starting", "booting")
                    or len(rows) != len(top["topology"]["nodes"])
                    or any(r["state"] != "running" for r in rows)
                ):
                    state.update(phase="partial", startup="起動未確認")
            if state["phase"] != before:
                save()
        return dict(
            stage="smoke",
            created=False,
            runtime_ready=False,
            directory=str(folder),
            preview=view,
            passed=passed(state),
            **{k: v for k, v in state.items() if k not in ("scope", "reason")},
            confirmations={a: life.digest([state, a]) for a in choices(state)},
        )

    try:
        with lock.exclusive():
            if action != "run":
                return step(action, confirmation)
            try:
                return batch(step, tid)
            except SmokeError:
                raise
            except (OSError, EOFError, json.JSONDecodeError) as exc:
                raise SmokeError(
                    f"試験 ID {tid} の記録と稼働状況を照会してください。",
                    "CLAB_SMOKE_UNKNOWN",
                ) from exc
    except (ProbeError, LockError) as e:
        raise SmokeError(str(e), "CLAB_SMOKE_CHECK") from e
    except (OSError, EOFError, json.JSONDecodeError) as e:
        raise SmokeError(
            "接続・試験記録・配置先を確認してください。変更結果は再照会してください。",
            "CLAB_SMOKE_UNKNOWN",
        ) from e


def passed(state):
    ping_result = state["ping"]
    return (
        state["phase"] == "removed"
        and (not (state.get("selection") or {}).get("external") or
             (set(state.get("external_ping",{})) == set(state["selection"]["external"]["assignments"])
              and all(state["external_ping"].values())))
        and state["startup"] == "起動確認済み"
        and (
            state.get("pattern") == "boot"
            and ping_result["status"] == "対象外"
            or state.get("pattern") != "boot"
            and ping_result["status"] == "合格"
            and ping_result.get("sent") == ping_result.get("received") == 3
            and ping_result.get("lost") == 0
        )
        and state["stop"] == "停止確認済み"
        and state["cleanup"] == "撤去確認済み"
    )


def batch(step, tid):
    """One lock and one approval. Never repeat a command with an uncertain outcome."""
    try:
        result = step("prepare")
    except SmokeError:
        raise
    except (ProbeError, ServerError) as exc:
        raise SmokeError(
            "起動前に中止しました。" + str(exc), "CLAB_SMOKE_NOT_STARTED"
        ) from exc
    interrupted = None
    for action in MUTATIONS:
        if action == "ping" and interrupted:
            continue
        if action not in result["confirmations"]:
            break
        try:
            result = step(action, result["confirmations"][action])
        except (ProbeError, ServerError, OSError, EOFError) as exc:
            # Only a fresh, authorized observation may allow further cleanup.
            try:
                observed = step("inspect")
            except (ProbeError, ServerError, OSError, EOFError) as error:
                raise SmokeError(
                    f"試験 ID {tid} の状態を再照会してください。自動再送は行いません。",
                    "CLAB_SMOKE_UNKNOWN",
                ) from error
            result = observed
            interrupted = action
            if action == "start" and "stop" not in result["confirmations"]:
                if result["phase"] == "prepared":
                    raise SmokeError(
                        f"試験 ID {tid} の起動前照合に失敗しました。再診断してください。",
                        "CLAB_SMOKE_NOT_STARTED",
                    ) from exc
                break
            if action == "stop" and "destroy" not in result["confirmations"]:
                break
            if action == "destroy":
                break
    return dict(result, batch=True, interrupted=interrupted)
