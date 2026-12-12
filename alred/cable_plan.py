"""Explicit construction intent joined to observed cable identities, never facts."""

import csv
import io
from copy import deepcopy
from decimal import Decimal, InvalidOperation

from .collection_catalog import CatalogError, encoded, sha
from pathlib import Path
import os
import stat
from .cable_rules import validate
from .physical_cables import port

IDENTITY = ("CableID", "FromDeviceID", "FromPort", "ToDeviceID", "ToPort")
INPUTS = (
    "PlannedFromSFP",
    "PlannedToSFP",
    "PlannedSpecification",
    "PlannedCategory",
    "PlannedPatch",
    "PlannedLengthM",
)
COLUMNS = (*IDENTITY, *INPUTS)
DERIVED = ("PlannedMedia", "PlannedConnectorPair", "PlannedColor", "PlannedStatus")


def fail(message):
    raise CatalogError("CABLE_PLAN_INVALID", message)


def parse(raw):
    if len(raw) > 4 * 1024**2:
        fail("ケーブル計画 CSV は 4 MiB 以下にしてください。")
    try:
        reader = csv.DictReader(
            io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True
        )
        if reader.fieldnames != list(COLUMNS):
            fail("ケーブル計画 CSV の列名・順序を確認してください。")
        rows = list(reader)
        validate_rows(rows)
        return rows
    except (UnicodeError, csv.Error, InvalidOperation) as exc:
        raise CatalogError(
            "CABLE_PLAN_INVALID", "CSV の UTF-8・引用符・数値を確認してください。"
        ) from exc


def validate_rows(rows):
    try:
        seen = set()
        for row in rows:
            if set(row) != set(COLUMNS) or any(
                not isinstance(v, str)
                or len(v) > (255 if k in IDENTITY else 120)
                or any(ord(c) < 32 or ord(c) == 127 for c in v)
                for k, v in row.items()
            ):
                fail("計画 CSV の列数・長さ・制御文字を確認してください。")
            if not all(row[k] for k in IDENTITY) or row["CableID"] in seen:
                fail("CableID・端点を指定し、接続の重複を除いてください。")
            seen.add(row["CableID"])
            length = row["PlannedLengthM"]
            if length and (
                not Decimal(length).is_finite() or not 0 < Decimal(length) <= 100000
            ):
                fail("計画長さは 0 より大きく 100,000 m 以下にしてください。")
    except InvalidOperation as exc:
        raise CatalogError(
            "CABLE_PLAN_INVALID", "計画長さの数値を確認してください。"
        ) from exc


def read(path):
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
            "CABLE_PLAN_INVALID", "計画 CSV の保存先・読取権限を確認してください。"
        ) from exc
    return parse(raw)


def validate_against_report(report, rows):
    validate_rows(rows)
    if not isinstance(report, dict) or report.get('schema_version') != 1:
        fail('ケーブル観測帳票の schema を確認してください。')
    plans = {r["CableID"]: r for r in rows}
    observed = {}
    for group in ("confirmed", "candidates"):
        if not isinstance(report.get(group), list):
            fail('ケーブル観測帳票の接続一覧を確認してください。')
        for row in report[group]:
            if not isinstance(row, dict) or any(not isinstance(row.get(k), str) for k in IDENTITY):
                fail('ケーブル観測帳票の接続端点を確認してください。')
            observed.setdefault(row["CableID"], []).append(row)
    if not set(plans) <= set(observed):
        fail("計画に現在の観測帳票にない接続があります。再確認してください。")
    for ident, plan in plans.items():
        for current in observed[ident]:
            if any(
                port(plan[k]) != port(current[k])
                if k.endswith("Port")
                else plan[k] != current[k]
                for k in IDENTITY
            ):
                fail("計画の接続端点が観測世代と一致しません。再確認してください。")


def apply(report, rows, catalog, colors):
    validate_against_report(report, rows)
    validate(catalog)
    validate(colors)
    lookup = {r["PID"]: r for r in catalog["spec"]["entries"]}
    output = deepcopy(report)
    output["cable_plan_sha256"] = sha(encoded(rows))
    plans = {r["CableID"]: r for r in rows}
    for group in ("confirmed", "candidates"):
        for row in output[group]:
            row.update({k: "" for k in INPUTS})
            row.update({k: "UNKNOWN" for k in DERIVED})
            plan = plans.get(row["CableID"])
            if plan is None:
                continue
            row.update({k: plan[k] for k in INPUTS})
            a = lookup.get(plan["PlannedFromSFP"] or row["FromSFP"])
            b = lookup.get(plan["PlannedToSFP"] or row["ToSFP"])
            spec = plan["PlannedSpecification"]
            if not a or not b or not spec:
                continue
            if a["Media"] != b["Media"] or any(
                spec not in v["Specification"].split("|") for v in (a, b)
            ):
                row["PlannedStatus"] = "CONFLICT"
                continue
            row.update(
                PlannedMedia=a["Media"],
                PlannedConnectorPair=a["Connector"] + " → " + b["Connector"],
                PlannedStatus="UNVERIFIED",
            )
            dc = row["FromDataCenterName"]
            if dc == "UNKNOWN" or dc != row["ToDataCenterName"]:
                continue
            category = plan["PlannedCategory"] or row["Category"]
            for selected in dict.fromkeys((category, "Common")):
                rule = next(
                    (
                        r
                        for r in colors["spec"]["rules"]
                        if (
                            r["DataCenterName"],
                            r["Category"],
                            r["Media"],
                            r["Specification"],
                        )
                        == (dc, selected, a["Media"], spec)
                    ),
                    None,
                )
                if rule:
                    row["PlannedColor"] = rule["Color"]
                    break
    return output
