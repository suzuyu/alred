"""Bounded upload intake and shared CLI execution for offline Health/Route jobs."""

from __future__ import annotations

import base64
import binascii
import csv
from contextlib import contextmanager
import hashlib
import io
import json
import os
import unicodedata
from pathlib import Path
import re
import secrets
import shlex
import shutil

import yaml

from .config import WebUIError, private_directory, read_private
from .iam import ancestors, roles_for
from .role_policy import permits, read as role_policy
from .audit_usage import require_capacity
from .store import iso
from ..runtime_locks import fingerprint, LockRoot
from ..transcript_prefix import transform, TranscriptPrefixError
from ..route_diff.sections import prepare_sections, discovered_hosts
from ..route_diff.domain import RouteInputError
from ..health.profile import BUILTIN_PROFILES, _load_profile

KINDS = {"backup-create", "lab-transfer", "clab-image-register", "clab-image-load-preview", "clab-image-load", "clab-image-load-observe", "lab-endpoint-generation", "clab-server-setup", "clab-server-probe", "lab-project-plan", "location-plan", "topology-generate", "route-diff", "health-snapshot", "saved-logging", "overlay-diagnostics", "evidence-create", "support-create", "direct-change", "evidence-import", "overlay-plan", "managed-change", "managed-health"}
MAX_INPUT = 4 * 1024**2
MAX_RESULT = 32 * 1024**2
from .large_files import FileSource, MAX_MANIFEST, write_input, opened, digest_file, bulk_file_checkpoint
from .download_policy import read as read_download_policy


def invalid(message, status=422):
    raise WebUIError("WEBUI_OFFLINE_INPUT", message, status)


def sha(raw):
    return raw.sha256 if isinstance(raw, FileSource) else hashlib.sha256(raw).hexdigest()


def checked_bytes(path, expected, maximum=MAX_RESULT):
    try:
        raw = read_private(path, maximum=maximum)
    except OSError as exc:
        raise WebUIError(
            "WEBUI_JOB_RESULT",
            "保存データを読み取れません。保存先を確認してください。",
            409,
        ) from exc
    if sha(raw) != expected:
        raise WebUIError("WEBUI_JOB_RESULT", "保存データの hash が一致しません。", 409)
    return raw


class OfflineAnalysis:
    def __init__(self, inventory, jobs):
        self.inventory, self.jobs, self.store = inventory, jobs, jobs.store

    def prepare(self, token, project, body):
        temporary = project is None
        if temporary:
            from .temporary_analysis import require
            with self.store.transaction() as db:
                actor = self.jobs.access(db, token)
                require(db, actor["user_id"])
            if body.scope_id is not None:
                invalid("一時解析では Project／機器範囲を指定できません。")
            visible, known = {"current": None}, {}
        else:
            visible = self.inventory.read(token, project, body.scope_id)
            if not visible.get("current") or visible.get("identity_link"):
                invalid("公開済みの機器台帳が必要です。", 409)
            known = {r["hostname"]: r for r in visible["rows"]}
        if body.kind != "health-snapshot" and (body.purpose != "inspection" or body.before_job):
            invalid("Route Diff には Health の目的・比較元を指定できません。")
        before_ref, before_fixed, seed = None, None, {}
        if body.purpose == "after":
            from .health_followup import load_before
            before_ref, before_fixed, seed = load_before(
                self, token, project, body.scope_id, body.before_job, visible["current"]
            )
            if (before_fixed.get("input_source") in {"device", "cli"}) != bool(getattr(body, "device_collection", False)):
                invalid("比較元 before は同じ入力方法の結果を選択してください。", 409)
            if body.profiles != before_fixed["profiles"] or body.before_prefix != before_fixed["before_prefix"]:
                invalid("after の profile・前処理は選択 before の固定条件を継承してください。")
        elif body.before_job:
            invalid("比較元 before は after の場合だけ指定できます。")
        saved_jobs = {side: getattr(body, side + "_saved_job", None) for side in ("before", "after")}
        if any(saved_jobs.values()) and (temporary or body.kind != "route-diff"):
            invalid("保存済み入力は Project の Route Diff で指定してください。")
        if body.kind == "health-snapshot" and not body.files and not getattr(body, "device_collection", False):
            invalid("外部取得ログを指定してください。")
        saved_refs = []
        files, contents, total, targets = [], {}, 0, set()
        if getattr(body, "device_collection", False):
            targets = set(body.targets)
            if not targets or not targets <= set(known):
                invalid("対象機器は選択した Fabric の公開台帳から指定してください。")
        for index, item in enumerate(body.files):
            if not re.fullmatch(
                r"[^/\\\x00-\x1f\x7f]{1,128}\.(?:log|txt)", item.name, re.IGNORECASE
            ):
                invalid("ファイル名は path を含まない .log / .txt にしてください。")
            if item.side not in (
                {"before", "after"} if body.kind == "route-diff" else {"input"}
            ):
                invalid("ログの比較側を確認してください。")
            try:
                raw = base64.b64decode(item.content_base64, validate=True)
            except (ValueError, binascii.Error):
                invalid("アップロード形式が不正です。")
            total += len(raw)
            if not raw or len(raw) > 1024**2 or total > MAX_INPUT:
                invalid(
                    "各 file 1 MiB、合計 4 MiB 以内の空でないログを指定してください。",
                    413,
                )
            if any(unicodedata.category(c).startswith("C") for c in item.name):
                invalid("ファイル名に制御文字は使用できません。")
            mode = body.after_prefix if item.side == "after" else body.before_prefix
            ident = f"input-{index + 1:04d}.log"
            try:
                processed = transform(raw, mode, input_id=ident)
                hosts = discovered_hosts(prepare_sections(processed.data))
            except (TranscriptPrefixError, RouteInputError) as exc:
                invalid(
                    f"{ident}: ログの形式を確認してください。{getattr(exc, 'reason', 'prompt または UTF-8 を確認してください。')}"
                )
            if (
                not hosts
                or (not temporary and not hosts <= set(known))
                or body.kind == "route-diff"
                and len(hosts) != 1
            ):
                invalid(
                    "prompt からホストを識別できません。Route は 1 file につき 1 ホストとなるようログを分割・確認してください。"
                    if temporary else "ログの全ホスト名を選択範囲の台帳と一致させてください。Route は 1 file につき 1 ホストです。"
                )
            if temporary and any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}", h) for h in hosts):
                invalid("ホスト名は英数字から始まる 253 文字以内の英数字・._- にしてください。ログの prompt を確認してください。")
            targets.update(hosts)
            files.append(
                dict(
                    id=ident,
                    name=item.name,
                    side=item.side,
                    sha256=sha(raw),
                    size=len(raw),
                    hosts=sorted(hosts),
                    mode=mode,
                    removed_lines=len(processed.manifest["removed"]),
                )
            )
            contents[ident] = raw
        for side, saved_id in saved_jobs.items():
            if saved_id:
                if any(f['side']==side for f in files):
                    invalid("同じ比較側には保存済み入力またはアップロードの一方を指定してください。")
                if getattr(body, side + "_prefix") != "none":
                    invalid("保存済み入力は前処理済みです。タイムスタンプ除去は「除去しない」を指定してください。")
                from .route_saved_inputs import load as load_saved_route
                saved_files, saved_contents, saved_hosts, reference = load_saved_route(self, token, project, body.scope_id, saved_id, side, known, visible['current'])
                files.extend(saved_files)
                contents.update(saved_contents)
                targets.update(saved_hosts)
                saved_refs.append(reference)
        if body.kind == "route-diff" and {r["side"] for r in files} != {
            "before",
            "after",
        }:
            invalid("before と after のログを指定してください。")
        profiles = list(dict.fromkeys(body.profiles)) if body.kind == "health-snapshot" else []
        if body.kind == "health-snapshot" and (
            not profiles or not set(profiles) <= (set(BUILTIN_PROFILES) if getattr(body, "device_collection", False) else set(BUILTIN_PROFILES) - {"network-baseline-eos"})
        ):
            invalid("組み込み profile を 1 件以上選択してください。")
        if any(
            not v
            or len(v) > 128
            or any(unicodedata.category(c).startswith("C") for c in v)
            for v in body.vrfs
        ):
            invalid("VRF は 1〜128 文字で指定してください。")
        profile_hashes = {name: _load_profile(name)[3] for name in profiles}
        rows = ([dict(hostname=h, ip=None, device_type="nxos", fabric_ids=[]) for h in sorted(targets)]
                if temporary else [known[h] for h in sorted(targets)])
        if before_fixed and (rows != before_fixed["rows"] or profile_hashes != before_fixed["profile_hashes"]):
            invalid("比較元 before の対象機器・定義と一致しません。対象を揃えてください。", 409)
        contents.update({"before-seed/" + name: raw for name, raw in seed.items()})
        with self.store.transaction() as db:
            actor = self.jobs.access(db, token)
            scopes, grants = self.jobs.iam._graph(db, actor["user_id"])
            bindings = self.inventory.bindings(db, project)
            from .project_dci import ownership_candidates, within_selection, selection_guard
            groups = []
            for row in ([] if temporary else rows):
                possible = ownership_candidates(row, project, bindings)
                group = [
                    s
                    for s in possible
                    if s
                    and s in scopes
                    and within_selection(body.scope_id, s, scopes, bindings)
                    and permits(
                        db, project, roles_for(scopes, grants, s), "secret_read"
                    )
                ]
                if not group:
                    raise WebUIError(
                        "WEBUI_IAM_FORBIDDEN",
                        "対象機器の機密情報閲覧権限が必要です。",
                        403,
                    )
                groups.append(sorted(set(group)))
            for reference in saved_refs:
                groups.extend(reference['required_scopes'])
            fixed = dict(
                control_root=str(self.store.state),
                kind=body.kind,
                purpose=body.purpose,
                before_ref=before_ref,
                seed_hashes={name: sha(raw) for name, raw in seed.items()},
                project=project,
                temporary=temporary,
                owner=actor["user_id"],
                scope_id=body.scope_id,
                state={"current": visible["current"]},
                rows=rows,
                files=files,
                required_scopes=groups,
                saved_refs=saved_refs,
                profiles=profiles,
                profile_hashes=profile_hashes,
                af=body.af,
                vrfs=sorted(set(body.vrfs)),
                before_prefix=body.before_prefix,
                after_prefix=body.after_prefix,
            )
            if not temporary:
                fixed.update(selection_guard(db, body.scope_id, project, bindings,
                                             {s["id"] for s in self.store.scopes(actor["user_id"], db=db)}))
            from .auto_dispatch import bind
            bind(fixed)
            confirmation = self.confirmation(db, actor, fixed)
            self.store.audit(
                db, actor["user_id"], "offline.preview", "success", project or "temporary"
            )
        return fixed, contents, confirmation

    def confirmation(self, db, actor, fixed):
        if fixed.get("temporary"):
            from .temporary_analysis import require
            require(db, actor["user_id"])
            revision = db.execute("SELECT revision FROM users WHERE id=?", (actor["user_id"],)).fetchone()[0]
            return fingerprint(dict(actor=actor["user_id"], fixed=fixed, revision=revision))
        scopes, grants = self.jobs.iam._graph(db, actor["user_id"])
        return fingerprint(
            dict(
                actor=actor["user_id"],
                fixed=fixed,
                grants=sorted(grants, key=lambda g: (g["scope_id"], g["role"])),
                scope_revisions={
                    s: scopes.get(s, {}).get("revision")
                    for group in fixed["required_scopes"]
                    for s in group
                },
                policy=role_policy(db, fixed["project"]),
            )
        )

    def preview(self, token, project, body):
        fixed, contents, confirmation = self.prepare(token, project, body)
        previews = []
        for item in fixed["files"]:
            original = contents[item["id"]]
            if isinstance(original, FileSource):
                with opened(original.path) as stream:
                    sample = stream.read(4096).decode("utf-8", errors="replace")
                previews.append(dict(**item, original_preview=sample, processed_preview=sample))
                continue
            processed = transform(original, item["mode"], input_id=item["id"]).data
            previews.append(
                dict(
                    **item,
                    original_preview="\n".join(
                        original.decode("utf-8").splitlines()[:10]
                    )[:4096],
                    processed_preview="\n".join(
                        processed.decode("utf-8").splitlines()[:10]
                    )[:4096],
                )
            )
        # Pin real files before advertising a runnable CLI; never invent a cwd.
        from ..inventory_export import write_export
        expires_at = None
        if fixed.get("temporary"):
            from .temporary_analysis import reserve
            expires_at = reserve(self.jobs, token, confirmation)

        with self.store.transaction() as db:
            actor = self.jobs.access(db, token)
            if self.confirmation(db, actor, fixed) != confirmation:
                raise WebUIError(
                    "WEBUI_CONFLICT", "権限が変わりました。再確認してください。", 409
                )
            root = self.store.state / "offline-inputs"
            private_directory(root)
            folder = root / confirmation
            if fixed.get("temporary"):
                cwd = folder
            else:
                _, project_service = self.inventory.registered(db, project)
                cwd = project_service.root
            with LockRoot(self.jobs.lock_path).acquire(
                ["output:offline-preview:" + confirmation], "offline-analysis"
            ):
                argv, definitions = execution_inputs(folder, fixed)
                for group in fixed.get('fabric_groups', []):
                    definitions['fabrics/' + group['id'] + '/ssh_known_hosts'] = contents['ssh_known_hosts']
                required = {"inputs/" + name: raw for name, raw in contents.items()}
                required.update(
                    {"inputs/" + name: raw for name, raw in definitions.items()}
                )
                if fixed["kind"] == "route-diff" and not fixed.get("saved_refs"):
                    required.update(
                        {
                            "inputs/" + f["side"] + "/" + f["id"]: contents[f["id"]]
                            for f in fixed["files"]
                        }
                    )
                if folder.exists():
                    private_directory(folder)
                    for name, raw in required.items():
                        for parent in (folder / name).parents:
                            if parent == root:
                                break
                            private_directory(parent)
                        if isinstance(raw, FileSource):
                            FileSource(folder / name, raw.sha256, len(raw)).verify()
                        else:
                            checked_bytes(folder / name, sha(raw), MAX_INPUT)
                else:
                    if len(list(root.iterdir())) >= 100:
                        raise WebUIError(
                            "WEBUI_OFFLINE_LIMIT",
                            "CLI 入力準備領域が 100 集合に達しました。管理者が使用状況を確認して整理してください。",
                            429,
                        )
                    require_capacity(self.store, additional_bytes=64 * 1024**2 + sum(len(v) for v in required.values()) * 3)
                    staging = root / (".staging-" + secrets.token_hex(16))
                    private_directory(staging)
                    try:
                        for name, raw in required.items():
                            path = staging / name
                            for parent in reversed(
                                path.parent.relative_to(staging).parents
                            ):
                                private_directory(staging / parent)
                            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                            write_input(path, raw)
                        for directory in [
                            p for p in staging.rglob("*") if p.is_dir()
                        ] + [staging]:
                            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                            try:
                                os.fsync(fd)
                            finally:
                                os.close(fd)
                        staging.rename(folder)
                        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
                        try:
                            os.fsync(fd)
                        finally:
                            os.close(fd)
                    finally:
                        if staging.exists():
                            shutil.rmtree(staging)
                if fixed.get("purpose") == "after":
                    from .health_followup import clone_before
                    if fixed.get("fabric_groups"):
                        from .multi_fabric import prepare_children
                        prepare_children(folder, fixed, preview=True)
                    else:
                        clone_before(folder, fixed, "operations", reuse=True)
                self.store.audit(
                    db, actor["user_id"], "offline.inputs.prepare", "success", project or "temporary"
                )
        from .device_collection import fixed_cli_limitation
        cli_message = fixed_cli_limitation(fixed)
        return dict(
            confirmation=confirmation,
            purpose=fixed["purpose"],
            saved_sources=[{k:v for k,v in ref.items() if k != "required_scopes"} for ref in fixed.get("saved_refs", [])],
            before=fixed["before_ref"],
            temporary=bool(fixed.get("temporary")),
            expires_at=iso(expires_at),
            cli="" if cli_message else format_cli(Path(fixed.get("cli_cwd", cwd)), argv),
            cli_message=cli_message,
            cli_directory=str(cwd),
            cli_input_directory=str(folder / "inputs"),
            cli_required_files=[str(folder / name) for name in required],
            files=previews,
            hosts=[r["hostname"] for r in fixed["rows"]],
            inventory_revision=fixed["state"]["current"],
            profiles=fixed["profiles"],
            estimated_bytes=max(
                64 * 1024**2, sum(f["size"] for f in fixed["files"]) * 128
            ) + sum(len(raw) for name, raw in contents.items() if name.startswith("before-seed/")) * 3,
            contains_secrets=True,
        )

    def submit(self, token, project, body):
        # Replay is permitted only for identical bytes/options and current authorization.
        request_hash = fingerprint(body.model_dump(exclude={"request_key": True, "password": True, "enable_secret": True, "bastion": {"password", "key_passphrase"}}))
        with self.store.transaction() as db:
            actor = self.jobs.access(db, token)
            old = db.execute(
                "SELECT * FROM jobs WHERE actor=? AND project IS ? AND request_key=?",
                (actor["user_id"], project, body.request_key),
            ).fetchone()
            if old:
                if old["request_hash"] != request_hash:
                    raise WebUIError(
                        "WEBUI_CONFLICT", "同じ受付キーで入力が変更されています。", 409
                    )
                self.jobs.access(db, token, old["id"])
                return self.jobs.public(old)
        fixed, contents, confirmation = self.prepare(token, project, body)
        if not secrets.compare_digest(body.confirmation, confirmation):
            raise WebUIError(
                "WEBUI_CONFLICT",
                "入力・台帳・権限が変わりました。もう一度確認してください。",
                409,
            )
        ident = secrets.token_hex(16)
        folder = self.jobs.folder(ident, fixed)
        accepted = False
        try:
            with self.store.transaction() as db:
                actor = self.jobs.access(db, token)
                if not self.jobs.permitted(db, actor["user_id"], fixed):
                    raise WebUIError(
                        "WEBUI_IAM_FORBIDDEN", "実効権限が変わりました。", 403
                    )
                if self.confirmation(db, actor, fixed) != confirmation:
                    raise WebUIError(
                        "WEBUI_CONFLICT",
                        "権限が更新されました。もう一度確認してください。",
                        409,
                    )
                if project is None:
                    prepared = db.execute("SELECT * FROM temporary_inputs WHERE id=? AND actor=?", (confirmation, actor["user_id"])).fetchone()
                    if not prepared or prepared["expires_at"] <= self.store.clock():
                        raise WebUIError("WEBUI_OFFLINE_EXPIRED", "入力確認の保存期限を過ぎました。再確認してください。", 410)
                else:
                    _, project_service = self.inventory.registered(db, project)
                    current = project_service.inspect()
                    self.inventory.require_identity(db, project, current)
                    if current["current"] != fixed["state"]["current"]:
                        raise WebUIError(
                            "WEBUI_CONFLICT",
                            "台帳が更新されました。もう一度確認してください。",
                            409,
                        )
                old = db.execute(
                    "SELECT * FROM jobs WHERE actor=? AND project IS ? AND request_key=?",
                    (actor["user_id"], project, body.request_key),
                ).fetchone()
                if old:
                    if old["request_hash"] != request_hash:
                        raise WebUIError(
                            "WEBUI_CONFLICT",
                            "同じ受付キーで入力が変更されています。",
                            409,
                        )
                    return self.jobs.public(old)
                if (
                    db.execute(
                        "SELECT count(*) FROM jobs WHERE state='queued'"
                    ).fetchone()[0]
                    >= 100
                    or db.execute(
                        "SELECT count(*) FROM jobs WHERE state='queued' AND actor=?",
                        (actor["user_id"],),
                    ).fetchone()[0]
                    >= 10
                ):
                    raise WebUIError(
                        "WEBUI_JOB_LIMIT",
                        "待機 job の上限です。完了を待ってください。",
                        429,
                    )
                require_capacity(
                    self.store,
                    additional_bytes=max(
                        64 * 1024**2, sum(f["size"] for f in fixed["files"]) * 128
                    ) + sum(len(raw) for name, raw in contents.items() if name.startswith("before-seed/")) * 3,
                )
                private_directory(self.jobs.root)
                private_directory(folder.parent)
                private_directory(folder)
                private_directory(folder / "inputs")
                from ..inventory_export import write_export

                for name, raw in contents.items():
                    destination = folder / "inputs" / name
                    destination.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                    write_input(destination, raw)
                for directory in (folder / "inputs", folder, self.jobs.root):
                    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                if fixed.get("before_ref"):
                    from .temporary_analysis import require_data
                    from .health_followup import access_before
                    _, source = access_before(self, db, token, project, fixed.get("scope_id"), fixed["before_ref"]["id"])
                    require_data(self.store, source)
                    if json.loads(source["result"])["artifacts_sha256"] != fixed["before_ref"]["artifacts_sha256"]:
                        invalid("比較元 before が変更されました。再確認してください。", 409)
                fixed["lock_root"] = str(LockRoot(self.jobs.lock_path).root)
                if project is None:
                    fixed["preview_id"] = confirmation
                now = self.store.clock()
                db.execute(
                    "INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated) VALUES(?,?,?,?,?,?,'queued',?,?)",
                    (
                        ident,
                        actor["user_id"],
                        project,
                        body.request_key,
                        request_hash,
                        json.dumps(fixed),
                        now,
                        now,
                    ),
                )
                self.store.audit(db, actor["user_id"], "job.accept", "success", ident)
                result = self.jobs.public(
                    db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
                )
            accepted = True
            return result
        finally:
            if not accepted and folder.exists():
                shutil.rmtree(folder)


def format_cli(cwd, argv):
    return "cd " + shlex.quote(str(cwd)) + " &&\n" + shlex.join(["alred", *argv])


def execution_inputs(folder, payload):
    """Share fixed CLI arguments; auxiliary content remains internal to the worker."""
    if payload.get("fabric_groups"):
        from .multi_fabric import execution_inputs as batch_inputs
        return batch_inputs(folder, payload)
    definitions = {}
    if payload["kind"] == "route-diff":
        argv = [
            "route-diff-nxos",
            "--before",
            str(folder / "inputs/before"),
            "--after",
            str(folder / "inputs/after"),
            "--input-format",
            "nxos-transcript",
            "--before-transcript-timestamp-prefix",
            payload["before_prefix"],
            "--after-transcript-timestamp-prefix",
            payload["after_prefix"],
            "--output-dir",
            str(folder / "report"),
            "--no-progress",
        ]
        if payload.get("saved_refs"):
            sources = []
            for row in payload['rows']:
                host = row['hostname']
                sides = {}
                for side in ('before', 'after'):
                    sides[side] = [dict(path=f['id'], **f.get('source', {'input_format':'nxos-transcript'})) for f in payload['files'] if f['side']==side and host in f['hosts']]
                sources.append(dict(host=host, **sides))
            definitions['sources.yaml'] = yaml.safe_dump(dict(api_version='alred/v1',kind='RouteDiffSourceMap',metadata=dict(name='web-saved-route'),spec=dict(hosts=sources)), sort_keys=False).encode()
            argv = ['route-diff-nxos', '--source-map', str(folder/'inputs/sources.yaml'), '--before-transcript-timestamp-prefix', payload['before_prefix'], '--after-transcript-timestamp-prefix', payload['after_prefix'], '--output-dir', str(folder/'report'), '--no-progress']
        argv += ["--af", payload.get("af", "both")]
        for vrf in payload.get("vrfs", []):
            argv += ["--vrf", vrf]
    else:
        hosts = {
            "all": {
                "hosts": {
                    r["hostname"]: {
                        "ansible_host": r["ip"],
                        "device_type": r["device_type"],
                    }
                    for r in payload["rows"]
                }
            }
        }
        if payload.get("input_source") == "device":
            from ..inventory import apply_device_inventory_defaults
            hosts = apply_device_inventory_defaults(hosts)
        definitions["hosts.yaml"] = yaml.safe_dump(hosts).encode()
        from ..parsing import DEFAULT_DESCRIPTION_RULES

        definitions["description-rules.yaml"] = yaml.safe_dump(
            DEFAULT_DESCRIPTION_RULES
        ).encode()
        definitions["roles.yaml"] = b"schema_version: 1\nrole_detection: {}\n"
        definitions["sites.yaml"] = b"schema_version: 1\nsite_detection: {}\n"
        argv = [
            "health-check",
            "snapshot",
            "--input-format",
            "nxos-transcript",
            "--phase",
            "before",
            "--purpose",
            "change" if payload.get("purpose") in {"before", "after"} else "inspection",
            "--change-id",
            "WEB-" + folder.name,
            "--operations-root",
            str(folder / "operations"),
            "--hosts",
            str(folder / "inputs/hosts.yaml"),
            "--roles",
            str(folder / "inputs/roles.yaml"),
            "--sites",
            str(folder / "inputs/sites.yaml"),
            "--description-rules",
            str(folder / "inputs/description-rules.yaml"),
            "--transcript-timestamp-prefix",
            payload["before_prefix"],
        ]
        if payload.get("purpose") == "after":
            argv[1] = "after"
            for option in ("--phase", "--purpose"):
                position = argv.index(option)
                del argv[position:position + 2]
            argv[argv.index("--change-id") + 1] = payload["before_ref"]["change_id"]
        for record in payload["files"]:
            argv += ["--input", str(folder / "inputs" / record["id"])]
        for profile in payload["profiles"]:
            argv += ["--profile", profile]
    if payload.get("input_source") == "device":
        from .device_collection import collection_options
        argv, definitions = collection_options(folder, payload, argv, definitions)
    return argv, definitions


def execute(folder, payload, check, credentials=None, *, archive=True):
    """Only fixed allowlisted argv reaches the existing parser/service; never a shell."""
    if payload.get("fabric_groups"):
        from .multi_fabric import execute as batch_execute
        return batch_execute(folder, payload, check, credentials)
    from ..cli import build_parser
    from ..inventory_export import write_export
    from ..route_diff.cli import execute as route_execute
    from ..route_diff.control import ProcessingControl

    for record in payload["files"]:
        checked_bytes(folder / "inputs" / record["id"], record["sha256"], 1024**2)
    for name, expected in payload["profile_hashes"].items():
        if _load_profile(name)[3] != expected:
            raise WebUIError(
                "WEBUI_CONFLICT",
                "profile が受付時から変更されました。再確認してください。",
                409,
            )
    argv, definitions = execution_inputs(folder, payload)
    if payload["kind"] == "route-diff" and not payload.get("saved_refs"):
        for record in payload["files"]:
            target = folder / "inputs" / record["side"]
            private_directory(target)
            write_export(
                target / record["id"],
                checked_bytes(
                    folder / "inputs" / record["id"], record["sha256"], MAX_INPUT
                ),
            )
    for name, content in definitions.items():
        write_export(folder / "inputs" / name, content)
    if payload["kind"] == "route-diff":
        route_execute(
            build_parser().parse_args(argv),
            control=ProcessingControl(lambda _: check()),
        )
        data = json.loads((folder / "report/route-diff.json").read_text())
        summary = dict(assessment=data["evaluation"], counts=data["summary"])
        result_path = "report/route-diff.json"
    else:
        check()
        if payload.get("purpose") == "after":
            from .health_followup import clone_before
            from .shared_operations import enabled
            if not enabled(payload):
                clone_before(folder, payload, "operations")
            clone_before(folder, payload, "operations-cli")
            check()
        from .shared_operations import configure
        configure(folder, payload, argv)
        args = build_parser().parse_args(argv)
        # Prevent implicit CWD definitions from changing accepted offline inputs.
        args._health_sites_default_disabled = True
        if payload.get("input_source") == "device":
            from .device_collection import verify_inputs
            from ..runtime_config import load_runtime_config
            verify_inputs(payload, credentials=credentials, check=check)
            if not credentials or credentials.get("username") != payload["username"]:
                raise WebUIError("WEBUI_CREDENTIAL_EXPIRED", "実行用の認証情報が失効しました。再入力して新しい実行を作成してください。", 409)
            if sha(checked_bytes(folder / "inputs/ssh_known_hosts", payload["known_hosts_sha256"])) != payload["known_hosts_sha256"]:
                invalid("SSH ホスト鍵のコピーが一致しません。", 409)
            args.ask_pass = False
            args.ask_become_pass = False
            args.password = credentials["password"]
            args.enable_secret = credentials.get("enable_secret", "")
            args._runtime_credentials_only = True
            if payload.get("ds07_rt_profile"):
                from .lab_route_probe import collection_reference
                ref = payload["ds07_rt_profile"]
                if collection_reference(ref["profile"], payload) != ref:
                    raise WebUIError("WEBUI_COLLECTION_INPUT", "固定した RT 観測の対象が変わりました。", 409)
                args._ds07_rt_evidence = True
            args._catalog_registration_managed = True
            args._collection_checkpoint = check
            args._resolved_runtime_config = load_runtime_config(str(folder / "inputs/runtime.yaml"))
            args._reservation_capability = getattr(check, "reservation_capability", None)
            if payload.get('lab_runtime'):
                args._lab_project_root=payload['project_root']
                args._lab_runtime_binding_id=payload['lab_runtime']['id']
        try:
            from .bastion_execution import execution as bastion_execution
            with bastion_execution(args, payload, credentials or {}, check):
                args.func(args)
        except SystemExit as exc:
            if payload.get("input_source") == "device" and getattr(args, "_collection_result", {}).get("collected") == 0:
                raise WebUIError("WEBUI_COLLECTION_FAILED", "収集に成功した機器がありません。接続先・ホスト鍵・認証情報とサーバーの collect.log を確認してください。", 409) from exc
            raise WebUIError(
                "WEBUI_OFFLINE_VALIDATION",
                "正常性確認の入力検証に失敗しました。原本を確認して再実行してください。",
                422,
            ) from exc
        check()
        if payload.get("shared_operation"):
            from .shared_operations import workspace
            operation = workspace(payload)
            matches = [operation.operation_root / "health" / ("report" if payload.get("purpose") == "after" else "before") / "health-result.json"]
        else:
            matches = list(
                (folder / "operations").glob(
                    "live/*/*/*/*/health/" + ("report" if payload.get("purpose") == "after" else "before") + "/health-result.json"
                )
            )
        if len(matches) != 1:
            raise WebUIError(
                "WEBUI_JOB_RESULT", "正常性確認の成果物を確定できません。", 409
            )
        data = json.loads(matches[0].read_text())
        summary = dict(assessment=data["result"], counts=data["counts"])
        windows = payload.get("inspection_maintenance", {}).get("windows", [])
        if windows and payload.get("purpose") == "inspection" and payload.get("input_source") == "device":
            from ..health.maintenance import inspection_review
            maintenance = inspection_review(matches[0], data, windows)
            maintenance["skipped"] = payload["inspection_maintenance"]["skipped"]
            maintenance["windows"] = [
                {"id": w["id"], "start": w["start"], "end": w["end"]} for w in windows
            ]
            maintenance["inventory_generation"] = payload["state"]["current"]
            reviews = payload.get("inspection_peer_reviews", {})
            if reviews:
                maintenance["peer_reviews"] = [
                    {"id": w["id"], **{key: reviews[w["id"]][key] for key in
                     ("registered_generation", "generation", "record_hash", "source_hash")}}
                    for w in windows if w["links"] and w["id"] in reviews
                ]
            summary["maintenance"] = maintenance
            write_export(folder / "inspection-maintenance.json", json.dumps(maintenance, ensure_ascii=False).encode())
        if payload.get("input_source") == "device":
            summary["collection"] = getattr(args, "_collection_result", None)
        result_path = ("operations/" + matches[0].relative_to(operation.operations_root).as_posix()) if payload.get("shared_operation") else matches[0].relative_to(folder).as_posix()
    check()
    replay = list(argv)
    if payload["kind"] == "route-diff":
        replay[replay.index("--output-dir") + 1] = str(folder / "report-cli")
    elif payload.get("purpose") == "after":
        replay[replay.index("--operations-root") + 1] = str(folder / "operations-cli")
    else:
        replay[replay.index("--change-id") + 1] += "-CLI"
    from .device_collection import fixed_cli_limitation
    cli = "" if fixed_cli_limitation(payload) else format_cli(Path(payload.get("cli_cwd", folder)), replay)
    return publish(folder, payload, check, result_path, cli, summary, archive=archive)


def publish(folder, payload, check, result_path, cli, summary, *, archive=True, fabric_results=None):
    from ..inventory_export import write_export
    if payload.get("input_source") == "device" and payload.get("kind") in {"health-snapshot", "managed-health"} and not payload.get("fabric_groups"):
        from .collection_catalog import register_result
        summary["catalog"] = register_result(folder, payload, check)
    bulk = payload.get("kind") in {"overlay-plan", "managed-change", "managed-health"}
    poll = bulk_file_checkpoint(check) if bulk else check
    files, total = [], 0
    from .shared_operations import members
    if payload.get('shared_operation'):
        from .shared_operations import workspace
        op = workspace(payload)
        index_target = folder / 'operations/.index' / (op.change_id + '.yaml')
        index_target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        write_export(index_target, (op.operations_root / '.index' / (op.change_id + '.yaml')).read_bytes())
    paths = [(p, p.relative_to(folder).as_posix(), None) for p in sorted(folder.rglob("*"))]
    paths += members(payload)
    for path, logical, source in paths:
        if any(part in {"operations-cli", "private-inputs"} for part in Path(logical).parts):
            continue
        if path.is_symlink():
            continue  # CLI latest aliases are not archive members.
        if not path.is_file():
            continue
        path.chmod(0o600)
        with opened(path) as stream:
            size = os.fstat(stream.fileno()).st_size
            digest = digest_file(stream, poll)
            os.fsync(stream.fileno())
        total += size
        files.append(dict(id=str(len(files)), path=logical, size=size, sha256=digest, **({'operation_source': source} if source else {})))
    if payload.get('shared_operation'):
        from ..operation_content import retain
        retain(**payload['shared_operation'], reference='web-' + folder.name)
    if payload.get('fabric_groups') and payload.get('operation_layout') == 1:
        for group in payload['fabric_groups']:
            child_manifest = folder / 'fabrics' / group['id'] / 'artifacts.json'
            if child_manifest.exists():
                child_data = json.loads(child_manifest.read_text())
                for item in child_data['files']:
                    if item.get('operation_source'):
                        files.append(dict(item, id=str(len(files)), path='fabrics/' + group['id'] + '/' + item['path']))
                        total += item['size']
    manifest = dict(files=files, result_path=result_path, cli=cli, purpose=payload.get("purpose", "inspection"), before=payload.get("before_ref"))
    if payload.get("inspection_maintenance", {}).get("windows"):
        from .device_collection import fixed_cli_limitation
        manifest.update(cli="", cli_unavailable_reason=fixed_cli_limitation(payload))
    if fabric_results is not None:
        manifest["fabric_results"] = fabric_results
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False) + "\n").encode()
    if len(manifest_bytes) > MAX_MANIFEST:
        invalid("成果物一覧が 64 MiB を超えました。対象を分割してください。", 413)
    if bulk:
        check()
    write_export(folder / "artifacts.json", manifest_bytes)
    result = dict(filename=payload["kind"] + ".zip", source_bytes=total, artifacts_sha256=sha(manifest_bytes), **summary)
    if not archive:
        return result, None
    # Archive failures are distinct from a valid, published analysis result.
    from .large_files import create_archive
    try:
        policy = read_download_policy(Path(payload.get("control_root", folder)))
        result.update(create_archive(
            folder, files, manifest_bytes, getattr(check, "archive", check), policy,
            progress=getattr(check, "event", None),
        ))
    except (OSError, WebUIError) as exc:
        if isinstance(exc, WebUIError) and exc.code not in {"WEBUI_ARCHIVE_LIMIT", "WEBUI_CAPACITY_HOLD", "WEBUI_DOWNLOAD_POLICY"}:
            raise
        result.update(archive_state="failed", archive_error=getattr(exc, "code", "WEBUI_ARCHIVE_STORAGE"), size=0)
    return result, None


def export_allowed(jobs, db, actor, payload):
    if payload.get("kind") == "evidence-import":
        return  # The archive contains generated import metadata only, no uploaded members.
    if payload.get("kind") == "support-create":
        return  # Only common exporter redacted artifacts are published.
    if payload.get("kind") == "evidence-create" and payload.get("evidence_options", {}).get("config_content") == "sanitized":
        return  # Common jobs.access has already checked every pinned scope.
    if payload.get("temporary"):
        from .temporary_analysis import require
        require(db, actor["user_id"])
        if payload.get("owner") != actor["user_id"]:
            raise WebUIError("WEBUI_JOB_NOT_FOUND", "対象の解析がありません。", 404)
        return
    scopes, grants = jobs.iam._graph(db, actor["user_id"])
    if not all(
        any(
            permits(
                db, payload["project"], roles_for(scopes, grants, s), "secret_export"
            )
            for s in group
            if s in scopes
        )
        for group in payload["required_scopes"] + payload.get("observation_scopes", [])
    ):
        raise WebUIError("WEBUI_IAM_FORBIDDEN", "機密情報の取得権限が必要です。", 403)


def health_views(manifest, purpose):
    """Resolve exact canonical paths, never a basename from copied before inputs."""
    report = Path(manifest["result_path"]).parent
    phase = report.parent / purpose if purpose in {"after", "rollback"} else report
    entries = {entry["path"]: entry for entry in manifest["files"]}
    def entry(root, name):
        return entries.get((root / name).as_posix())
    raw = []
    for path, item in entries.items():
        category = None
        if Path(path).parent == Path("inputs") and path.endswith(".log"):
            category = "入力原本"
        elif path.startswith((phase / "raw").as_posix() + "/"):
            category = "コマンド別 raw"
        elif path.startswith((phase / "transcripts").as_posix() + "/"):
            category = "前処理の保存ログ・記録"
        if category:
            raw.append(dict(item, category=category))
    return dict(
        phase=purpose if purpose in {"after", "rollback"} else "before",
        checklist=dict(json=entry(report, "health-result.json"), markdown=entry(report, "summary.md" if purpose in {"after", "rollback"} else "checklist.md")),
        devices=dict(csv=entry(phase, "device-summary.csv"), markdown=entry(phase, "device-summary.md")),
        vni=dict(csv=entry(phase, "vni-map.csv"), markdown=entry(phase, "vni-map.md")),
        vni_diff=dict(csv=entry(report, "vni-map-diff.csv"), markdown=entry(report, "vni-map-diff.md"),
                      json=entry(report, "vni-map-diff.json")) if purpose in {"after", "rollback"} else None,
        raw=raw,
    )


def csv_table(raw):
    """Bound display size without changing the original downloadable CSV."""
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        columns = next(reader, [])
        if not columns or len(columns) > 256:
            invalid("CSV の列数を確認してください。表示上限は 256 列です。")
        rows, total = [], 0
        for row in reader:
            if len(row) != len(columns):
                invalid("CSV の列数が一致しません。元ファイルを確認してください。")
            total += 1
            if total <= 10000:
                rows.append(row)
    except (UnicodeError, csv.Error) as exc:
        raise WebUIError("WEBUI_OFFLINE_INPUT", "CSV を読み取れません。元ファイルを確認してください。", 422) from exc
    return dict(columns=columns, rows=rows, total=total, truncated=total > len(rows))


def _artifact_grant(jobs, db, token, ident, viewer, download):
    actor, row = jobs.access(db, token, ident, readonly=True)
    from .temporary_analysis import require_data
    require_data(jobs.store, row)
    payload = json.loads(row["payload"])
    from .jobs import has_published_result
    if payload.get("kind") not in KINDS or not has_published_result(row):
        raise WebUIError(
            "WEBUI_JOB_RESULT", "公開済みの解析結果がありません。", 409
        )
    allow_download = False
    if viewer:
        if payload.get("kind") != "route-diff":
            raise WebUIError(
                "WEBUI_JOB_NOT_FOUND", "対象のビューアーがありません。", 404
            )
        try:
            export_allowed(jobs, db, actor, payload)
            allow_download = True
        except WebUIError as exc:
            if exc.code != "WEBUI_IAM_FORBIDDEN":
                raise
    if download:
        export_allowed(jobs, db, actor, payload)
    return actor["user_id"], dict(row), allow_download


@contextmanager
def _artifact_source(jobs, token, ident, viewer, download):
    with jobs.store.read_snapshot() as db:
        grant = _artifact_grant(jobs, db, token, ident, viewer, download)
    user_id, row, allow_download = grant
    # All file I/O and decoding must finish before the audit transaction.
    yield row, allow_download
    with jobs.store.transaction("viewer_audit" if viewer else "artifact_audit") as db:
        if _artifact_grant(jobs, db, token, ident, viewer, download) != grant:
            raise WebUIError("WEBUI_CONFLICT", "対象または権限が変わりました。再度開いてください。", 409)
        jobs.store.audit(
            db, user_id, "job.artifact.download" if download else "job.artifact.read",
            "success", ident,
        )


def artifacts(jobs, token, ident, artifact_id=None, *, download=False, viewer=False, table=False):
    with _artifact_source(jobs, token, ident, viewer, download) as (row, allow_download):
        payload = json.loads(row["payload"])
        folder = jobs.folder(ident, payload)
        if jobs.root.is_symlink() or folder.is_symlink():
            raise WebUIError("WEBUI_JOB_RESULT", "保存先を確認してください。", 409)
        result = json.loads(row["result"])
        manifest = json.loads(
            checked_bytes(
                folder / "artifacts.json", result["artifacts_sha256"], MAX_MANIFEST
            )
        )
        if viewer:
            artifact_id = next(
                (
                    f["id"]
                    for f in manifest["files"]
                    if f["path"] == "report/index.html"
                ),
                "missing",
            )
        entry = (
            next((f for f in manifest["files"] if f["id"] == artifact_id), None)
            if artifact_id is not None
            else next(
                f for f in manifest["files"] if f["path"] == manifest["result_path"]
            )
        )
        if not entry:
            raise WebUIError("WEBUI_JOB_NOT_FOUND", "対象の成果物がありません。", 404)
        path = Path(entry["path"])
        if (
            path.is_absolute()
            or ".." in path.parts
            or any((folder / p).is_symlink() for p in [path, *path.parents])
        ):
            raise WebUIError(
                "WEBUI_JOB_RESULT", "成果物の path を確認してください。", 409
            )
        if path.suffix.lower() == ".html" and not download and not viewer:
            invalid("HTML はダウンロードして確認してください。")
        maximum = MAX_RESULT if download else 4 * 1024**2
        topology_view = payload["kind"] == "topology-generate" and artifact_id is None and not download and not viewer
        if topology_view:
            from .topology_models import TOPOLOGY_VIEW_BYTES
            maximum = TOPOLOGY_VIEW_BYTES
        if entry["size"] > maximum:
            if topology_view:
                from .topology_read import view_limit
                view_limit()
            invalid("表示上限を超えています。一括 ZIP で取得してください。", 413)
        from .artifact_sources import path_for
        raw = checked_bytes(path_for(folder, entry), entry["sha256"], maximum=max(maximum, MAX_RESULT))
        if payload['kind']=='lab-transfer' and entry['path']=='lab-transfer.json' and b'"external_cli"' in raw:
            if artifact_id is not None:
                invalid('旧転送記録は履歴の概要から確認してください。', 409)
            data = json.loads(raw)
            data.pop('external_cli', None)
            raw = json.dumps(data).encode()
        if table:
            if path.suffix.lower() != ".csv" or artifact_id is None or download or viewer:
                invalid("表表示は CSV の閲覧だけに対応しています。")
            table_value = csv_table(raw)
        if table:
            return dict(**entry, table=table_value)
        if viewer:
            return raw.decode("utf-8"), allow_download
        if artifact_id is None:
            from .multi_fabric import views as batch_views
            from .device_collection import fixed_cli_limitation
            return dict(
                kind="health-snapshot" if payload["kind"] == "managed-health" else payload["kind"],
                action=payload.get("action"),
                managed_health=result.get("managed_health"),
                convergence=result.get("convergence"),
                input_source=payload.get("input_source", "upload"),
                purpose=payload.get("purpose", "inspection"),
                saved_sources=[{k:v for k,v in ref.items() if k != "required_scopes"} for ref in payload.get("saved_refs", [])],
                before=payload.get("before_ref"),
                observation=payload.get("observation"),
                data=json.loads(raw) | ({"maintenance": result["maintenance"]} if "maintenance" in result else {}),
                files=manifest["files"],
                cli="" if fixed_cli_limitation(payload) else manifest["cli"],
                cli_message=fixed_cli_limitation(payload) or manifest.get('cli_unavailable_reason'),
                contains_secrets=True,
                archive_state=result.get("archive_state", "ready"),
                archive_available=payload.get('restoration', {}).get('archive_available'),
                archive_error=result.get("archive_error"),
                source_bytes=result.get("source_bytes"),
                archive_bytes=result.get("size"),
                health_views=health_views(manifest, payload.get("purpose", "inspection")) if payload["kind"] in {"health-snapshot", "managed-health"} and not payload.get('fabric_groups') else None,
                fabric_results=batch_views(manifest, payload['purpose']) if payload.get('fabric_groups') else None,
            )
        return dict(
            **entry, filename=path.name, content_base64=base64.b64encode(raw).decode()
        )


def viewer_permission(jobs, token, ident):
    with jobs.store.read_snapshot() as db:
        actor, row = jobs.access(db, token, ident, readonly=True)
        from .temporary_analysis import require_data
        require_data(jobs.store, row)
        payload = json.loads(row["payload"])
        if payload.get("kind") != "route-diff" or row["state"] != "succeeded":
            raise WebUIError("WEBUI_JOB_NOT_FOUND", "表示可能な結果がありません。", 404)
        try:
            export_allowed(jobs, db, actor, payload)
            return {"can_download": True}
        except WebUIError as exc:
            if exc.code != "WEBUI_IAM_FORBIDDEN":
                raise
            return {"can_download": False}
