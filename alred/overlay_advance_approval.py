"""Portable intent approval, distinct from permission to execute a device change."""

from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
import secrets

from .approval import ApprovalError, build_approval_summary, _create_approval_record
from .overlay_preparation_baseline import read, validate, timestamp
from .schema import canonical_sha256
from .approval_deadline import MAX_HOURS


def summary(baseline):
    validate(baseline)
    if len(baseline["devices"]) > 50:
        raise ApprovalError("事前承認の対象は 50 台以下にしてください。")
    return dict(
        change_id=baseline["desired"]["metadata"]["change_id"],
        baseline_sha256=baseline["content_sha256"],
        targets=sorted(baseline["devices"]),
        constraints=dict(
            max_devices=50, save_on_success=True, rollback_policy="manual"
        ),
    )


def create(baseline, *, approver, hours=None, now, expires_at=None):
    from .approval_deadline import deadline
    try:
        end = deadline(now, hours=hours, expires_at=expires_at)
    except ValueError as exc:
        raise ApprovalError(str(exc)) from exc
    value = dict(
        schema_version=2 if expires_at is not None or end - now > timedelta(hours=24) else 1,
        kind="OverlayAdvanceApproval",
        approval_id="PRE-" + secrets.token_hex(16),
        summary=summary(baseline),
        approver=deepcopy(approver),
        approved_at=now.isoformat(),
        expires_at=end.isoformat(),
    )
    value["content_sha256"] = canonical_sha256(value)
    return value


def check(record, baseline, now):
    if (
        not isinstance(record, dict)
        or set(record)
        != {
            "schema_version",
            "kind",
            "approval_id",
            "summary",
            "approver",
            "approved_at",
            "expires_at",
            "content_sha256",
        }
        or record.get("schema_version") not in (1, 2)
        or record.get("kind") != "OverlayAdvanceApproval"
    ):
        raise ApprovalError("事前承認の形式を確認してください。")
    if record["content_sha256"] != canonical_sha256(
        {k: v for k, v in record.items() if k != "content_sha256"}
    ):
        raise ApprovalError("事前承認の hash が一致しません。")
    if record["summary"] != summary(baseline):
        raise ApprovalError(
            "事前承認の対象・入力・Config が変更されています。再承認してください。"
        )
    start, end = timestamp(record["approved_at"]), timestamp(record["expires_at"])
    if not timestamp(baseline["created_at"]) <= start <= now < end or not timedelta(
        0
    ) < end - start <= timedelta(hours=24 if record["schema_version"] == 1 else MAX_HOURS):
        raise ApprovalError(
            "事前承認の期限切れ、または日時が不正です。再承認してください。"
        )
    return record


def verify(workspace, record, *, now, allow_unverified=False):
    """Recompute the comparison from actual plan files; never trust a changed flag."""
    from types import SimpleNamespace
    from .overlay_preparation_baseline import comparison, require_fresh_before
    import yaml

    root = workspace.operation_root
    baseline = read(root / "plan/preparation-baseline.json")
    check(record, baseline, now)
    current = build_approval_summary(
        workspace,
        plan_path=root / "plan/execution-plan.json",
        rollback_plan_path=root / "plan/rollback-plan.json",
    )
    if current.get("capability_warning") and not allow_unverified:
        raise ApprovalError("未検証の機種・OS があります。作業前チェックの承認欄で確認チェックを選び、再承認してください。")
    if current["constraints"] != record["summary"]["constraints"]:
        raise ApprovalError(
            "保存・復旧方針が事前承認と異なります。再承認してください。"
        )
    plan = json.loads((root / "plan/execution-plan.json").read_bytes())
    # Renderer paths are operation-relative and pinned in its manifest.
    manifest = json.loads(Path(plan["artifacts"]["render_manifest"]).read_bytes())
    rollback_plan = json.loads((root / "plan/rollback-plan.json").read_bytes())
    if set(plan["devices"]) != set(manifest["devices"]) or set(
        rollback_plan["devices"]
    ) != set(manifest["devices"]):
        raise ApprovalError("投入・復旧計画の対象が一致しません。")
    desired = yaml.safe_load(Path(plan["artifacts"]["change_set"]).read_text())
    rendered = {}
    for host, item in manifest["devices"].items():
        configs = {}
        for field, name in [
            ("forward_config", "forward_config"),
            ("rollback_config", "rollback_config"),
        ]:
            owner = plan if field == "forward_config" else rollback_plan
            if owner["devices"][host].get(field) != item[field]:
                raise ApprovalError(
                    "投入・復旧計画と生成 Config の参照が一致しません。"
                )
            if not item[field]:
                configs[name] = ""
                continue
            path = root / item[field]
            if any(
                p.is_symlink() for p in [path, *path.parents]
            ) or not path.resolve().is_relative_to(root.resolve()):
                raise ApprovalError("生成 Config の参照先が不正です。")
            raw = path.read_bytes()
            import hashlib

            digest = "sha256:" + hashlib.sha256(raw).hexdigest()
            hash_field = field.replace("_config", "_sha256")
            if (
                item[hash_field] != digest
                or owner["devices"][host].get(hash_field) != digest
            ):
                raise ApprovalError("投入・復旧 Config の hash が一致しません。")
            configs[name] = raw.decode("utf-8")
        rendered[host] = SimpleNamespace(**configs)
    result = comparison(baseline, desired, rendered)
    if result["input_diff"] or any(row["changed"] for row in result["devices"]):
        raise ApprovalError(
            "事前承認から入力・対象・投入／復旧 Config が変わりました。差分を確認して再承認してください。"
        )
    snapshot = json.loads((root / "health/before/snapshot.json").read_bytes())
    fresh = deepcopy(baseline)
    fresh["created_at"] = record["approved_at"]
    require_fresh_before(fresh, snapshot, record["summary"]["targets"])
    for host in record["summary"]["targets"]:
        source = snapshot["hosts"][host]["sources"]["running_config"]
        if timestamp(source.get("collected_at", snapshot["created_at"])) > now:
            raise ApprovalError("未来日時の before は使用できません。")
    return current, result


def authorize(workspace, record, *, lock, now, warning_acceptance=None):
    """Create a new execution authorization linked to a still-valid human approval."""
    lock.assert_held()
    current, comparison = verify(workspace, record, now=now, allow_unverified=warning_acceptance is not None)
    proof = dict(
        advance_approval=record,
        comparison_sha256=canonical_sha256(comparison),
        verified_at=now.isoformat(),
        artifacts=current["artifacts"],
    )
    if warning_acceptance is not None:
        if not current.get("capability_warning") or warning_acceptance["execution_plan"] != current["artifacts"]["execution_plan"] or warning_acceptance["approval_id"] != record["approval_id"]:
            raise ApprovalError("警告受入の計画・元承認が一致しません。")
        proof["warning_acceptance"] = warning_acceptance
    # No lifetime extension, and no impersonation of a new human confirmation.
    return _create_approval_record(
        workspace,
        current,
        lock=lock,
        confirm=lambda _: True,
        approval_method="preparation_verified",
        approver=record["approver"],
        now=now,
        expires_at=timestamp(record["expires_at"]),
        preparation_verification=proof,
        acknowledge_unverified=warning_acceptance is not None,
    )
