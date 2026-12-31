"""Fixed direct mutation requests; no shell, automatic retry or implicit save."""

import json
from pathlib import Path
import secrets
import shlex
import yaml

from .config import WebUIError, private_directory, read_private, atomic_private
from .change_reservations import ChangeReservations
from .device_access import reference
from .device_collection import verify_inputs
from .audit_usage import require_capacity
from .offline_analysis import checked_bytes
from ..collection_catalog import encoded, sha
from ..direct_config_plan import prepare as prepare_plan, DirectConfigPlanError
from ..runtime_config import load_runtime_config, address
from ..runtime_locks import LockRoot, fingerprint
from ..runtime_reservations import Reservations
from ..inventory import apply_device_inventory_defaults, load_inventory_data


def inventory_document(rows):
    return apply_device_inventory_defaults(
        {"all": {"hosts": {r["hostname"]: dict(r, ansible_host=r["ip"]) for r in rows}}}
    )


def fail(message, status=409):
    raise WebUIError("WEBUI_DIRECT_CHANGE", message, status)


def reservation(db, key, *, active=True):
    from .role_policy import reference_only
    if reference_only(db, key.rsplit(":", 1)[-1]):
        fail("参照専用 Project では変更予約を利用できません。", 403)
    stored = db.execute(
        "SELECT value FROM metadata WHERE key=?", ("change-reservation:" + key,)
    ).fetchone()
    if not stored:
        fail("変更予約を取得してください。", 403)
    saved = json.loads(stored[0])
    value = next(
        (
            v
            for v in Reservations(LockRoot(saved["root"])).listing()
            if v["id"] == saved["id"]
        ),
        None,
    )
    if value is None or (active and not value["active"]):
        fail("変更予約の期限が切れています。再取得してください。", 403)
    return saved


class DirectChanges:
    kind = "direct-change"
    audit_prefix = "direct"

    def __init__(self, inventory, jobs):
        self.inventory, self.jobs, self.store = inventory, jobs, jobs.store
        self.root = self.store.state / (self.audit_prefix + "-previews")

    def decorate_payload(self, db, actor, body, payload):
        """Business-specific fixed inputs, checked before writing a preview."""

    def cli(self, folder, payload, body):
        return cli_command(folder, payload, body)

    def audit_action(self, phase, payload):
        return self.audit_prefix + "." + phase

    def validate_submission(self, body, payload):
        """Optional exact confirmation for managed phases."""

    def connection_hosts(self, db, actor, project, body):
        """Fixed connection scope; subclasses may add pinned read dependencies."""
        return set(body.targets)

    def prepare(self, token, project, body):
        location_source = None
        if getattr(body, "location_plan_job", None):
            if self.kind != "direct-change" or body.action != "push" or body.ignore_all_cli_errors:
                fail("location 計画は通常の直接投入で使用してください。", 422)
            from .location_plans import input_source
            location_source = input_source(self.jobs, token, project, body.location_plan_job)
        if not body.username.strip():
            fail("機器ユーザー名を入力してください。", 422)
        visible = self.inventory.read(token, project, body.scope_id)
        with self.store.transaction() as db:
            actor = self.jobs.access(db, token)
            fixed = ChangeReservations(self.inventory, self.jobs).snapshot(
                db, actor, project, body.scope_id
            )
            _, service = self.inventory.registered(db, project)
            from ..lab_access import require_project_device_access
            # Qualify after selecting exact endpoints; the fresh probe is done
            # outside the Web DB writer transaction below and before execution.
            if visible["current"] != fixed["inventory_revision"]:
                fail("公開台帳が変わりました。再取得してください。")
            chosen = set(body.targets)
            if (
                not chosen
                or len(chosen) != len(body.targets)
                or not chosen <= set(fixed["hostnames"])
            ):
                fail("選択した Fabric 内の対象機器を指定してください。", 403)
            chosen = self.connection_hosts(db, actor, project, body)
            if not set(body.targets) <= chosen or not chosen <= set(fixed["hostnames"]):
                fail("依存確認を含む全機器が、選択した Fabric の公開範囲に必要です。", 403)
            rows = [r for r in visible["rows"] if r["hostname"] in chosen]
            if len(rows) != len(chosen) or any(
                r["device_type"] != "nxos" for r in rows
            ):
                fail("公開台帳内の NX-OS 機器を選択してください。")
            lab=require_project_device_access(service,hosts=rows,ssh_port=body.ssh_port,route=body.bastion,probe=False)
            fabric_id = next(
                key
                for (kind, key), val in self.inventory.bindings(db, project).items()
                if kind == "fabric" and val == body.scope_id
            )
            fabric = service.path("fabrics/" + fabric_id)
            from .bastion_execution import known_hosts_path, prepare as prepare_bastion
            known_path = known_hosts_path(self.store, body.bastion)
            from .ssh_keys import selected_known

            known = selected_known(
                read_private(known_path, maximum=1024**2), rows, body.ssh_port
            )
            runtime = getattr(self.jobs, "runtime", None)
            if runtime:
                runtime = load_runtime_config(str(runtime.source))
                resources = runtime.resources(rows)
                runtime_source = dict(path=str(runtime.source), sha256=runtime.sha256)
            else:
                prefix = service.inspect()["project"]["id"] + "-"
                resources = sorted(
                    "device:"
                    + prefix
                    + (
                        r["hostname"]
                        if len(r["hostname"]) <= 160
                        else sha(r["hostname"].encode())
                    )
                    for r in rows
                )
                runtime_source = None
            for row in rows:
                address(row["ip"])
            try:
                plan = (
                    prepare_plan(
                        rows,
                        body.configs,
                        username=body.username,
                        force=body.force,
                        include_line_vty_config=body.include_line_vty_config,
                        ignore_all_cli_errors=body.ignore_all_cli_errors,
                        allow_cli_error_patterns=body.allow_cli_error_patterns,
                    )
                    if body.action == "push"
                    else None
                )
            except ValueError as exc:
                raise WebUIError("WEBUI_DIRECT_INPUT", str(exc), 422) from exc
            if body.write_memory and (body.action != "push" or body.ignore_all_cli_errors):
                fail("投入後保存は通常の直接投入だけで指定できます。全 CLI エラー無視とは併用できません。", 422)
            if body.action == "save" and (
                body.configs
                or body.force
                or body.include_line_vty_config
                or body.ignore_all_cli_errors
                or body.allow_cli_error_patterns
            ):
                fail("設定保存には投入 Config・保護解除 option を指定できません。", 422)
            key = reference(db, actor, project)
            payload = dict(
                kind=self.kind,
                input_source="device",
                project=project,
                owner=actor["user_id"],
                scope_id=body.scope_id,
                required_scopes=[[body.scope_id]],
                rows=rows,
                state=dict(current=visible["current"]),
                project_root=str(service.root),
                storage_root=str(fabric / "operations/webui"),
                cli_cwd=str(fabric),
                control_root=str(self.store.state),
                known_hosts_path=str(known_path),
                known_hosts_selection=True,
                known_hosts_sha256=sha(known),
                ssh_port=body.ssh_port,
                runtime_source=runtime_source,
                mutation=True,
                access_key=key,
                lock_root=fixed["root"],
                resources=resources,
                reservation_confirmation=fixed["confirmation"],
                username=body.username,
                action=body.action,
                use_enable=body.use_enable,
                plan_id=plan["id"] if plan else None,
            )
            if lab: payload['lab_runtime']=lab
            if body.bastion is not None:
                payload["bastion"] = prepare_bastion(self.store, service.inspect()["project"]["id"], body.bastion, rows, body.ssh_port)
            if location_source is not None:
                from ..location_guard import bind
                from ..project_collections import ProjectCollections
                if location_source["state"]["current"] != visible["current"]:
                    fail("location 計画の公開台帳版が変更されています。再生成してください。")
                collection = ProjectCollections(service.root)
                selected_changes = {}
                for row in rows:
                    try:
                        selected_changes[row["hostname"]] = bind(location_source["document"], row["hostname"], plan["hosts"][row["hostname"]]["commands"], device_id=collection.device(row["hostname"]))
                    except ValueError as exc:
                        raise WebUIError("LOCATION_CONFIG_DRIFT", str(exc), 409) from exc
                payload["location_source"] = location_source
                payload["location_changes"] = selected_changes
                if not self.jobs.permitted(db, actor["user_id"], payload):
                    fail("生成元の参照と変更の権限を確認してください。", 403)
            self.decorate_payload(db, actor, body, payload)
            request = body.model_dump(
                exclude={"confirmation": True, "request_key": True, "password": True, "enable_secret": True, "confirm_change_id": True, "bastion": {"password", "key_passphrase"}}
            )
            epoch = int(self.store.clock() // 1200)
            confirmation = fingerprint(
                dict(
                    payload=payload,
                    request=request,
                    epoch=epoch,
                )
            )
            value = dict(
                payload=payload,
                body=request,
                plan=plan,
                actor=actor["user_id"],
                expires=(epoch + 1) * 1200,
            )
            encoded_value = encoded(value)
            if len(encoded_value) > 70 * 1024**2:
                fail(
                    "固定入力と plan の合計が 70 MiB を超えています。対象を分割してください。",
                    413,
                )
            # Preview inputs live on the Web state filesystem, which may differ
            # from the Fabric's execution filesystem.
            require_capacity(
                self.store,
                additional_bytes=len(encoded_value)
                + sum(len(v.encode()) for v in body.configs.values())
                + 2 * 1024**2,
            )
            require_capacity(self.store, path=fabric, additional_bytes=128 * 1024**2)
            private_directory(self.root)
            folder = self.root / confirmation
            if (
                not folder.exists()
                and sum(1 for p in self.root.iterdir() if p.is_dir()) >= 1000
            ):
                fail(
                    "直接投入の確認保存領域が上限に達しました。管理者が保持状況を確認してください。",
                    429,
                )
            private_directory(folder)
            atomic_private(folder / "request.json", encoded_value)
            if location_source is not None:
                atomic_private(folder / "location-plan.json", encoded(location_source["document"]))
            atomic_private(folder / "ssh_known_hosts", known)
            private_directory(folder / "config")
            for name, content in body.configs.items():
                atomic_private(folder / "config" / (name + ".cfg"), content.encode())
            atomic_private(
                folder / "hosts.yaml",
                yaml.safe_dump(inventory_document(rows)).encode(),
            )
            if body.allow_cli_error_patterns:
                atomic_private(
                    folder / "allow-errors.yaml", body.allow_cli_error_patterns.encode()
                )
            self.store.audit(
                db,
                actor["user_id"],
                self.audit_action("preview", payload),
                "success",
                json.dumps(
                    dict(
                        project=project, scope=body.scope_id, confirmation=confirmation
                    )
                ),
            )
        if lab:
            from .bastion_execution import verify_lab_context
            verify_lab_context(self.store, service, rows, body.ssh_port, body.bastion, lab['id'])
        return dict(
            confirmation=confirmation,
            action=body.action,
            hosts=[
                dict(
                    hostname=r["hostname"],
                    **({"usage": "dependency-read" if r["hostname"] in payload.get("dependency_hosts", []) else "configuration"}
                       if payload.get("dependency_hosts") else {}),
                    **(
                        {
                            k: v
                            for k, v in plan["hosts"][r["hostname"]].items()
                            if k != "commands"
                        }
                        if plan
                        else {}
                    ),
                )
                for r in rows
            ],
            cli=self.cli(folder, payload, request),
            serial=1,
            automatic_save=body.write_memory,
            automatic_rollback=False,
        )

    def submit(self, token, project, body):
        if not body.use_enable and body.enable_secret.get_secret_value():
            fail(
                "enable の利用を選択するか、enable パスワードを空にしてください。", 422
            )
        request_hash = fingerprint(
            body.model_dump(exclude={"request_key": True, "password": True, "enable_secret": True, "bastion": {"password", "key_passphrase"}})
        )
        with self.store.transaction() as db:
            actor = self.jobs.access(db, token)
            old = db.execute(
                "SELECT * FROM jobs WHERE actor=? AND project=? AND request_key=?",
                (actor["user_id"], project, body.request_key),
            ).fetchone()
            if old:
                if old["request_hash"] != request_hash:
                    fail("同じ受付キーで入力が変わりました。")
                self.jobs.access(db, token, old["id"])
                return self.jobs.public(old)
        if not body.confirmation or not body.request_key:
            fail("入力・対象を確認してください。")
        # Read before prepare: revalidating cannot extend an expired confirmation.
        path = self.root / body.confirmation / "request.json"
        try:
            prior = json.loads(read_private(path, maximum=70 * 1024**2))
        except (OSError, ValueError):
            fail("実行確認を読み取れません。入力・対象を再確認してください。")
        if prior["actor"] != actor["user_id"] or prior["expires"] <= self.store.clock():
            fail("実行確認の期限が切れています。再確認してください。")
        current = self.prepare(token, project, body)
        if prior["expires"] <= self.store.clock():
            fail("実行確認の期限が切れています。再確認してください。")
        if current["confirmation"] != body.confirmation:
            fail("入力・接続設定・台帳が変わりました。再確認してください。")
        value = json.loads(read_private(path, maximum=70 * 1024**2))
        payload = value["payload"]
        from .auto_dispatch import bind
        bind(payload)
        self.validate_submission(body, payload)
        ident = secrets.token_hex(16)
        with self.jobs.credentials.mutex, self.store.transaction() as db:
            actor = self.jobs.access(db, token)
            # A concurrent request may have committed while preview was revalidated.
            old = db.execute(
                "SELECT * FROM jobs WHERE actor=? AND project=? AND request_key=?",
                (actor["user_id"], project, body.request_key),
            ).fetchone()
            if old:
                if old["request_hash"] != request_hash:
                    fail("同じ受付キーで入力が変わりました。")
                self.jobs.access(db, token, old["id"])
                return self.jobs.public(old)
            if prior["expires"] <= self.store.clock():
                fail("実行確認の期限が切れています。再確認してください。")
            self.require_write(db, payload)
            if payload.get("plan_job") and payload.get("kind") in {"managed-change", "managed-health"}:
                blocking = db.execute("SELECT id,state,error FROM jobs WHERE json_extract(payload,'$.plan_job')=? AND state IN ('queued','running','cancel_requested','unknown') ORDER BY created LIMIT 1", (payload["plan_job"],)).fetchone()
                if blocking:
                    fail("同じ計画の工程が実行中または結果不明です。実行履歴の Job " + blocking["id"] + "（" + blocking["state"] + "）を確認してください。" + (" 接続前の保存先検査で停止した可能性があります。Job の『接続前の失敗を確認』から検証してください。" if blocking["error"] == "WEBUI_PROJECT_PATH" else ""))
            if not self.jobs.permitted(db, actor["user_id"], payload):
                fail("変更権限が変わりました。", 403)
            reserved = reservation(db, payload["access_key"])
            if (
                reserved["scope"] != body.scope_id
                or reserved["confirmation"] != payload["reservation_confirmation"]
            ):
                fail("予約対象が変わりました。再取得してください。")
            payload["reservation_id"] = reserved["id"]
            payload["preview"] = str(path.parent)
            payload["preview_sha256"] = sha(read_private(path, maximum=70 * 1024**2))
            if (
                db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[
                    0
                ]
                >= 100
            ):
                fail("待機 job の上限です。", 429)
            # Reservation revision is never refreshed by polling. Submission is
            # explicit activity but does not extend the absolute deadline.
            root = Reservations(LockRoot(reserved["root"]))
            item = next(i for i in root.listing() if i["id"] == reserved["id"])
            root.update(
                item["id"], reserved["capability"], item["version"], action="activity"
            )
            now = self.store.clock()
            db.execute(
                "INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated) VALUES(?,?,?,?,?,?,'queued',?,?)",
                (
                    ident,
                    actor["user_id"],
                    project,
                    body.request_key,
                    request_hash,
                    json.dumps(payload),
                    now,
                    now,
                ),
            )
            self.store.audit(db, actor["user_id"], self.audit_action("accept", payload), "success", ident)
            from .bastion_execution import ephemeral
            self.jobs.credentials.put(
                ident,
                dict(
                    **ephemeral(body.bastion),
                    username=body.username,
                    password=body.password.get_secret_value(),
                    enable_secret=body.enable_secret.get_secret_value()
                    if body.use_enable
                    else "",
                ),
            )
            return self.jobs.public(
                db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
            )

    @staticmethod
    def require_write(db, payload):
        from .role_policy import reference_only
        if reference_only(db, payload["access_key"].rsplit(":", 1)[-1]):
            fail("参照専用 Project では変更できません。", 403)
        value = db.execute(
            "SELECT value FROM metadata WHERE key=?", (payload["access_key"],)
        ).fetchone()
        if not value or value[0] != "write":
            fail(
                "ヘッダーで「変更・保存を許可」を選び、変更予約を取得してください。",
                403,
            )


def cli_command(folder, payload, body):
    argv = [
        "alred",
        "push-config-dir" if body["action"] == "push" else "write-memory",
        "--hosts",
        str(folder / "hosts.yaml"),
        "--username",
        body["username"],
        "--ask-pass",
        "--workers",
        "1",
        "--target-hosts",
        ",".join(r["hostname"] for r in payload["rows"]),
        "--target-hosts-match",
        "exact",
    ]
    from .bastion_execution import cli_options
    argv += cli_options(payload.get("bastion"))
    if body["action"] == "push":
        if payload.get("location_source"):
            argv += ["--location-plan", str(folder / "location-plan.json")]
        argv += [
            "--input-dir",
            str(folder / "config"),
            "--file-suffix",
            ".cfg",
            "--fail-fast",
        ]
        if body.get("write_memory"):
            argv += ["--write-memory"]
        for key in ("force", "include_line_vty_config", "ignore_all_cli_errors"):
            if body[key]:
                argv += ["--" + key.replace("_", "-")]
        if body["allow_cli_error_patterns"]:
            argv += ["--allow-cli-error-pattern", str(folder / "allow-errors.yaml")]
    if body["use_enable"]:
        argv += ["--ask-become-pass"]
    return (
        "cd "
        + shlex.quote(payload["cli_cwd"])
        + " &&\n"
        + "ALRED_SSH_PORT="
        + str(payload["ssh_port"])
        + " "
        + shlex.join(argv)
    )


def connection_context(jobs, folder, payload, credentials, *, check=lambda: None):
    if (
        not credentials
        or credentials.get("username") != payload["username"]
        or not credentials.get("password")
    ):
        raise WebUIError(
            "WEBUI_CREDENTIAL_EXPIRED",
            "機器認証情報の有効期限切れです。新しい実行として再確認してください。",
            409,
        )
    verify_inputs(payload, credentials=credentials, check=check)
    value = json.loads(
        checked_bytes(
            Path(payload["preview"]) / "request.json",
            payload["preview_sha256"],
            70 * 1024**2,
        )
    )
    known = checked_bytes(
        Path(payload["preview"]) / "ssh_known_hosts",
        payload["known_hosts_sha256"],
        1024**2,
    )
    atomic_private(folder / "ssh_known_hosts", known)
    from ..utils import get_ssh_options

    hosts = [
        dict(
            r,
            _ssh_options=dict(
                get_ssh_options(),
                ssh_strict=True,
                system_host_keys=False,
                alt_host_keys=True,
                alt_key_file=str(folder / "ssh_known_hosts"),
                port=payload["ssh_port"],
            ),
        )
        for r in load_inventory_data(inventory_document(payload["rows"]))
    ]
    with jobs.store.transaction() as db:
        reserved = reservation(db, payload["access_key"])
        if reserved["id"] != payload["reservation_id"]:
            fail("変更予約が差し替わりました。再確認してください。")
    work = Reservations(LockRoot(reserved["root"])).work_reference(reserved["id"], reserved["capability"])
    if work:
        from ..operation import open_operation_workspace
        if payload.get("kind") not in {"managed-change", "managed-health"} or not payload.get("operation_root"):
            fail("Overlay 作業の排他を保持中です。この作業以外の変更は開始できません。")
        expected = open_operation_workspace(payload["operation_root"], payload["change_id"])
        if str(expected.operation_root) != work:
            fail("別の Overlay 作業が同じ変更予約を使用しています。")
    return hosts, value, reserved


def execute(jobs, folder, payload, check, journal, credentials):
    from ..direct_execution import execute as run

    hosts, value, reserved = connection_context(jobs, folder, payload, credentials, check=check)

    def event(host, kind, record):
        journal.append(
            host,
            kind,
            command=record.get("command"),
            response=record.get("response"),
            status=record.get("status"),
            index=record.get("index"),
            total=record.get("total"),
        )

    from types import SimpleNamespace
    from .bastion_execution import execution
    args = SimpleNamespace()
    with execution(args, payload, credentials, check):
        route = getattr(args, "_trusted_bastion", (None, None))[0]
        result = run(
            folder / "attempt",
            hosts,
            action=payload["action"],
            username=payload["username"],
            password=credentials["password"],
            enable_secret=credentials.get("enable_secret", ""),
            lock_root=payload["lock_root"],
            resources=payload["resources"],
            reservation_capability=reserved["capability"],
            plan=value["plan"],
            configs=value["body"]["configs"] if payload["action"] == "push" else None,
            allow_cli_error_patterns=value["body"]["allow_cli_error_patterns"],
            write_memory=value["body"].get("write_memory", False),
            location_changes=payload.get("location_changes"),
            **({"ssh_route": route} if route is not None else {}),
            checkpoint=check,
            on_event=event,
        )
    return dict(result, cli=cli_command(Path(payload["preview"]), payload, value["body"]))
