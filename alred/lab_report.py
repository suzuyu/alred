"""Rebuild a bounded, script-free report from a verified comparison only."""

import csv
import html
import io

from .project import digest, fail
from .report_export import safe_cell

LIMIT = 8 * 1024**2


def rows(data):
    yield ("対象", "項目", "値・結果")
    for key in (
        "inspection_id",
        "generation_id",
        "generation_sha256",
        "plan_id",
        "binding_id",
        "observed_at",
        "communication",
    ):
        yield ("固定点検", key, data[key])
    yield ("制約", "現在の稼働・実通信", "未検証。保存時点の比較です。")
    build = data.get("build") or {}
    yield ("計画", "検証目的", build.get("purpose") or "未指定")
    if "comparison_sha256" in data:
        yield ("固定点検", "comparison_sha256", data["comparison_sha256"])
    for left, right in build.get("links", []):
        yield ("生成 YAML", left, right)
    for host, row in build.get("nodes", {}).items():
        for key in ("kind", "management", "image", "delay", "delivery"):
            yield (host, key, row.get(key) if row.get(key) is not None else "—")
        for decision in build.get("reproduction", {}).get(host, []):
            yield (
                host,
                "L3VNI " + str(decision["vni"]),
                "SVI VLAN " + str(decision["target"]) if decision["target"] else "維持",
            )
    for host, row in data["nodes"].items():
        for key in (
            "config",
            "lldp",
            "completed_at",
            "expected_sha256",
            "observed_sha256",
        ):
            yield (host, key, row.get(key, "UNKNOWN"))
        for key, fact in row.get("elements", {}).items():
            for pair in ("source_plan", "plan_observed", "source_observed"):
                if pair in fact:
                    yield (host, key + " / " + pair, fact[pair])
    for link in data["links"]:
        yield (
            "結線" if link["planned"] else "計画外",
            " ↔ ".join(":".join(link[side]) for side in ("left", "right")),
            link["status"],
        )


def cell(value):
    value = safe_cell(value)
    if value.lstrip(" \t\n\r\v\f\ufeff").startswith(
        ("=", "-", "+", "@", "＝", "＋", "－", "＠")
    ) or value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


def render(data, fmt):
    out = io.StringIO()
    if fmt == "html":
        out.write(
            '<!doctype html><html lang="ja"><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'"><title>ラボの固定点検</title><h1>ラボの固定点検</h1><table>'
        )
    elif fmt == "csv":
        writer = csv.writer(out)
    else:
        fail("HTML または CSV を選んでください。", "PROJECT_LAB_INSPECTION")
    for index, row in enumerate(rows(data)):
        if fmt == "csv":
            writer.writerow(map(cell, row))
        else:
            tag = "th" if index == 0 else "td"
            out.write(
                "<tr>"
                + "".join(f"<{tag}>{html.escape(safe_cell(v))}</{tag}>" for v in row)
                + "</tr>"
            )
        if out.tell() > LIMIT:
            fail("点検対象を絞り込んでください。", "PROJECT_LAB_INSPECTION")
    if fmt == "html":
        out.write("</table>")
        pairs = (data.get("build") or {}).get("links", [])
        if pairs:
            out.write("<h2>生成 YAML の結線図</h2><p>追加構成を含む計画です。実際の疎通は未確認です。</p>")
            for a, b in pairs:
                src, dst = (html.escape(safe_cell(end)) for end in (a, b))
                out.write(f"<p><bdi>{src}</bdi> ── <bdi>{dst}</bdi></p>")
                if out.tell() > LIMIT:
                    fail("点検対象を絞り込んでください。", "PROJECT_LAB_INSPECTION")
        out.write("<h2>結線図（計画の両端と保存時の LLDP）</h2>")
        for link in data["links"]:
            if not link["planned"]:
                continue
            left, right = (
                html.escape(safe_cell(":".join(link[s]))) for s in ("left", "right")
            )
            status = html.escape(safe_cell(link["status"]))
            out.write(f"<p><bdi>{left}</bdi> ── [{status}] ── <bdi>{right}</bdi></p>")
            if out.tell() > LIMIT:
                fail("点検対象を絞り込んでください。", "PROJECT_LAB_INSPECTION")
        out.write("</html>")
    content = out.getvalue()
    if len(content.encode()) > LIMIT:
        fail("点検対象を絞り込んでください。", "PROJECT_LAB_INSPECTION")
    return dict(
        format=fmt,
        generation_id=data["generation_id"],
        inspection_id=data["inspection_id"],
        content=content,
        sha256=digest(content),
    )
