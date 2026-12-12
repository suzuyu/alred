"""Validated SFP catalog and site cable-color rules shared by CLI and Web."""

from copy import deepcopy
import csv
from datetime import date
from decimal import Decimal, InvalidOperation
import io
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from .collection_catalog import CatalogError

CATALOG_COLUMNS = (
    "PID",
    "Connector",
    "Media",
    "Specification",
    "MaxGbps",
    "SourceURL",
    "CheckedOn",
    "Compatibility",
)
COLOR_COLUMNS = ("DataCenterName", "Category", "Media", "Specification", "Color")
MEDIA = {"SMF", "MMF", "UTP", "DAC", "AOC"}
EMPTY_COLORS = {
    "apiVersion": "alred/v1",
    "kind": "CableColorRules",
    "spec": {"rules": []},
}


def fail(message):
    raise CatalogError("CABLE_RULE_INVALID", message)


def text(value, limit=128):
    return (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and value == value.strip()
        and not any(ord(c) < 32 or ord(c) == 127 for c in value)
    )


def validate(value):
    try:
        if (
            set(value) != {"apiVersion", "kind", "spec"}
            or value["apiVersion"] != "alred/v1"
        ):
            raise ValueError()
        spec = value["spec"]
        if value["kind"] == "TransceiverCatalog":
            if (
                set(spec)
                != {"revision", "target_models", "compatibility_matrix", "entries"}
                or type(spec["revision"]) is not int
                or spec["revision"] < 1
            ):
                raise ValueError()
            if (
                not isinstance(spec["target_models"], list)
                or len(spec["target_models"]) > 100
                or any(not text(v) for v in spec["target_models"])
            ):
                raise ValueError()
            urls = [spec["compatibility_matrix"]]
            rows, columns = spec["entries"], CATALOG_COLUMNS
        elif value["kind"] == "CableColorRules":
            if set(spec) != {"rules"}:
                raise ValueError()
            rows, columns, urls = spec["rules"], COLOR_COLUMNS, []
        else:
            raise ValueError()
        if not isinstance(rows, list) or len(rows) > 1000:
            raise ValueError()
        keys = set()
        for row in rows:
            if (
                set(row) != set(columns)
                or any(
                    not text(v, 2048 if k == "SourceURL" else 128)
                    for k, v in row.items()
                )
                or row["Media"] not in MEDIA
            ):
                raise ValueError()
            key = (
                row["PID"]
                if value["kind"] == "TransceiverCatalog"
                else tuple(row[k] for k in COLOR_COLUMNS[:-1])
            )
            if key in keys:
                fail("同じ PID または DC・用途・媒体・規格の重複があります。")
            keys.add(key)
            if value["kind"] == "TransceiverCatalog":
                speed = Decimal(row["MaxGbps"])
                if (
                    not speed.is_finite()
                    or not 0 < speed <= 10000
                    or row["Compatibility"] != "UNVERIFIED"
                ):
                    raise ValueError()
                date.fromisoformat(row["CheckedOn"])
                urls.append(row["SourceURL"])
                specs = row["Specification"].split("|")
                if (
                    len(specs) > 16
                    or len(set(specs)) != len(specs)
                    or any(not text(s) for s in specs)
                ):
                    raise ValueError()
            elif "|" in row["Specification"]:
                raise ValueError()
        for url in urls:
            if not text(url, 2048):
                raise ValueError()
            parsed = urlsplit(url)
            if (
                parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username
                or parsed.password
            ):
                raise ValueError()
    except (ValueError, KeyError, TypeError, AttributeError, InvalidOperation) as exc:
        raise CatalogError(
            "CABLE_RULE_INVALID",
            "辞書の列・媒体・速度・日付・HTTPS 出典を確認してください。機種互換性は UNVERIFIED としてください。",
        ) from exc
    return value


def default_catalog():
    path = Path(__file__).parent / "sample_configs" / "transceiver-catalog.yaml"
    return validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def import_csv(raw, current):
    """Replace rows explicitly while retaining the current catalog metadata."""
    if len(raw) > 65536:
        fail("CSV は 64 KiB 以下にしてください。")
    document = deepcopy(validate(current))
    columns = (
        CATALOG_COLUMNS if document["kind"] == "TransceiverCatalog" else COLOR_COLUMNS
    )
    try:
        reader = csv.DictReader(
            io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True
        )
        if reader.fieldnames != list(columns):
            fail(
                "CSV の列名・順序が一致しません。ダウンロードした形式を使用してください。"
            )
        rows = list(reader)
        if any(None in r or None in r.values() for r in rows):
            raise ValueError()
    except (UnicodeError, csv.Error, ValueError) as exc:
        raise CatalogError(
            "CABLE_RULE_INVALID", "CSV の UTF-8・列数・引用符を確認してください。"
        ) from exc
    document["spec"][
        "entries" if document["kind"] == "TransceiverCatalog" else "rules"
    ] = rows
    return validate(document)


def export_csv(document):
    validate(document)
    columns = (
        CATALOG_COLUMNS if document["kind"] == "TransceiverCatalog" else COLOR_COLUMNS
    )
    rows = document["spec"][
        "entries" if document["kind"] == "TransceiverCatalog" else "rules"
    ]
    # Exact round-trip is required for definition exchange. Reject spreadsheet formulas,
    # rather than silently adding apostrophes that would change PID/rule identities.
    if any(
        v.lstrip().startswith(("=", "+", "-", "@"))
        for row in rows
        for v in row.values()
    ):
        fail(
            "表計算式として評価される値は CSV で出力できません。YAML を使用してください。"
        )
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=columns)
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode("utf-8")


def color_for(document, dc, category, media, specification):
    validate(document)
    if document["kind"] != "CableColorRules":
        fail("CableColorRules を指定してください。")
    if any(v in {None, "", "UNKNOWN"} for v in (dc, media, specification)):
        return "UNKNOWN"
    for purpose in (category, "Common"):
        matches = [
            r
            for r in document["spec"]["rules"]
            if (r["DataCenterName"], r["Category"], r["Media"], r["Specification"])
            == (dc, purpose, media, specification)
        ]
        if matches:
            return matches[0]["Color"]
    return "UNKNOWN"
