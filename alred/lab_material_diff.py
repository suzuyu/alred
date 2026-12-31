"""Compare two fixed inputs without exposing configuration text or opening devices."""

from datetime import datetime, timezone
from pathlib import Path
import tempfile

from .evidence_yaml import load_manifest
from .lab_groups import read_groups
from .lab_project_diff import link_pairs, read_generation
from .lab_project_sources import verify_source
from .parsing import read_links_csv
from .portable_evidence import import_evidence_package, resolve_imported_digital_twin
from .project import digest, fail
from .source_material import _verify, resolve


def _input(root, generated=None):
    _, files, manifest = resolve_imported_digital_twin(root)
    if (
        manifest["spec"]["config_content"] != "sanitized"
        or manifest["spec"]["disclosure"]["preset"] != "protected-preserve"
    ):
        fail(
            "秘密値除去済みの生成用資料を選択してください。", "PROJECT_MATERIAL_INVALID"
        )
    labels = read_groups(root)
    observations = load_manifest((root / "collection-manifest.yaml").read_bytes())[
        "spec"
    ]["hosts"]
    hosts = {}
    for name, path in files.items():
        groups = labels.get(name, {})
        hosts[name] = dict(
            config=digest(path.read_bytes()),
            acquired_at=observations[name]["commands"]["running_config"][
                "collected_at"
            ],
            site=groups.get("site"),
            fabrics=sorted(groups.get("fabric_ids", [])) if groups else None,
            selected=None if generated is None else name in generated,
            startup=(generated or {}).get(name, {}).get("sha256"),
        )
    return dict(
        hosts=hosts,
        links=link_pairs(read_links_csv(str(root / "canonical/links_confirmed.csv"))),
        material=digest((root / "package-manifest.yaml").read_bytes()),
    )


def generation(project, lab, generation_id):
    root, record = verify_source(project, lab, generation_id)
    data = read_generation(project, lab, generation_id)
    if not record.get("package_id") or record.get("config_content") != "sanitized":
        fail("この世代には比較可能な資料がありません。", "PROJECT_MATERIAL_INVALID")
    view = _input(root / "inputs" / "evidence" / record["package_id"], data["configs"])
    if verify_source(project, lab, generation_id)[1] != record:
        fail("固定資料が変更されました。", "PROJECT_CONFLICT")
    return view


def published(project, base):
    state = project.inspect()
    lab = state["lab"]
    if not lab or state["current"] != base or state["pending"] or state["drift"]:
        fail("公開世代を選び直してください。", "PROJECT_CONFLICT")
    from .lab_project_inventory import verify_fixed_plan

    with project.locked(readonly=True) as db:
        verify_fixed_plan(project, db, lab)
    result = generation(project, lab["lab_id"], lab["generation_id"])
    if project.inspect()["current"] != base:
        fail("比較中に台帳が変更されました。", "PROJECT_CONFLICT")
    return result


def archive_input(project, path, fingerprint):
    path = Path(path)
    with tempfile.TemporaryDirectory(dir=project.path(".alred")) as scratch:
        copy = Path(scratch) / "input.tar.gz"
        with copy.open("xb") as output:
            _verify(path, fingerprint, lambda: None, output)
        result = import_evidence_package(
            copy,
            output_dir=Path(scratch) / "verified",
            imported_at=datetime.now(timezone.utc),
        )
        return _input(Path(result["import_dir"]))


def difference(before, after):
    rows = []
    for name in sorted(before["hosts"].keys() | after["hosts"].keys()):
        a, b = before["hosts"].get(name), after["hosts"].get(name)
        values = {}
        for key in ("config", "startup", "site", "fabrics"):
            values[key] = (
                None
                if not a or not b or a[key] is None or b[key] is None
                else a[key] != b[key]
            )

        def summary(host):
            if not host:
                return dict(scope="missing")
            return dict(
                scope="excluded"
                if host["selected"] is False
                else "included"
                if host["selected"]
                else "material",
                acquired_at=host["acquired_at"],
                site=host["site"],
                fabrics=host["fabrics"],
            )

        rows.append(
            dict(hostname=name, before=summary(a), after=summary(b), changed=values)
        )
    return dict(
        before=before["material"],
        after=after["material"],
        rows=rows,
        added=sorted(after["links"] - before["links"]),
        absent=sorted(before["links"] - after["links"]),
    )


def compare(
    project,
    base,
    *,
    other=None,
    candidate=None,
    source=None,
    material_id=None,
    archive=None,
    sha256=None,
):
    before = published(project, base)
    if other and candidate and not any((source, material_id, archive, sha256)):
        after = published(other, candidate)
    elif source and material_id and not any((other, candidate, archive, sha256)):
        item, path = resolve(source, material_id)
        after = archive_input(project, path, item["archive_sha256"])
    elif archive and sha256 and not any((other, candidate, source, material_id)):
        after = archive_input(project, archive, sha256)
    else:
        fail("比較先と世代の組合せを確認してください。")
    if project.inspect()["current"] != base:
        fail("基準の世代を選び直してください。", "PROJECT_CONFLICT")
    return difference(before, after)
