"""Offline location Config plans pinned to an authorized topology generation."""

from copy import deepcopy
import json
import shlex
import shutil
from types import SimpleNamespace

from .collection_exports import CollectionExports, read_confirmation, failure
from .config import atomic_private, private_directory
from .offline_analysis import publish
from ..collection_catalog import encoded
from ..location_plan import parse_csv
from ..location_codec import fields
from ..physical_inventory import FIELD_COLUMNS
from ..project_collections import ProjectCollections


class LocationPlans(CollectionExports):
    kind = "location-plan"
    permission = "secret_read"
    audit_prefix = "location.plan"

    def plan(self, service, rows, body):
        if (
            rows != self.baseline["rows"]
            or service.state["current"] != self.baseline["state"]["current"]
        ):
            failure("設置リストの範囲・台帳版が変更されています。再生成してください。")
        return deepcopy(self.baseline["plan"])

    def prepare(self, token, project, body):
        with self.store.transaction() as db:
            actor, row = self.jobs.access(db, token, body.baseline_job)
            from .reference_access import CURRENT
            row = CURRENT.get().remember(row)
        self.baseline = json.loads(row["payload"])
        if (row["state"] != "succeeded" or self.baseline.get("kind") != "topology-generate"
            or row["project"] != project):
            failure("同じ Project の成功した設置リスト世代を選択してください。")
        if "package" in self.baseline["plan"]:
            failure("Package を根拠にした location Config 計画は未対応です。最新の保存済み機器データから生成してください。", 422)
        rows = parse_csv(body.locations_csv.encode())
        identities = {v: k for k, v in self.baseline["plan"]["display_names"].items()}
        seen = set()
        for row in rows:
            host = row["Hostname"]
            if host in seen or identities.get(host) != row["DeviceID"]:
                failure("計画 CSV の機器 ID・対象・重複を確認してください。", 422)
            seen.add(host)
            fields({k: row[c] for k, c in FIELD_COLUMNS.items()})
        reply = super().prepare(
            token,
            project,
            SimpleNamespace(
                scope_id=body.scope_id,
                hostnames=[r["hostname"] for r in self.baseline["rows"]],
            ),
        )
        path = self.root / (reply["confirmation"] + ".json")
        folder = self.workspace_root / (reply["confirmation"] + ".workspace")
        try:
            fixed = read_confirmation(path)
            payload = fixed["payload"]
            payload["location_plan"] = dict(
                baseline_job=body.baseline_job,
                csv=body.locations_csv,
                output_rule=body.output_rule,
                rules=self.baseline["topology_definitions"]["location-rules"],
            )
            with self.store.transaction() as db:
                actor = self.jobs.access(db, token)
                if not self.jobs.permitted(db, actor["user_id"], payload):
                    failure("計画作成・機密情報閲覧の権限が必要です。", 403)
            if len(encoded(fixed)) > 4 * 1024**2:
                failure("確認データの上限です。対象を分割してください。", 413)
            write_inputs(folder, payload)
            atomic_private(path, encoded(fixed))
            reply.update(
                cli=command(folder, payload, folder / "output"),
                changed_hosts=sorted(seen),
                baseline_job=body.baseline_job,
            )
            return reply
        except Exception:
            path.unlink(missing_ok=True)
            path.with_suffix(".plan").unlink(missing_ok=True)
            if folder.is_dir() and not folder.is_symlink():
                shutil.rmtree(folder)
            raise


def write_inputs(folder, payload):
    private_directory(folder)
    atomic_private(
        folder / "source-snapshot.json", encoded(payload["plan"]["evidence"])
    )
    atomic_private(folder / "locations.csv", payload["location_plan"]["csv"].encode())
    atomic_private(
        folder / "location-rules.yaml", payload["location_plan"]["rules"].encode()
    )


def argv(folder, payload, output):
    args = [
        "physical-inventory",
        "render-location-config",
        "--project-dir",
        payload["project_root"],
        "--source-snapshot",
        str(folder / "source-snapshot.json"),
        "--locations",
        str(folder / "locations.csv"),
        "--location-rules",
        str(folder / "location-rules.yaml"),
        "--output-dir",
        str(output),
    ]
    if payload["location_plan"]["output_rule"]:
        args.extend(["--location-output-rule", payload["location_plan"]["output_rule"]])
    return args


def command(folder, payload, output):
    return (
        "cd "
        + shlex.quote(payload["project_root"])
        + " &&\n"
        + shlex.join(["alred", *argv(folder, payload, output)])
    )


def execute(folder, payload, check):
    from ..cli import build_parser

    check()
    if (
        ProjectCollections(payload["project_root"]).state["current"]
        != payload["state"]["current"]
    ):
        failure("公開台帳が変更されています。設置リストを再生成してください。")
    private = folder / "private-inputs"
    write_inputs(private, payload)
    output = private / "output"
    args = build_parser().parse_args(argv(private, payload, output))
    args._physical_checkpoint = check
    args.func(args)
    current = json.loads((output / "current.json").read_text())
    generation = output / "generations" / current["generation"]
    report = folder / "report"
    private_directory(report)
    for name in ("location-plan.json", "location-config.zip", "location-rollback.zip"):
        check()
        shutil.copyfile(generation / name, report / name)
        (report / name).chmod(0o600)
    check()
    return publish(
        folder,
        payload,
        check,
        "report/location-plan.json",
        command(private, payload, private / "cli-output"),
        dict(location_plan=dict(baseline_job=payload["location_plan"]["baseline_job"])),
    )


def input_source(jobs, token, project, ident):
    """Return a hash-verified generated plan after the normal artifact authorization."""
    from .artifact_views import resolve, verified
    payload, _, _, entry, path = resolve(jobs, token, ident)
    if payload.get('kind') != 'location-plan' or payload.get('project') != project:
        failure('同じ Project の生成済み location 計画を選択してください。', 422)
    if entry['size'] > 4 * 1024**2:
        failure('location 計画を分割してください。', 413)
    with verified(jobs, token, ident, path, entry) as stream:
        document = json.loads(stream.read(4 * 1024**2 + 1))
    return dict(job=ident, sha256=entry['sha256'], state=payload['state'], document=document)
