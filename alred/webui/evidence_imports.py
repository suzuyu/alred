"""Private resumable upload staging; imports never connect to devices."""

import base64
from contextlib import contextmanager
import binascii
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import re
import time

from .config import WebUIError, atomic_private, private_directory, read_private
from .audit_usage import require_capacity
from .iam import roles_for
from .role_policy import permits
from .large_files import opened, digest_file
from ..collection_catalog import encoded
from ..runtime_locks import LockRoot, fingerprint
from ..portable_evidence import (
    verify_evidence_package,
    inspect_evidence_package,
    import_evidence_package,
    EvidencePackageError,
)

DEFAULT_LIMITS = dict(
    schema_version=1,
    archive_bytes=8 * 1024**3,
    total_bytes=20 * 1024**3,
    member_bytes=256 * 1024**2,
    members=100000,
    depth=16,
    ratio=1000,
    seconds=1800,
)


@contextmanager
def output_lock(root, resource):
    lease = LockRoot(root).acquire([resource], "offline-analysis")
    try:
        yield
    finally:
        lease.release()  # Atomic publication / hash checks detect incomplete file work.


def upload_lock(root, ident):
    return output_lock(root, "output:evidence-upload:" + ident)


def valid_id(value):
    if not re.fullmatch(r"[a-f0-9]{32}", value):
        fail("受領 ID を確認してください。", 404)


def fail(message, status=409):
    raise WebUIError("WEBUI_EVIDENCE_IMPORT", message, status)


def policy(state):
    path = Path(state) / "evidence-import-policy.yaml"
    if not path.exists():
        return dict(DEFAULT_LIMITS)
    from ..evidence_yaml import load_manifest

    try:
        value = load_manifest(read_private(path, maximum=65536))
    except ValueError:
        fail("Evidence import 設定ファイルを確認してください。", 422)
    return validate_policy(value)


def validate_policy(value):
    if (
        not isinstance(value, dict)
        or set(value) != set(DEFAULT_LIMITS)
        or value["schema_version"] != 1
        or any(type(v) is not int or v < 1 or v > 2**53 - 1 for v in value.values())
    ):
        fail("Evidence import 上限は全項目を正の整数で指定してください。", 422)
    return dict(value)



class EvidenceImports:
    upload_purpose = "evidence"
    fail = staticmethod(fail)

    def upload_policy(self):
        return policy(self.store.state)

    def __init__(self, inventory, jobs):
        self.inventory, self.jobs, self.store = inventory, jobs, jobs.store
        self.root = self.store.state / "evidence-uploads"

    def authorize(self, db, token, project, sensitive):
        actor = self.jobs.access(db, token)
        scopes, grants = self.jobs.iam._graph(db, actor["user_id"])
        permission = "evidence_import_sensitive" if sensitive else "evidence_import"
        if (
            project not in scopes
            or scopes[project]["kind"] != "project"
            or not permits(db, project, roles_for(scopes, grants, project), permission)
        ):
            self.fail("受領先 Project の Evidence import 操作許可が必要です。", 403)
        return actor

    def load(self, db, token, project, ident):
        actor = self.jobs.access(db, token)
        value = json.loads(
            read_private(self.root / ident / "upload.json", maximum=65536)
        )
        if value["actor"] != actor["user_id"] or value["project"] != project:
            self.fail("利用可能な受領データがありません。", 404)
        self.authorize(db, token, project, value["sensitive"])
        if value["expires"] <= self.store.clock():
            self.fail("受領期限の 7 日を過ぎました。新しくアップロードしてください。", 410)
        return actor, value

    def lab_target(self, db, token, project):
        from .lab_projects import LabProjects
        from .virtual_lab import generation_origin, runtime_status

        service = LabProjects(self.inventory, self.jobs)
        actor, _, backend, state = service.authorize(db, token, project)
        reason = runtime_status(backend, state)[2]
        if reason:
            fail(reason)
        if state["current"]:
            lab = state["lab"]
            generation_origin(service, db, actor, project, backend, lab["lab_id"], lab["generation_id"])
        return dict(target=state["project"]["id"], current=state["current"])

    def begin(self, token, project, body):
        lab = getattr(body, "lab", False)
        checksum = body.checksum
        supplied = getattr(body, "checksum_file", None)
        if supplied is not None:
            match = re.fullmatch(r"([0-9a-fA-F]{64})  (.+?)(?:\r?\n)?", supplied)
            if checksum is not None or not match or match[2] != body.filename:
                self.fail("対応する archive 名を含む checksum 1 件だけを指定してください。", 422)
            checksum = match[1].lower()
        if lab and (not checksum or body.sensitive):
            self.fail("外部 Package は秘密値除去版と別送の SHA-256 が必要です。", 422)
        limits = self.upload_policy()
        if body.size > limits["archive_bytes"]:
            self.fail("圧縮ファイルが import 上限を超えています。", 413)
        with self.store.transaction() as db:
            actor = self.authorize(db, token, project, body.sensitive)
            from .role_policy import reference_only
            if reference_only(db, project) and (not checksum or body.sensitive or lab):
                self.fail("参照専用 Project には秘密値除去済みの資料と checksum が必要です。", 422)
            receiver = self.lab_target(db, token, project) if lab else None
            require_capacity(self.store, additional_bytes=body.size * 2 + 8 * 1024**2)
            private_directory(self.root)
            # Existing import and abandoned upload data are never silently overwritten.
            if len(list(self.root.iterdir())) >= 100:
                self.fail(
                    "受領領域が 100 件に達しました。管理者が保管状況を確認してください。",
                    429,
                )
            ident = secrets.token_hex(16)
            folder = self.root / ident
            private_directory(folder)
            value = dict(
                id=ident,
                actor=actor["user_id"],
                project=project,
                filename=body.filename,
                size=body.size,
                checksum=checksum,
                lab=lab,
                lab_receiver=receiver,
                sensitive=body.sensitive,
                expires=self.store.clock() + 7 * 86400,
                state="receiving",
                limits=limits,
            )
            atomic_private(folder / "upload.json", encoded(value))
            atomic_private(folder / "upload.tar.gz", b"")
            self.store.audit(
                db, actor["user_id"], self.upload_purpose + ".upload.begin", "success", ident
            )
            return dict(
                id=ident,
                offset=0,
                warning=body.size >= 1024**3,
                chunk_bytes=1024**2,
                expires=value["expires"],
                limits=limits,
            )

    def chunk(self, token, project, ident, body):
        try:
            data = base64.b64decode(body.content, validate=True)
        except (ValueError, binascii.Error):
            self.fail("受領 chunk の形式が不正です。", 422)
        if (
            not data
            or len(data) > 1024**2
            or hashlib.sha256(data).hexdigest() != body.sha256
        ):
            self.fail("受領 chunk のサイズ・hash を確認してください。", 422)
        with upload_lock(self.jobs.lock_path, ident):
            with self.store.transaction() as db:
                actor, value = self.load(db, token, project, ident)
                if value["state"] != "receiving":
                    self.fail("受領は確定済みです。")
                path = self.root / ident / "upload.tar.gz"
                with opened(path) as stream:
                    size = os.fstat(stream.fileno()).st_size
                    if body.offset < size:
                        stream.seek(body.offset)
                        if (
                            body.offset + len(data) <= size
                            and stream.read(len(data)) == data
                        ):
                            return dict(offset=size)  # Lost response, identical chunk.
                        self.fail("再送 chunk の内容・offset が一致しません。")
                if body.offset != size or size + len(data) > value["size"]:
                    self.fail("受領 offset・全体サイズが一致しません。")
                require_capacity(self.store, additional_bytes=2 * len(data) + 1024**2)
                self.store.audit(
                    db,
                    actor["user_id"],
                    self.upload_purpose + ".upload.chunk",
                    "success",
                    json.dumps(dict(id=ident, offset=size, size=len(data))),
                )
                fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
                with os.fdopen(fd, "wb") as output:
                    output.write(data)
                    output.flush()
                    os.fsync(output.fileno())
                return dict(offset=size + len(data))

    def seal(self, token, project, ident):
        with upload_lock(self.jobs.lock_path, ident):
            with self.store.transaction() as db:
                actor, value = self.load(db, token, project, ident)
                if value["state"] == "receiving":
                    with opened(self.root / ident / "upload.tar.gz") as stream:
                        if os.fstat(stream.fileno()).st_size != value["size"]:
                            self.fail("受領が完了していません。")
                        digest = digest_file(stream)
                    if value["checksum"] and digest != value["checksum"]:
                        self.fail("外部 checksum と archive の hash が一致しません。")
                    value.update(state="received", sha256=digest)
                    atomic_private(self.root / ident / "upload.json", encoded(value))
                self.store.audit(
                    db, actor["user_id"], self.upload_purpose + ".upload.seal", "success", ident
                )
                return {
                    k: value[k]
                    for k in (
                        "id",
                        "filename",
                        "size",
                        "sha256",
                        "sensitive",
                        "expires",
                        "state",
                    )
                }

    def submit(self, token, project, ident, body, ip):
        def authorize(db, token, action):
            return self.store._session(db, token)

        def operation(db, actor):
            _, value = self.load(db, token, project, ident)
            from .role_policy import reference_only
            reference = reference_only(db, project)
            if reference != body.confirm_source or (reference and (
                value["checksum"] != body.sha256 or value["sensitive"] or value.get("lab")
            )):
                fail("資料の登録先と checksum を確認してください。", 422)
            if value["state"] != "received" or value["sha256"] != body.sha256:
                fail("受領 hash を確認してから実行してください。")
            if value.get("lab") and value["checksum"] != body.sha256:
                fail("ラボ用の外部 checksum を再確認してください。")
            if value["sensitive"] and not body.acknowledge_sensitive:
                fail("機密を含む受領を明示確認してください。")
            old = db.execute(
                "SELECT * FROM jobs WHERE actor=? AND project=? AND request_key=?",
                (actor["user_id"], project, body.request_key),
            ).fetchone()
            request_hash = fingerprint(
                dict(upload=ident, sha256=body.sha256, sensitive=value["sensitive"])
            )
            if old:
                if old["request_hash"] != request_hash:
                    fail("同じ受付キーで受領対象が変わりました。")
                if value.get("lab"):
                    self.jobs.access(db, token, old["id"])
                return self.jobs.public(old), dict(job=old["id"], replayed=True)
            if value.get("lab") and self.lab_target(db, token, project) != value["lab_receiver"]:
                fail("受領先の台帳が変更されました。")
            _, service = self.inventory.registered(db, project)
            meta = service.inspect()["project"]
            if (meta.get("purpose") == "reference") != reference:
                fail("Project の登録と用途を再確認してください。")
            if reference:
                self.inventory.require_identity(db, project, {"project": meta})
            if (
                db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[
                    0
                ]
                >= 100
            ):
                fail("待機 job の上限です。", 429)
            output = service.path("imported-evidence") / (
                "verbatim" if value["sensitive"] else "sanitized"
            )
            require_capacity(
                self.store,
                path=service.root,
                additional_bytes=2 * value["size"] + 8 * 1024**2,
            )
            job = secrets.token_hex(16)
            now = self.store.clock()
            payload = dict(
                kind="evidence-import",
                project=project,
                project_root=str(service.root),
                reference_id=meta["id"] if reference else None,
                owner=actor["user_id"],
                required_scopes=[[project]],
                rows=[],
                state=dict(current=service.inspect()["current"]),
                upload=ident,
                upload_root=str(self.root / ident),
                archive_sha256=body.sha256,
                source_bytes=value["size"],
                sensitive=value["sensitive"],
                checksum=value["checksum"],
                lab=value.get("lab", False),
                lab_receiver=value.get("lab_receiver"),
                import_root=str(output),
                limits=value["limits"],
                control_root=str(self.store.state),
                lock_root=str(self.jobs.lock_path),
            )
            db.execute(
                "INSERT INTO jobs(id,actor,project,request_key,request_hash,payload,state,created,updated) VALUES(?,?,?,?,?,?,'queued',?,?)",
                (
                    job,
                    actor["user_id"],
                    project,
                    body.request_key,
                    request_hash,
                    json.dumps(payload),
                    now,
                    now,
                ),
            )
            return self.jobs.public(
                db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
            ), dict(job=job, upload=ident, sha256=body.sha256)

        with self.store.transaction() as db:
            actor, value = self.load(db, token, project, ident)
            if not value["sensitive"]:
                result, detail = operation(db, actor)
                self.store.audit(
                    db,
                    actor["user_id"],
                    "evidence.import.accept",
                    "success",
                    json.dumps(dict(detail, reason=body.reason)),
                )
                return token, result
        return self.store._admin_mutation(
            token,
            body.current_password.get_secret_value(),
            body.reason,
            ip,
            "evidence.import.accept",
            operation,
            authorize=authorize,
        )


def execute(folder, payload, check):
    from .large_files import FileSource
    from .offline_analysis import publish

    if payload.get("web_origin") or payload.get("lab"):
        from ..project import Project
        from .virtual_lab import runtime_status

        backend = Project(payload["project_root"])
        state = backend.inspect()
        receiver = payload.get("lab_receiver") or dict(
            target=payload["web_origin"]["target_id"], current=payload["state"]["current"]
        )
        if (state["project"].get("backend") != "containerlab" or state["project"]["id"] != receiver["target"]
                or state["current"] != receiver["current"] or runtime_status(backend, state)[2]):
            fail("受領先の台帳または稼働先が変更されました。")
    if payload.get("web_origin"):
        source = Path(payload["source_archive"])
    else:
        source = Path(payload["upload_root"]) / "upload.tar.gz"
    started = time.monotonic()

    def progress():
        check()
        if time.monotonic() - started > payload["limits"]["seconds"]:
            fail("検証時間の上限です。受領は公開していません。")
        require_capacity(None, path=folder, additional_bytes=8 * 1024**2)
        require_capacity(
            None, path=Path(payload["project_root"]), additional_bytes=8 * 1024**2
        )

    private_directory(folder / "private-inputs")
    fixed = folder / "private-inputs" / "upload.tar.gz"
    FileSource(source, payload["archive_sha256"], payload["source_bytes"]).copy(
        fixed, progress
    )
    source = fixed
    checksum = None
    if payload["checksum"]:
        checksum = folder / "external.sha256"
        atomic_private(checksum, (payload["checksum"] + "  upload.tar.gz\n").encode())
    limits = payload["limits"]
    try:
        verification = verify_evidence_package(
            source,
            checksum_file=checksum,
            limits=limits,
            check=progress,
            scratch_dir=folder,
        )
        info = inspect_evidence_package(
            source, limits=limits, check=progress, scratch_dir=folder
        )
        if (payload.get("web_origin") or payload.get("lab") or payload.get("reference_id")) and (
            info["profile"] != "digital-twin" or info["config_content"] != "sanitized"
            or not verification["external_checksum_verified"]
        ):
            fail("sanitized digital-twin を選択してください。")
        if info["contains_verbatim_config"] != payload["sensitive"]:
            fail("選択した機密区分と検証した Package の区分が一致しません。")
        progress()
        output = Path(payload["import_root"])
        private_directory(output.parent)
        private_directory(output)
        with output_lock(
            payload["lock_root"], "output:evidence-import:" + fingerprint(str(output))
        ):
            imported = import_evidence_package(
                source,
                output_dir=output,
                checksum_file=checksum,
                acknowledge_sensitive_config=payload["sensitive"],
                imported_at=datetime.now(timezone.utc),
                limits=limits,
                check=progress,
                scratch_dir=folder,
                reuse_identical=True,
            )
            result = {k: str(v) if isinstance(v, Path) else v for k, v in imported.items()}
            if payload.get("reference_id"):
                from ..project import Project
                from ..source_material import register
                item = register(Project(payload["project_root"]), imported["import_dir"], source,
                                payload["archive_sha256"], actor="web:" + payload["owner"],
                                expected=payload["reference_id"], check=progress)
                result["material_id"] = item["id"]
    except EvidencePackageError as exc:
        raise WebUIError(
            "WEBUI_EVIDENCE_VALIDATION",
            "Package の形式・hash・秘密値検査・展開上限を確認してください。",
            409,
        ) from exc
    atomic_private(
        folder / "import-result.json",
        encoded(
            dict(
                **result,
                verification=verification,
                contains_verbatim_config=payload["sensitive"],
            )
        ),
    )
    import shlex

    argv = [
        "alred",
        "evidence-package",
        "import",
        "--bundle",
        str(source),
        "--output-dir",
        str(output),
        "--reuse-identical",
        "--keep-latest-packages",
        "0",
    ]
    if payload["sensitive"]:
        argv += ["--acknowledge-sensitive-config"]
    if checksum:
        argv += ["--checksum-file", str(checksum)]
    if payload.get("reference_id"):
        argv = ["alred", "project", "source-add", "--project-dir", payload["project_root"],
                "--archive", str(source), "--checksum-file", str(checksum), "--confirm-source"]
    elif (payload.get("web_origin") or {}).get("kind") == "reference":
        argv = ["alred", "project", "source-use", "--project-dir", payload["project_root"],
                "--source-project-dir", payload["source_root"], "--material-id",
                payload["web_origin"]["material_id"], "--confirm-disclosure"]
    return publish(
        folder,
        payload,
        check,
        "import-result.json",
        shlex.join(argv),
        dict(imported=result),
    )


def cleanup(jobs):
    """Expire private transfer staging only; never prune received Project imports."""
    import shutil
    from ..runtime_locks import LockError

    root = jobs.store.state / "evidence-uploads"
    if not root.exists():
        return
    private_directory(root)
    with jobs.store.transaction() as db:
        protected = {
            json.loads(r["payload"]).get("upload")
            for r in db.execute(
                "SELECT payload FROM jobs WHERE state IN ('queued','running','cancel_requested')"
            )
        }
    for folder in root.iterdir():
        if (
            not re.fullmatch(r"[a-f0-9]{32}", folder.name)
            or folder.name in protected
            or folder.is_symlink()
        ):
            continue
        try:
            with upload_lock(jobs.lock_path, folder.name):
                value = json.loads(read_private(folder / "upload.json", maximum=65536))
                if value["expires"] > jobs.store.clock():
                    continue
                with jobs.store.transaction() as db:
                    # Recheck after acquiring the upload lock.
                    if db.execute(
                        "SELECT 1 FROM jobs WHERE state IN ('queued','running','cancel_requested') AND json_extract(payload,'$.upload')=?",
                        (folder.name,),
                    ).fetchone():
                        continue
                    jobs.store.audit(
                        db,
                        None,
                        "evidence.upload.expire.prepare",
                        "success",
                        folder.name,
                    )
                shutil.rmtree(folder)
                with jobs.store.transaction() as db:
                    jobs.store.audit(
                        db, None, "evidence.upload.expire", "success", folder.name
                    )
        except (LockError, WebUIError, OSError, ValueError, KeyError, TypeError):
            # Unrecognized staging is not a deletion candidate; an active lock is
            # left alone. No malformed file is guessed to be expired.
            continue
