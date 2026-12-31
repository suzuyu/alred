"""Fixed Overlay planning inputs; no approvals or device mutations here."""

from pathlib import Path
import json
from datetime import datetime, timezone
import hashlib
from types import SimpleNamespace
import shlex

from .collection_exports import CollectionExports, read_confirmation, failure
from .health_followup import load_before, clone_before
from .config import private_directory, atomic_private, WebUIError
from .audit_usage import require_capacity
from .offline_analysis import publish
from .direct_changes import inventory_document
from ..collection_catalog import encoded
from ..project import load_text, yml
from ..overlay_render import resolve_changeset
from ..schema import DocumentValidationError, UnsupportedSchemaError, validate_document
from ..schema import source_sha256
from ..inventory_export import write_export
from ..project_collections import ProjectCollections
from ..operation import OperationLock, open_operation_workspace
from .large_files import FileSource, opened, digest_file, bulk_file_checkpoint
from .reference_access import reference_request


def _src_enrollment(accounts, change_id, project, fabric, candidate):
    """Read only the operator-provisioned file for this Before in this WebUI."""
    from .config import read_private
    import re

    candidate_id = candidate["id"]
    if (not re.fullmatch(r"WEB-[a-f0-9]{32}", change_id)
            or not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", candidate_id)):
        return None
    path = Path(accounts).with_name(f"ds07-src-{change_id}-{candidate_id}.json")
    try:
        content = read_private(path, 256 * 1024, single_link=True)
    except FileNotFoundError:
        return None
    except OSError:
        failure("VRF 作成試験定義の保存先とファイル種別を確認してください。", 409)
    from .lab_enrollment import validate
    return validate(content, project, fabric, candidate, change_id)


def arguments(folder, payload=None):
    options = []
    if payload and payload.get("before_fail_ack"):
        options = ["--acknowledge-before-fail", "--before-fail-reason", payload["before_fail_ack"]["reason"]]
    if payload and payload.get("preparation_baseline"):
        options += ["--preparation-baseline", str(folder / "preparation-baseline.json")]
    if payload and payload.get("desired_candidate_id"):
        from ..health.execution_context import load_health_execution_context
        context = load_health_execution_context(folder / payload["before_ref"]["operation"])
        if payload.get("prohibit_save"):
            options.append("--prohibit-save")
        if payload.get("forwarding_request"):
            options += ["--forwarding-request", str(folder / "route-forwarding-request.yaml")]
        return ["project", "desired", "plan", "--project-dir", payload["project_root"],
                "--fabric-id", payload["managed_fabric_id"], "--candidate-id", payload["desired_candidate_id"],
                "--operations-root", str(folder / "operations"), "--change-id", payload["before_ref"]["change_id"],
                "--hosts", context["spec"]["inventory"]["path"], "--reason", "Web の希望状態変更計画"] + options
    return [
        "overlay-change",
        "plan",
        "--change-set",
        str(folder / "desired.yaml"),
        "--operations-root",
        str(folder / "operations"),
        "--hosts",
        str(folder / "hosts.yaml"),
    ] + options


def equivalent_cli(folder, payload):
    """Private WebUI observations cannot be reproduced by the standalone planner."""
    if payload.get("lab_probe") or payload.get("src_profile"):
        return ""
    return shlex.join(["alred", *arguments(folder, payload)])


def materialize(folder, payload, check):
    """Copy only previously verified source entries; never mutate a saved result."""
    private_directory(folder)
    if payload.get("preparation_baseline"):
        atomic_private(folder / "preparation-baseline.json", encoded(payload["preparation_baseline"]))
    for name, entry in payload["seed_entries"].items():
        check()
        relative = Path(name)
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or relative.parts[0] not in {"operations", "inputs"}
        ):
            failure("before の固定成果物 path が不正です。")
        from .large_files import FileSource

        target = folder / "inputs/before-seed" / relative
        for parent in reversed(target.parents):
            if parent == folder or folder in parent.parents:
                private_directory(parent)
        FileSource(Path(entry["path"]), entry["sha256"], entry["size"]).copy(
            target, check=check
        )
    clone_before(folder, payload, "operations")
    pin_raw_references(folder, payload, check)
    pin_context_references(folder, payload, check)
    (folder / "inputs").rename(folder / "private-inputs")
    if payload.get("group_selection"):
        from .device_group_selection import evidence
        atomic_private(folder / "device-group-selection.json", evidence(payload["group_selection"]))
    if payload.get("forwarding_request"):
        write_export(folder / "route-forwarding-request.yaml", yml(payload["forwarding_request"]).encode())
    write_export(folder / "desired.yaml", payload["desired"].encode())
    write_export(
        folder / "hosts.yaml", yml(inventory_document(payload["rows"])).encode()
    )


def pin_context_references(folder, payload, check):
    """Keep follow-up definitions in the plan's verified, private working copy."""
    import yaml

    operation = folder / payload["before_ref"]["operation"]
    context_path = operation / "health/execution-context.yaml"
    roles_path = operation / "health/resolved-roles.yaml"
    entries = {
        entry["path"]: (name, entry) for name, entry in payload["seed_entries"].items()
    }
    copied = {}

    def pin(reference):
        if not reference:
            return
        original = reference.get("path")
        item = entries.get(original)
        if item is None or not item[0].startswith("inputs/"):
            failure(
                "before の固定入力を確認できません。定義・台帳を含む before を収集し直してください。"
            )
        name, entry = item
        if reference.get("sha256", "").removeprefix("sha256:") != entry["sha256"]:
            failure("before の実行条件と固定入力の hash が一致しません。")
        target = folder / "context-inputs" / Path(name).relative_to("inputs")
        if original not in copied:
            for parent in reversed(target.parents):
                if parent == folder or folder in parent.parents:
                    private_directory(parent)
            source = folder / "inputs/before-seed" / name
            FileSource(source, entry["sha256"], entry["size"]).copy(target, check=check)
            copied[original] = target
        reference["path"] = str(target)

    if context_path.exists():
        document = yaml.safe_load(context_path.read_bytes())
        validate_document(document, kind="HealthCheckExecutionContext")
        spec = document["spec"]
        for key in ("inventory", "policy", "sites", "mappings", "description_rules"):
            pin(spec.get(key))
        for key in ("runtime_config", "ssh_known_hosts"):
            pin((spec.get("collection") or {}).get(key))
        if spec["authentication"].get("credentials_file"):
            failure(
                "認証ファイルを参照する before は Web の managed 変更に使用できません。"
            )
        atomic_private(context_path, yml(document).encode())
    if roles_path.exists():
        document = yaml.safe_load(roles_path.read_bytes())
        pin(document["spec"].get("source"))
        atomic_private(roles_path, yml(document).encode())


def pin_raw_references(folder, payload, check):
    """Make copied Config evidence independent of the original collection root."""
    import yaml

    original_metadata = yaml.safe_load(
        (
            folder
            / "inputs/before-seed"
            / payload["before_ref"]["operation"]
            / "metadata.yaml"
        ).read_bytes()
    )
    original_root = Path(original_metadata["spec"]["output_root"])
    operation = folder / payload["before_ref"]["operation"]
    mapping = {}
    for name, entry in payload["seed_entries"].items():
        path = Path(name)
        try:
            relative = path.relative_to(payload["before_ref"]["operation"])
        except ValueError:
            continue
        target = folder / path
        mapping[str(original_root / relative)] = target
        mapping[entry["path"]] = target
    for path in operation.rglob("snapshot.json"):
        check()
        document = json.loads(path.read_bytes())
        changed = False
        for host in document.get("hosts", {}).values():
            for identifier, source in host.get("sources", {}).items():
                raw = source.get("file")
                if raw in mapping:
                    source["file"] = str(mapping[raw])
                    changed = True
                if (
                    payload["before_ref"].get("input_source") == "device"
                    and identifier == "running_config"
                    and source.get("parse_status") == "parsed"
                ):
                    target = (
                        mapping.get(raw)
                        if Path(raw or "").is_absolute()
                        else path.parent / (raw or "")
                    )
                    if (
                        target is None
                        or ".." in Path(raw or "").parts
                        or not target.is_file()
                    ):
                        failure(
                            "固定 before に running-config の原本がありません。機器から before を取得し直してください。"
                        )
                    FileSource(
                        target,
                        source["sha256"].removeprefix("sha256:"),
                        target.stat().st_size,
                    ).verify(check)
        if changed:
            atomic_private(path, encoded(document))
    for path in operation.rglob("collection-manifest.yaml"):
        check()
        if path.is_symlink() or path.stat().st_size > 32 * 1024**2:
            failure("before の収集 manifest のサイズ・保存先を確認してください。")
        try:
            manifest = yaml.safe_load(path.read_bytes())
            validate_document(manifest, kind="CollectionManifest")
        except (yaml.YAMLError, DocumentValidationError, UnsupportedSchemaError):
            failure("before の収集 manifest の形式を確認してください。")
        changed = False
        for host in manifest["spec"]["hosts"].values():
            for record in host["commands"].values():
                target = mapping.get(record.get("file"))
                if target is not None:
                    record["file"] = str(target)
                    changed = True
        if changed:
            atomic_private(path, yml(manifest).encode())
    # Rebase current pointers only after every copied Snapshot is complete.
    for path in operation.rglob("current.json"):
        check()
        document = json.loads(path.read_bytes())
        changed = False
        for key in ("snapshot_path", "artifact_dir"):
            raw = document.get(key)
            if isinstance(raw, str) and Path(raw).is_absolute():
                try:
                    relative = Path(raw).relative_to(original_root)
                except ValueError:
                    continue
                document[key] = str(operation / relative)
                changed = True
        snapshot = document.get("snapshot_path")
        if (
            snapshot
            and Path(snapshot).is_relative_to(operation)
            and Path(snapshot).is_file()
        ):
            document["snapshot_sha256"] = source_sha256(snapshot)
            changed = True
        if changed:
            atomic_private(path, encoded(document))


class OverlayPlans(CollectionExports):
    kind = "overlay-plan"
    permission = "plan"
    audit_prefix = "overlay.plan"

    def plan(self, service, rows, body):
        return dict(snapshot=dict(entries=[]), rows=rows, excluded=[])

    @reference_request
    def enqueue(self, token, project, body):
        with self.store.transaction() as db:
            actor = self.jobs.access(db, token)
            existing = db.execute("SELECT id FROM jobs WHERE actor=? AND project=? AND request_key=?", (actor["user_id"], project, body.request_key)).fetchone()
        if existing:
            return super().enqueue(token, project, body)
        path = self.root / (body.confirmation + ".json")
        if path.exists():
            fixed = read_confirmation(path)
            with self.store.transaction() as db:
                actor = self.jobs.access(db, token)
                if fixed["actor"] != actor["user_id"] or fixed["project"] != project or fixed["scope"] != body.scope_id:
                    failure("計画確認の利用者・範囲が一致しません。", 403)
            from .device_group_selection import selected
            selected(self.inventory, self.jobs, token, project, body.scope_id,
                [SimpleNamespace(id=g["id"], revision=g["revision"]) for g in fixed["payload"].get("group_selection", [])])
            if fixed["payload"].get("route_planning_work"):
                from ..desired_route_work import PlanningFence
                PlanningFence.authorized_context(fixed["payload"]["route_planning_work"], "/unpublished-route-plan").check()
        return super().enqueue(token, project, body)

    def prepare(self, token, project, body):
        from .device_group_selection import selected
        group_selection = selected(self.inventory, self.jobs, token, project, body.scope_id, getattr(body, "device_groups", []))
        visible = self.inventory.read(token, project, body.scope_id)
        if not body.scope_id:
            failure("計画を作成する単一 Fabric を選択してください。")
        with self.store.transaction() as db:
            bindings = self.inventory.bindings(db, project)
            if not any(
                kind == "fabric" and val == body.scope_id
                for (kind, _), val in bindings.items()
            ):
                failure("計画は単一 Fabric を選択してください。")
        before, source, seed = load_before(
            self,
            token,
            project,
            body.scope_id,
            body.before_job,
            visible["current"],
            include_inputs=True,
        )
        if any(not set(g["hosts"]) <= set(before["hosts"]) for g in group_selection):
            failure("選択グループの全機器を含む参照データを選択してください。")
        acknowledged = getattr(body, "acknowledge_before_fail", False)
        reason = (getattr(body, "before_fail_reason", "") or "").strip()
        if acknowledged != bool(reason):
            failure("FAIL の確認チェックと利用理由を一緒に指定してください。", 422)
        if before.get("assessment") not in {"PASS", "WARN"} and not (before.get("assessment") == "FAIL" and acknowledged):
            raise WebUIError(
                "WEBUI_OVERLAY_BEFORE_INELIGIBLE",
                f"選択した before の判定は {before.get('assessment')} です。"
                "Checklist の根拠を確認してください。FAIL の場合は、変更内容の入力欄の下の『FAIL before の確認』で利用理由を入力し、受入チェックを付けてから再確認してください。UNKNOWN は利用できません。確認欄がなければ画面を再読み込みし、起動中の alred の更新を確認してください。",
                409,
            )
        if before.get('assessment') == 'FAIL' and acknowledged:
            from .iam import roles_for
            from .role_policy import permits
            with self.store.transaction() as db:
                actor = self.jobs.access(db, token)
                scopes, grants = self.jobs.iam._graph(db, actor["user_id"])
                from .work_policy import effective
                if "health" not in effective(db, scopes, body.scope_id)["acceptance_categories"]:
                    raise WebUIError("WEBUI_IAM_FORBIDDEN", "作業ポリシーで正常性 WARN／FAIL の受入が許可されていません。", 403)
                if not permits(db, project, roles_for(scopes, grants, body.scope_id), "accept_health_fail"):
                    failure("対象 Fabric の「FAIL 時の受け入れ」権限が必要です。", 403)
                password = getattr(body, "before_fail_password", "")
                if hasattr(password, "get_secret_value"):
                    password = password.get_secret_value()
                verified = self.store.authenticate(db, actor["username"], password, "overlay-before")
                self.store.audit(db, actor["user_id"], "overlay.before-fail.reauthenticate", "success" if verified else "rejected", body.scope_id)
            if not verified:
                failure("FAIL 受入の本人確認ができません。ログインパスワードを入力してください。", 401)
            from .large_files import MAX_MANIFEST
            from .offline_analysis import checked_bytes
            snapshot_path = before['operation'] + '/health/before/snapshot.json'
            entry = seed[snapshot_path]
            snapshot = json.loads(checked_bytes(entry.path, entry.sha256, MAX_MANIFEST))
            from ..overlay_before_eligibility import incomplete_observations
            import yaml
            def pinned_policy(name):
                item = seed.get(before['operation'] + '/health/' + name)
                return yaml.safe_load(checked_bytes(item.path, item.sha256, MAX_MANIFEST)) if item else None
            incomplete, _ = incomplete_observations(
                snapshot, pinned_policy('resolved-roles.yaml'), pinned_policy('resolved-profiles.yaml'))
            if incomplete:
                raise WebUIError('WEBUI_OVERLAY_BEFORE_INELIGIBLE',
                    'FAIL の確認だけでは観測対象の収集・解析不完全を受け入れられません。'
                    + ' / '.join(incomplete[:8])
                    + '。Checklist の根拠を確認し、機器の role/function・対応 profile を確認して必要な観測対象を再収集してください。', 409)
        if source.get("fabric_groups"):
            failure("単一 Fabric の before を選択してください。")
        if source.get("cli_import"):
            failure(
                "CLI 取込 before の計画接続は未対応です。Web で取得した before を選択してください。"
            )
        candidate_id = getattr(body, "desired_candidate_id", None)
        if candidate_id:
            if body.change_set or body.preparation_job or body.allocation_id or group_selection:
                failure("希望状態の候補と別の入力・準備計画・予約を混在させないでください。", 422)
            from .desired_state import DesiredAPI
            from .reference_access import authorized
            from ..desired_store import DesiredStore
            fid = next(key for (kind, key), val in bindings.items() if kind == "fabric" and val == body.scope_id)
            with authorized(self.jobs, token) as auth:
                _, registered, _ = DesiredAPI(self.inventory, self.jobs).context(auth, token, project, fid, body.scope_id, write=True)
                candidate = DesiredStore(registered, fid).candidate(candidate_id)
            document = candidate["document"]
            targets = sorted({host for c in candidate["changes"] for side in ("before", "after")
                              for host in (c[side] or {}).get("targets", {}).get("devices", {})})
        else:
            document = load_text(body.change_set)
            validate_document(document, kind="OverlayChangeSet")
            if (document["metadata"]["source"] != "declared"
                    or document["metadata"]["change_id"] != before["change_id"]):
                failure("ChangeSet は選択した before の change ID と declared を指定してください。")
            if "device_groups_ref" in document["spec"]:
                failure("Web の計画では inline device_groups を使用してください。外部ファイル参照は未対応です。")
            targets = sorted(resolve_changeset(document, require_bgp_address_families=False))
        route_work = None
        forwarding_request = getattr(body, "forwarding_request", None)
        forwarding_confirmation = getattr(body, "forwarding_confirmation", None)
        forwarding_hash = None
        lab_probe = None
        has_leaks = candidate_id and any(c["kind"] == "route_leaks" for c in candidate["changes"])
        if has_leaks:
            if forwarding_request is None:
                failure("ルートリークの FIB 確認用 IP・変更後の転送条件を確認してください。", 422)
            validate_document(forwarding_request, kind="RouteLeakForwardingRequest")
            from .direct_changes import reservation
            from .device_access import reference
            from .change_reservations import ChangeReservations
            from ..runtime_locks import LockRoot
            from ..runtime_reservations import Reservations
            from ..desired_route_work import PlanningFence
            with self.store.transaction() as db:
                actor = self.jobs.access(db, token)
                saved = reservation(db, reference(db, actor, project))
                reservation_scope = ChangeReservations(self.inventory, self.jobs).snapshot(db, actor, project, body.scope_id)
                if saved["scope"] != body.scope_id or saved["confirmation"] != reservation_scope["confirmation"]:
                    failure("同じ Fabric の公開台帳に対応する変更予約を取得してください。", 409)
                actual = Reservations(LockRoot(saved["root"])).check(saved["capability"])
                route_work = dict(root=saved["root"], id=saved["id"], owner="web:" + actor["user_id"],
                    resources=reservation_scope["resources"],
                    started_at=datetime.fromtimestamp(actual["created_at"], timezone.utc).isoformat())
            PlanningFence.authorized_context(route_work, "/unpublished-route-plan").check()
            # Resolve again in the worker from its private, rebased Before.
            from .desired_forwarding import review as review_forwarding
            reviewed, lab_probe = review_forwarding(self, token, project, fid,
                SimpleNamespace(scope_id=body.scope_id, before_job=body.before_job,
                    candidate_id=candidate_id, forwarding_request=forwarding_request), registered, with_probe_reference=True)
            if lab_probe and not forwarding_confirmation:
                failure("ラボの通信試験条件を画面で確認してください。", 409)
            if forwarding_confirmation is not None and reviewed["confirmation"] != forwarding_confirmation:
                failure("Before・候補・FIB 確認条件が変わりました。再度 FIB 条件を確認してください。", 409)
            forwarding_hash = reviewed["forwarding_verification"]["hash"]
        elif forwarding_request is not None or forwarding_confirmation is not None:
            failure("FIB 確認条件はルートリーク候補で指定してください。", 422)
        preparation_baseline = None
        if getattr(body, "preparation_job", None):
            from .overlay_workspace import requires_new_before
            with self.store.transaction() as db:
                if requires_new_before(db, body.preparation_job, body.before_job):
                    failure("Before の再実行が必要です。以前の収集結果は再計画に利用できません。", 409)
            from .overlay_replan import load
            from ..overlay_preparation_baseline import require_fresh_before
            from ..operation import OperationStateError
            preparation_baseline, allocation_id = load(self, token, project, body.scope_id, body.preparation_job)
            if document["spec"] != preparation_baseline["desired"]["spec"] or body.allocation_id != allocation_id:
                failure("引き継いだ入力・対象・予約が変更されています。準備計画から作成し直してください。", 409)
            snapshot_entry = seed[before["operation"] + "/health/before/snapshot.json"]
            from .offline_analysis import checked_bytes
            from .large_files import MAX_MANIFEST
            snapshot = json.loads(checked_bytes(snapshot_entry.path, snapshot_entry.sha256, MAX_MANIFEST))
            try:
                require_fresh_before(preparation_baseline, snapshot, targets)
            except OperationStateError as exc:
                failure(str(exc), 409)
        if not targets or not set(targets) <= set(before["hosts"]):
            failure("設定対象を含む before を選択してください。")
        if "nxos-overlay" not in before["profiles"]:
            failure("nxos-overlay を含む before が必要です。")
        route_only = bool(has_leaks and all(c["kind"] == "route_leaks" for c in candidate["changes"]))
        reply = super().prepare(
            token, project, SimpleNamespace(scope_id=body.scope_id, hostnames=targets, route_only=route_only)
        )
        path = self.root / (reply["confirmation"] + ".json")
        fixed = read_confirmation(path)
        payload = fixed["payload"]
        if source.get("lab_runtime"):
            payload["before_lab_runtime"] = source["lab_runtime"]
        src_enrollment = None
        from .lab_enrollment import eligible
        if candidate_id and not has_leaks and eligible(fid):
            src_enrollment = _src_enrollment(self.store.path, before["change_id"], project, fid, candidate)
        payload.update(
            desired_candidate_id=candidate_id,
            **({"prohibit_save": True} if getattr(body, "prohibit_save", False) else {}),
            **(dict(src_profile=src_enrollment, src_accounts=str(self.store.path)) if src_enrollment else {}),
            route_planning_work=route_work,
            route_only=route_only,
            forwarding_request=forwarding_request,
            **(dict(forwarding_hash=forwarding_hash) if forwarding_hash else {}),
            **(dict(lab_probe=lab_probe, lab_candidate_hash=reviewed["candidate_hash"],
                     communication_plan=reviewed["forwarding_verification"]["communication_plan"]) if lab_probe else {}),
            desired_allocation_id=candidate.get("allocation_id") if candidate_id else None,
            **(dict(observation_evidence=reviewed["observation_sha256"],
                    observation_accounts=str(self.store.path)) if lab_probe and "observation_scope_sha256" in lab_probe else {}),
            desired_actor=fixed["actor"] if candidate_id else None,
            group_selection=group_selection,
            preparation_baseline=preparation_baseline,
            preparation_job=getattr(body, "preparation_job", None),
            before_ref=before,
            observation_scopes=source["required_scopes"],
            desired=yml(document),
            seed_hashes={
                name: entry.sha256
                for name, entry in seed.items()
                if name.startswith("operations/")
            },
            seed_entries={
                name: dict(path=str(entry.path), sha256=entry.sha256, size=entry.size)
                for name, entry in seed.items()
            },
            scope_id=body.scope_id,
            managed_fabric_id=next(
                key
                for (kind, key), val in bindings.items()
                if kind == "fabric" and val == body.scope_id
            ),
            source_bytes=sum(entry.size for entry in seed.values()),
        )
        from ..allocation_overlay import bind_preview
        if not candidate_id:
            bind_preview(self.inventory, self.jobs, token, project, body, payload)
        elif getattr(body, "allocation_candidate", None):
            from ..vlan_allocation import VlanAllocations
            from ..vlan_placement import extension_preview
            from ..desired_allocation import allocation_document
            from ..allocation_overlay import validate_intent
            from .resource_allocation import Allocations
            raw = body.allocation_candidate
            api = VlanAllocations(payload["project_root"])
            obs = Allocations.observed(api.project.root)
            with self.store.transaction() as db:
                _, _, allowed, _ = Allocations(self.inventory,self.jobs).context(db,token,project,body.scope_id)
                roles = allowed[payload["managed_fabric_id"]]["roles"]
            if raw.get("extension_candidate"):
                checked = extension_preview(api,payload["managed_fabric_id"],candidate_id,obs,roles=roles)["candidate"]
            else:
                checked = api.preview(raw.get("request",{}),obs,selection=raw.get("selection",{}),roles=roles)["candidate"]
                validate_intent(checked,allocation_document(candidate),payload["managed_fabric_id"])
            if checked != raw:
                failure("割当候補が変わりました。番号・対象を再確認してください。",409)
            payload["allocation_candidate"] = checked
        if before.get("assessment") == "FAIL":
            payload["before_fail_ack"] = dict(reason=reason, actor=fixed["actor"], confirmed_at=datetime.fromtimestamp(self.store.clock(), timezone.utc).isoformat(),
                before=before, desired_sha256=hashlib.sha256(payload["desired"].encode()).hexdigest(), targets=targets)
        raw = encoded(fixed)
        if len(raw) > 4 * 1024**2:
            failure(
                "計画の固定入力が 4 MiB を超えています。対象を分割してください。", 413
            )
        require_capacity(
            self.store, additional_bytes=payload["source_bytes"] * 3 + 64 * 1024**2
        )
        preview_root = self.workspace_root / (reply["confirmation"] + ".workspace")
        if candidate_id:
            preview_root = managed_directory(Path(reply["confirmation"] + ".preview"), payload)
        materialize(
            preview_root,
            payload,
            lambda: require_capacity(self.store, additional_bytes=8 * 1024**2),
        )
        # This executable CLI copy is separate from the later worker attempt.
        payload["preview_workspace"] = str(preview_root)
        atomic_private(path, encoded(fixed))
        if payload.get("before_fail_ack"):
            with self.store.transaction() as db:
                self.store.audit(db, fixed["actor"], "overlay.plan.before_fail_acknowledged", "success", json.dumps(payload["before_fail_ack"], ensure_ascii=False))
        reply.update(
            group_selection=group_selection,
            before_fail_ack=payload.get("before_fail_ack"),
            change_id=before["change_id"],
            targets=targets,
            observers=before["hosts"],
            before=before,
            cli=equivalent_cli(preview_root, payload),
        )
        return reply


def managed_directory(folder, payload):
    fid = payload["managed_fabric_id"]
    if not isinstance(fid, str) or Path(fid).name != fid or fid in {".", ".."}:
        failure("Fabric の保存先を確認してください。")
    target = (
        Path(payload["project_root"])
        / "fabrics"
        / fid
        / "operations/managed"
        / folder.name
    )
    if any(p.is_symlink() for p in [target, *target.parents]):
        failure("Operation の保存先に symlink は使用できません。")
    fabric = Path(payload["project_root"]) / "fabrics" / fid
    if not fabric.is_dir():
        failure("公開済み Fabric の作業 directory がありません。")
    # Published inventory directories may intentionally be readable by CLI
    # users. Protect the secret working subtree, not those existing parents.
    (fabric / "operations").mkdir(mode=0o700, exist_ok=True)
    private_directory(target.parent)
    private_directory(target)
    return target


def publish_snapshot(folder, working, workspace, check):
    """Freeze evidence under the same lock used by every CLI lifecycle command."""
    poll = bulk_file_checkpoint(check)
    with OperationLock(workspace, "web-plan-publish"):
        for source in sorted(working.rglob("*")):
            relative = source.relative_to(working)
            if (
                "private-inputs" in relative.parts
                or source.is_symlink()
                or not source.is_file()
            ):
                continue
            if source.name.endswith(".lock") or source.name == ".lock":
                continue
            poll()
            target = folder / relative
            for parent in reversed(target.parents):
                if parent == folder or folder in parent.parents:
                    private_directory(parent)
            with opened(source) as stream:
                size = __import__("os").fstat(stream.fileno()).st_size
                digest = digest_file(stream, poll)
            FileSource(source, digest, size).copy(target, check=poll)


def _execute(folder, payload, check):
    if payload.get("preparation_input"):
        from .overlay_reference import execute as prepare_execute
        return prepare_execute(folder, payload, check)
    from ..cli import build_parser, build_overlay_change_plan

    if (
        ProjectCollections(payload["project_root"]).state["current"]
        != payload["state"]["current"]
    ):
        failure("台帳が変わりました。before と設定対象を再確認してください。")
    working = managed_directory(folder, payload)
    materialize(working, payload, bulk_file_checkpoint(check))
    check()
    workspace = open_operation_workspace(
        working / "operations", payload["before_ref"]["change_id"]
    )
    from ..allocation_overlay import bind_worker
    if not payload.get("desired_candidate_id"):
        bind_worker(payload, workspace)
    operation_ref = dict(
        root=str(working / "operations"),
        change_id=workspace.change_id,
        fabric_id=payload["managed_fabric_id"],
    )
    check()
    from ..overlay_conflict import OverlayConflictError
    from ..overlay_render import OverlayRenderError
    from ..capability import CapabilityError

    plan_args = build_parser().parse_args(arguments(working, payload))
    if payload.get("before_fail_ack"):
        plan_args.before_fail_actor = payload["before_fail_ack"]["actor"]
        plan_args.before_fail_confirmed_at = payload["before_fail_ack"]["confirmed_at"]
    try:
        if payload.get("desired_candidate_id"):
            from ..desired_operation import build_plan
            from ..desired_store import DesiredStore
            from ..desired_route_work import PlanningFence
            route_fence = PlanningFence.authorized_context(payload["route_planning_work"], workspace.operation_root) if payload.get("route_planning_work") else None
            from .lab_route_probe import runner
            store = DesiredStore(payload["project_root"], payload["managed_fabric_id"])
            def checkpoint():
                check()
                if route_fence:
                    route_fence.check()
            with OperationLock(workspace, "web-desired-plan") as lock, runner(
                payload.get("lab_probe"), store.project, store.fabric, payload["desired_candidate_id"],
                payload.get("lab_candidate_hash"),
                payload.get("communication_plan"), checkpoint
            ) as probe:
                if payload.get("observation_evidence"):
                    from .lab_route_observation import record_before
                    record_before(payload, store, workspace, route_fence)
                result = build_plan(store,
                    payload["desired_candidate_id"], workspace, inventory_path=plan_args.hosts,
                    lock=lock, actor=payload["desired_actor"], reason="Web の希望状態変更計画",
                    acknowledge_before_fail=bool(payload.get("before_fail_ack")),
                    before_fail_reason=payload.get("before_fail_ack", {}).get("reason", ""),
                    prohibit_save=plan_args.prohibit_save,
                    forwarding_request=payload.get("forwarding_request"), planning_fence=route_fence,
                    expected_forwarding_hash=payload.get("forwarding_hash"),
                    communication_plan=payload.get("communication_plan"), endpoint_probe=probe,
                    src_enrollment=(payload["src_profile"], Path(payload["src_accounts"])) if "src_profile" in payload else None)
            result.update(execution_plan=result["plan"], execution_path=workspace.operation_root / "plan/execution-plan.json")
        else:
            result = build_overlay_change_plan(plan_args)
    except OverlayConflictError as exc:
        report = Path(exc.report_path).with_suffix(".json")
        check()
        publish_snapshot(folder, working, workspace, check)
        check()
        return publish(
            folder,
            payload,
            check,
            report.relative_to(working).as_posix(),
            "",
            dict(
                overlay_plan=dict(
                    change_id=payload["before_ref"]["change_id"],
                    status="CONFLICT",
                    operation=operation_ref,
                )
            ),
        )
    except (OverlayRenderError, CapabilityError) as exc:
        failure(
            "計画を作成できません。before の Config・対象・Capability を確認してください。 ["
            + getattr(exc, "code", "OVERLAY_PLAN_INVALID")
            + "]"
        )
    check()
    publish_snapshot(folder, working, workspace, check)
    check()
    from ..operation_content import retain

    retain(
        root=operation_ref["root"],
        change_id=workspace.change_id,
        reference="web-plan-" + folder.name,
    )
    relative = result["execution_path"].relative_to(working).as_posix()
    # Keep the reviewed plan immutable. Equivalent CLI creates its own copy.
    return publish(
        folder,
        payload,
        check,
        relative,
        equivalent_cli(working, payload),
        dict(
            overlay_plan=dict(
                change_id=payload["before_ref"]["change_id"],
                operation=operation_ref,
                capability=result["execution_plan"]["capability_level"],
                warnings=result["execution_plan"].get("warnings", []),
                before=payload["before_ref"],
                targets=[r["hostname"] for r in payload["rows"]],
            )
        ),
    )


def execute(folder, payload, check):
    from ..resource_allocation import AllocationError
    from ..desired_state import DesiredError
    try:
        result = _execute(folder, payload, check)
        check()
        return result
    except (AllocationError, DesiredError) as exc:
        raise WebUIError(exc.code, str(exc), 409) from exc
