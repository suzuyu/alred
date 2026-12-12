"""Generate reviewable per-host sysLocation changes from explicit planned values."""

import csv
import io
from pathlib import Path
import re
import os
import stat
import zipfile

from .collection_catalog import CatalogError, encoded, sha
from .location_codec import DEFAULT_RULES, extract, render_many, valid_value
from .physical_inventory import FIELD_COLUMNS, observations, COLUMNS as OBSERVATION_COLUMNS
from .portable_evidence import load_collection_command_inputs
from .operation import atomic_write_bytes

COLUMNS = ["DeviceID", "Hostname", *FIELD_COLUMNS.values()]


def fail(message):
    raise CatalogError("LOCATION_PLAN_INVALID", message)


def parse_csv(raw):
    if len(raw) > 4 * 1024**2:
        fail("設置計画 CSV は 4 MiB 以下にしてください。")
    try:
        reader = csv.DictReader(
            io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True
        )
        if reader.fieldnames not in (COLUMNS, OBSERVATION_COLUMNS):
            fail("設置計画 CSV は DeviceID・Hostname・9 項目の列順にしてください。")
        result = list(reader)
        if not result or any(None in r or None in r.values() for r in result):
            fail("設置計画 CSV の対象・列数を確認してください。")
        return [{k: r[k] for k in COLUMNS} for r in result]
    except (UnicodeError, csv.Error) as exc:
        raise CatalogError(
            "LOCATION_PLAN_INVALID", "CSV の UTF-8・引用符を確認してください。"
        ) from exc


def read_csv(path):
    path = Path(path).absolute()
    if any(p.is_symlink() for p in (path, *path.parents)):
        fail("計画 CSV に symlink は使用できません。")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                fail("計画 CSV は通常ファイルにしてください。")
            raw = stream.read(4 * 1024**2 + 1)
    except OSError as exc:
        raise CatalogError(
            "LOCATION_PLAN_INVALID", "計画 CSV の保存先・読取権限を確認してください。"
        ) from exc
    return parse_csv(raw)


def template(report):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=COLUMNS)
    writer.writeheader()
    if any(
        str(row[k]).lstrip().startswith(("=", "+", "-", "@"))
        for row in report["rows"]
        for k in COLUMNS
    ):
        fail(
            "表計算式に見える設置コードを含むため、計画 CSV を作成できません。コードを確認してください。"
        )
    writer.writerows({k: row[k] for k in COLUMNS} for row in report["rows"])
    return output.getvalue().encode()


def prepare(
    source, identities, rows, rules=DEFAULT_RULES, *, rule_id=None, check=lambda: None
):
    observed = observations(source, identities, rules, check=check)
    before_rows = {r["Hostname"]: r for r in observed["rows"]}
    bodies = load_collection_command_inputs(source, {"running_config"})[
        "running_config"
    ]
    seen, changes = set(), []
    if not rows:
        fail("計画する機器を選択してください。")
    generated = render_many(
        [{k: r.get(c) for k, c in FIELD_COLUMNS.items()} for r in rows],
        rules,
        rule_id=rule_id,
        check=check,
    )
    for row, new in zip(rows, generated, strict=True):
        check()
        if not re.fullmatch(r"[A-Za-z0-9 _./:@()+,-]{1,255}", new):
            fail(
                "生成値には CLI 制御に使われる記号を含められません。出力ルールを確認してください。"
            )
        if set(row) != set(COLUMNS):
            fail("計画値の項目が一致しません。")
        host = row["Hostname"]
        if (
            not isinstance(host, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,240}", host)
            or host in seen
        ):
            fail("安全な一意のホスト名を指定してください。")
        seen.add(host)
        if host not in identities or identities[host] != row["DeviceID"]:
            fail("計画値の機器 ID と固定台帳が一致しません。")
        before = before_rows[host]
        if before["LocationStatus"] not in {
            "parsed",
            "unset",
            "unstructured",
            "ambiguous",
        }:
            fail(
                f"{host}: 変更前の location を安全に確認できません。Config を再収集してください。"
            )
        old = extract(bodies[host].decode("utf-8"))
        if old["value"] is not None and (
            not valid_value(old["value"])
            or not re.fullmatch(r"[A-Za-z0-9 _./:@()+,-]{1,255}", old["value"])
        ):
            fail(f"{host}: 元の location を安全に復元できません。")
        value = {key: row[column] for key, column in FIELD_COLUMNS.items()}
        changes.append(
            dict(
                hostname=host,
                device_id=row["DeviceID"],
                before=old["value"],
                after=new,
                before_config_sha256=sha(bodies[host]),
                observed_at=before["ConfigObservedAt"],
                fields=value,
                changed=old["value"] != new,
            )
        )
    # Do not allow an edited plan to silently overlap a known occupied U range.
    occupied = {
        r["Hostname"]: r for r in observed["rows"] if r["LocationStatus"] == "parsed"
    }
    for change in changes:
        from .location_codec import fields

        values = fields(change["fields"])
        occupied[change["hostname"]] = dict(
            Hostname=change["hostname"],
            **{FIELD_COLUMNS[k]: v for k, v in values.items()},
        )
    racks = {}
    for host, row in sorted(occupied.items()):
        check()
        key = tuple(
            row[k] for k in ("Region", "DataCenterName", "Floor", "Room", "Rack")
        )
        for other_host, other in racks.setdefault(key, []):
            if (host in seen or other_host in seen) and max(
                row["Start-Unit-Number"], other["Start-Unit-Number"]
            ) <= min(row["End-Unit-Number"], other["End-Unit-Number"]):
                fail(
                    f"{host} / {other_host}: ラックの U 範囲が重複しています。設置面と計画値を確認してください。"
                )
        racks[key].append((host, row))
    if not any(c["changed"] for c in changes):
        fail("変更対象がありません。観測値と計画値は一致しています。")
    return dict(
        schema_version=1,
        kind="LocationConfigPlan",
        source_manifest_sha256=observed["source_manifest_sha256"],
        rules_sha256=observed["rules_sha256"],
        output_rule=rule_id or rules["spec"]["default_output"],
        changes=changes,
        limitations=[
            "生成は機器へ投入しません。投入前に最新 location との一致を確認してください。",
            "固定入力の範囲外の機器との U 重複は確認していません。",
        ],
    )


def write(directory, plan, *, check=lambda: None):
    root = Path(directory)
    if any(p.is_symlink() for p in (root, *root.parents)):
        fail("保存先に symlink は使用できません。")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    files = {}
    for change in plan["changes"]:
        check()
        if not change["changed"]:
            continue
        host = change["hostname"]
        forward = f"snmp-server location {change['after']}\n"
        rollback = (
            f"snmp-server location {change['before']}\n"
            if change["before"] is not None
            else "no snmp-server location\n"
        )
        for kind, text in (("config", forward), ("rollback", rollback)):
            path = root / kind / f"{host}.cfg"
            path.parent.mkdir(exist_ok=True, mode=0o700)
            atomic_write_bytes(root, path, text.encode())
            files[f"{kind}/{host}.cfg"] = sha(text.encode())
    manifest = dict(plan, files=files)
    atomic_write_bytes(root, root / "location-plan.json", encoded(manifest))
    # Separate archives prevent accidentally applying both forward and rollback files.
    for kind in ("config", "rollback"):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, digest in sorted(files.items()):
                if not name.startswith(kind + "/"):
                    continue
                check()
                body = (root / name).read_bytes()
                if sha(body) != digest:
                    fail("生成 Config が変更されています。")
                info = zipfile.ZipInfo(Path(name).name)
                info.external_attr = (stat.S_IFREG | 0o600) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, body)
        check()
        atomic_write_bytes(root, root / f"location-{kind}.zip", stream.getvalue())
    return manifest
