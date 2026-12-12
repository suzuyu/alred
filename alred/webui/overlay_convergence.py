"""Fixed contiguous ranges of saved Overlay diagnostics; no device access."""

from datetime import datetime
import json
from pathlib import Path
import shlex
from types import SimpleNamespace

from ..collection_catalog import encoded, sha
from ..project import load_text
from ..schema import validate_document
from .artifact_sources import path_for
from .artifact_views import resolve, verified
from .collection_exports import CollectionExports, failure, read_confirmation
from .config import atomic_private, private_directory, WebUIError
from .offline_analysis import checked_bytes, publish


def series_key(payload):
    source = payload.get("overlay_source", {})
    return (
        source.get("change_id"),
        source.get("entries", {}).get("before", {}).get("sha256"),
    )


def validate_series(records):
    """Do not let re-evaluations or changed conditions create apparent stability."""
    if not records or len(records) > 100:
        failure("収束確認は連続する 1～100 件を指定してください。", 422)
    first = records[0]
    observed, previous = set(), None
    for item in records:
        if item["condition"] != first["condition"]:
            failure(
                "系列内で before・対象・profile・期待値が変わっています。条件が同じ連続範囲を選択してください。"
            )
        if item["observation"] in observed:
            failure(
                "同じ取得データの再評価が含まれます。再評価回数を収束回数として数えることはできません。"
            )
        observed.add(item["observation"])
        try:
            at = datetime.fromisoformat(item["observed_at"])
            if at.utcoffset() is None:
                raise ValueError("timezone required")
        except (ValueError, TypeError):
            failure("観測日時を確認できません。日時付き Snapshot を使用してください。")
        if previous is not None and at <= previous:
            failure(
                "観測日時が重複または逆転しています。古い順の連続範囲を選択してください。"
            )
        previous = at


class OverlayConvergence(CollectionExports):
    kind = "overlay-diagnostics"
    permission = "secret_read"
    audit_prefix = "overlay.convergence"

    def plan(self, service, rows, body):
        return dict(snapshot=dict(entries=[]), rows=rows, excluded=[])

    def rows(self, token, project):
        with self.store.transaction() as db:
            self.jobs.access(db, token)
            rows = db.execute(
                "SELECT rowid AS sequence, * FROM jobs WHERE project=? AND json_extract(payload, '$.kind')='overlay-diagnostics' AND json_extract(payload, '$.overlay_source') IS NOT NULL ORDER BY rowid LIMIT 10001",
                (project,),
            ).fetchall()
        if len(rows) > 10000:
            failure(
                "診断系列が 10,000 件を超えています。保存管理で範囲を整理してください。",
                413,
            )
        return [(row, json.loads(row["payload"])) for row in rows]

    def candidates(self, token, project, scope):
        visible = self.inventory.read(token, project, scope)
        hosts = {r["hostname"] for r in visible["rows"]}
        items = []
        for row, payload in self.rows(token, project):
            if (
                row["state"] != "succeeded"
                or not {r["hostname"] for r in payload["rows"]} <= hosts
            ):
                continue
            try:
                with self.store.transaction() as db:
                    self.jobs.access(db, token, row["id"])
            except WebUIError as exc:
                if exc.status in {403, 404}:
                    continue
                raise
            items.append(
                dict(
                    id=row["id"],
                    change_id=series_key(payload)[0],
                    created_at=row["created"],
                    assessment=json.loads(row["result"])["assessment"],
                )
            )
        return dict(items=items[-1000:])

    def read(self, token, row, payload):
        _, result, manifest, entry, path = resolve(self.jobs, token, row["id"])
        folder = self.jobs.folder(row["id"], payload)

        def document(e):
            with verified(
                self.jobs, token, row["id"], path_for(folder, e), e
            ) as stream:
                if e["size"] > 64 * 1024**2:
                    failure("収束確認の入力が 64 MiB を超えています。", 413)
                return stream.read(64 * 1024**2 + 1)

        result_doc = json.loads(document(entry))
        validate_document(result_doc, kind="OverlayHealthResult")
        after_entry = next(
            (f for f in manifest["files"] if f["path"] == "inputs/after.json"), None
        )
        expected_entries = [
            f
            for f in manifest["files"]
            if f["path"] == "inputs/expected.yaml"
            or f["path"].endswith("/overlay/discovered-changes.yaml")
        ]
        if after_entry is None or len(expected_entries) != 1:
            failure("取得データ・期待値を一意に確認できない診断が含まれます。")
        after = json.loads(document(after_entry))
        expected = load_text(document(expected_entries[0]).decode())
        validate_document(after, kind="HealthSnapshot", allow_unknown_fields=True)
        validate_document(expected, kind="OverlayChangeSet")
        if (
            result_doc["change_id"] != after["change_id"]
            or after["change_id"] != series_key(payload)[0]
        ):
            failure("診断結果と入力の変更 ID が一致しません。")
        condition = dict(
            before=series_key(payload)[1],
            change_id=after["change_id"],
            profile=after["profile_sha256"],
            hosts=sorted(after["hosts"]),
            source=expected["metadata"]["source"],
            expected=expected["spec"],
        )
        return dict(
            job=row["id"],
            folder=str(folder),
            entry=entry,
            manifest_sha256=result["artifacts_sha256"],
            observation=after_entry["sha256"],
            observed_at=after.get("created_at"),
            condition=sha(encoded(condition)),
            assessment=result_doc["result"],
        )

    def prepare(self, token, project, body):
        self.inventory.read(token, project, body.scope_id)
        rows = self.rows(token, project)
        positions = {row["id"]: index for index, (row, _) in enumerate(rows)}
        if body.start_job not in positions or body.end_job not in positions:
            failure("指定した診断結果を確認できません。", 404)
        start, end = positions[body.start_job], positions[body.end_job]
        if start > end:
            failure("開始と終了は古い順に選択してください。", 422)
        anchor = rows[start][1]
        if series_key(anchor) != series_key(rows[end][1]):
            failure("同じ変更 ID と before の系列を選択してください。")
        records, scopes = [], []
        for row, payload in rows[start : end + 1]:
            if series_key(payload) != series_key(anchor):
                continue
            if row["state"] != "succeeded":
                failure(
                    "系列内に未完了・失敗した診断があります。試行を飛ばして収束判定できません。"
                )
            if len(records) >= 100:
                failure("連続範囲は 100 件以内にしてください。", 413)
            records.append(self.read(token, row, payload))
            scopes.extend(payload["required_scopes"])
        validate_series(records)
        reply = super().prepare(
            token,
            project,
            SimpleNamespace(
                scope_id=body.scope_id,
                hostnames=[r["hostname"] for r in anchor["rows"]],
            ),
        )
        path = self.root / (reply["confirmation"] + ".json")
        fixed = read_confirmation(path)
        payload = fixed["payload"]
        if any(
            p["state"]["current"] != payload["state"]["current"]
            for r, p in rows[start : end + 1]
            if series_key(p) == series_key(anchor)
        ):
            failure("現在の公開台帳と診断時の台帳が一致しません。")
        payload.update(
            convergence=dict(
                records=records,
                consecutive=body.consecutive_passes,
                change_id=series_key(anchor)[0],
            ),
            source_bytes=sum(r["entry"]["size"] for r in records),
        )
        payload["required_scopes"].extend(scopes)
        fixed_bytes = encoded(fixed)
        if len(fixed_bytes) > 4 * 1024**2 or payload["source_bytes"] > 128 * 1024**2:
            path.unlink(missing_ok=True)
            path.with_suffix(".plan").unlink(missing_ok=True)
            failure(
                "収束確認の固定入力上限を超えています。対象範囲を短くしてください。",
                413,
            )
        from .audit_usage import require_capacity

        require_capacity(
            self.store, additional_bytes=payload["source_bytes"] * 3 + 1024**2
        )
        atomic_private(path, fixed_bytes)
        words = [
            "alred",
            "overlay-check",
            "converge",
            "--consecutive-passes",
            str(body.consecutive_passes),
        ]
        for record in records:
            words += [
                "--result",
                str(path_for(Path(record["folder"]), record["entry"])),
            ]
        words += [
            "--output",
            "overlay-convergence-" + reply["confirmation"][:12] + ".json",
        ]
        reply["cli"] = (
            "cd " + shlex.quote(payload["project_root"]) + " &&\n" + shlex.join(words)
        )
        reply.update(
            attempts=[
                {k: r[k] for k in ("job", "observed_at", "assessment")} for r in records
            ],
            consecutive_passes=body.consecutive_passes,
        )
        return reply


def execute(folder, payload, check):
    from ..cli import build_parser
    from ..project_collections import ProjectCollections

    if (
        ProjectCollections(payload["project_root"]).state["current"]
        != payload["state"]["current"]
    ):
        failure("公開台帳が変更されています。収束確認をやり直してください。")
    series = payload["convergence"]
    validate_series(series["records"])
    inputs = Path(folder) / "inputs"
    private_directory(inputs)
    atomic_private(
        inputs / "series.json",
        encoded(
            [
                {
                    "job": item["job"],
                    "observed_at": item["observed_at"],
                    "snapshot_sha256": item["observation"],
                    "condition_sha256": item["condition"],
                    "result_sha256": item["entry"]["sha256"],
                }
                for item in series["records"]
            ]
        ),
    )
    paths = []
    for index, item in enumerate(series["records"], 1):
        check()
        root = Path(item["folder"])
        manifest = json.loads(
            checked_bytes(
                root / "artifacts.json", item["manifest_sha256"], 64 * 1024**2
            )
        )
        if item["entry"] not in manifest["files"]:
            failure("固定した判定と Manifest が一致しません。")
        raw = checked_bytes(
            path_for(root, item["entry"]), item["entry"]["sha256"], 64 * 1024**2
        )
        target = inputs / f"{index:04d}.json"
        atomic_private(target, raw)
        paths.append(str(target))
    output = Path(folder) / "report/convergence.json"
    private_directory(output.parent)
    words = [
        "overlay-check",
        "converge",
        "--output",
        str(output),
        "--consecutive-passes",
        str(series["consecutive"]),
    ]
    for path in paths:
        words += ["--result", path]
    args = build_parser().parse_args(words)
    check()
    args.func(args)
    check()
    result = json.loads(output.read_bytes())
    cli_words = list(words)
    cli_words[cli_words.index("--output") + 1] = str(
        Path(folder) / "convergence-cli.json"
    )
    return publish(
        folder,
        payload,
        check,
        output.relative_to(folder).as_posix(),
        "cd " + shlex.quote(str(folder)) + " &&\n" + shlex.join(["alred", *cli_words]),
        dict(
            assessment=result["attempts"][-1]["result"],
            counts={},
            convergence=dict(
                observations=[r["observed_at"] for r in series["records"]],
                reached=result["converged"],
                trailing=result["attempts"][-1]["consecutive_passes"],
            ),
        ),
    )
