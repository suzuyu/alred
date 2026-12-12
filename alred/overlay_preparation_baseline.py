"""Portable preparation inputs and before-based replan comparison, shared by CLI/Web."""

from copy import deepcopy
from datetime import datetime
import difflib
import json
from pathlib import Path

from .operation import OperationStateError, atomic_write_bytes
from .overlay_render import resolve_changeset
from .schema import canonical_sha256, validate_document

MAX_BYTES = 3 * 1024**2


def encoded(value):
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode()


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError()
        return parsed
    except (ValueError, TypeError, AttributeError) as exc:
        raise OperationStateError(
            "準備計画と before の取得日時を確認してください。"
        ) from exc


def make(desired, rendered, created_at):
    value = dict(
        schema_version=1,
        kind="OverlayPreparationBaseline",
        created_at=created_at,
        desired=deepcopy(desired),
        devices={
            host: dict(forward=item.forward_config, rollback=item.rollback_config)
            for host, item in rendered.items()
        },
    )
    value["content_sha256"] = canonical_sha256(value)
    validate(value)
    return value


def validate(value):
    if not isinstance(value, dict) or set(value) != {
        "schema_version",
        "kind",
        "created_at",
        "desired",
        "devices",
        "content_sha256",
    }:
        raise OperationStateError("準備計画の比較基準の形式が不正です。")
    if (
        type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or value["kind"] != "OverlayPreparationBaseline"
    ):
        raise OperationStateError("準備計画の比較基準の version が未対応です。")
    if value["content_sha256"] != canonical_sha256(
        {k: v for k, v in value.items() if k != "content_sha256"}
    ):
        raise OperationStateError("準備計画の比較基準の hash が一致しません。")
    if len(encoded(value)) > MAX_BYTES:
        raise OperationStateError("準備計画の比較基準は 3 MiB 以下にしてください。")
    timestamp(value["created_at"])
    validate_document(value["desired"], kind="OverlayChangeSet")
    devices = value["devices"]
    if (
        not isinstance(devices, dict)
        or not devices
        or set(devices)
        != set(resolve_changeset(value["desired"], require_bgp_address_families=False))
    ):
        raise OperationStateError("準備計画の入力と対象が一致しません。")
    for config in devices.values():
        if (
            not isinstance(config, dict)
            or set(config) != {"forward", "rollback"}
            or any(not isinstance(v, str) or len(v) > 1024**2 for v in config.values())
        ):
            raise OperationStateError("準備計画の Config の形式を確認してください。")
    return value


def read(path):
    path = Path(path)
    if (
        any(p.is_symlink() for p in [path, *path.parents])
        or not path.is_file()
        or path.stat().st_size > MAX_BYTES
    ):
        raise OperationStateError(
            "準備計画の比較基準の保存先・容量を確認してください。"
        )
    try:
        return validate(json.loads(path.read_bytes()))
    except (ValueError, UnicodeError) as exc:
        raise OperationStateError("準備計画の比較基準を読み取れません。") from exc


def require_fresh_before(baseline, before, targets):
    prepared = timestamp(baseline["created_at"])
    for host in targets:
        source = (
            before["hosts"].get(host, {}).get("sources", {}).get("running_config", {})
        )
        if timestamp(source.get("collected_at", before.get("created_at"))) <= prepared:
            raise OperationStateError(
                "準備計画の作成後に before を新規収集してください。古い before は再計画に使用できません。"
            )


def comparison(baseline, desired, rendered):
    def commands(text, change_id):
        lines = text.splitlines(True)
        if (
            len(lines) > 1
            and lines[0].rstrip()
            in {
                "! alred generated overlay configuration",
                "! alred generated scoped rollback configuration",
            }
            and lines[1].rstrip() == "! change-id: " + change_id
        ):
            del lines[1]
        return "".join(lines)

    def diff(old, new, label):
        return "".join(
            difflib.unified_diff(
                old.splitlines(True),
                new.splitlines(True),
                fromfile="準備計画/" + label,
                tofile="実行用計画/" + label,
            )
        )

    rows = []
    for host in sorted(set(baseline["devices"]) | set(rendered)):
        old, new = baseline["devices"].get(host, {}), rendered.get(host)
        old_id = baseline["desired"]["metadata"]["change_id"]
        new_id = desired["metadata"]["change_id"]
        forward = diff(
            commands(old.get("forward", ""), old_id),
            commands(new.forward_config if new else "", new_id),
            host,
        )
        rollback = diff(
            commands(old.get("rollback", ""), old_id),
            commands(new.rollback_config if new else "", new_id),
            host,
        )
        rows.append(
            dict(
                hostname=host,
                changed=bool(forward or rollback),
                forward_diff=forward,
                rollback_diff=rollback,
            )
        )
    return dict(
        schema_version=1,
        kind="OverlayPreparationComparison",
        baseline_sha256=baseline["content_sha256"],
        prepared_at=baseline["created_at"],
        source_change_id=baseline["desired"]["metadata"]["change_id"],
        change_id=desired["metadata"]["change_id"],
        devices=rows,
        comparison_ignores=["generated_change_id_comment"],
        input_diff=diff(
            encoded(baseline["desired"]["spec"]).decode(),
            encoded(desired["spec"]).decode(),
            "ChangeSet",
        ),
        fresh_before_required=True,
    )


def publish(root, baseline, desired, rendered):
    report = comparison(baseline, desired, rendered)
    if len(encoded(report)) > MAX_BYTES:
        raise OperationStateError(
            "準備計画との差分が 3 MiB を超えています。対象を分割してください。"
        )
    artifacts = {}
    for key, name, value in (
        ("preparation_baseline", "preparation-baseline.json", baseline),
        ("preparation_comparison", "preparation-comparison.json", report),
    ):
        path = Path(root) / "plan" / name
        atomic_write_bytes(root, path, encoded(value))
        artifacts[key] = str(path)
    return artifacts
