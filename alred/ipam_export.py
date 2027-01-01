"""Bounded, non-executable exports. The input must already be filtered by IAM."""

import csv
from html import escape
from io import BytesIO, StringIO
from ipaddress import ip_network
import re
from zipfile import ZipFile, ZIP_DEFLATED

from .ipam import aggregate_stats, host_rows

MAX_ROWS = 100000
MAX_BYTES = 64 * 1024**2
TITLES = (
    "概要",
    "VRF 配置",
    "セグメント",
    "ホスト IP",
    "観測根拠",
    "集約区画",
    "ルートリーク",
    "変更履歴",
)
HEADERS = (
    ("世代", "マスク", "集計", "区分"),
    ("Fabric", "拠点", "ローカル VRF", "L3VNI"),
    (
        "CIDR",
        "対象",
        "利用",
        "参考",
        "未観測",
        "利用記録率 %",
        "管理元",
        "Gateway",
        "L2VNI",
    ),
    ("CIDR", "IP", "状態", "注意", "出典", "取得日時"),
    (
        "CIDR",
        "IP",
        "Fabric",
        "機器",
        "IF",
        "MAC",
        "出典",
        "取得日時",
        "根拠 ID",
        "接続先候補",
        "候補総数",
    ),
    (
        "CIDR",
        "区分",
        "状態",
        "実セグメント数",
        "対象",
        "利用",
        "参考",
        "未観測",
        "利用記録率 %",
        "占有範囲 IP",
        "実範囲内未観測",
        "範囲外未確認",
    ),
    ("CIDR", "IP", "取込元 VRF", "取込先 VRF", "出典"),
    ("収集 ID", "収集日時", "IP", "種別", "出典", "取得日時", "機器", "MAC", "IF"),
)
LABELS = dict(used="利用記録", reference="参考のみ", unseen="未観測", edge="対象外")


class ExportLimit(ValueError):
    pass


class Buffer(BytesIO):
    def write(self, data):
        if self.tell() + len(data) > MAX_BYTES:
            raise ExportLimit
        return super().write(data)


def _hosts(s, full, cidr, query):
    for row in host_rows(s, full=full):
        if cidr and not full and row["edge"]:
            continue
        if query.startswith("="):
            if query[1:].lower() != row["ip"]:
                continue
        elif query and query.lower() not in row["ip"]:
            continue
        yield row


def count_rows(view, *, full=False, cidr="", query=""):
    total = 0
    for space in view["spaces"]:
        for s in space["segments"]:
            if cidr and s["cidr"] != cidr:
                continue
            if full and s["af"] == 4:
                count = ip_network(s["cidr"]).num_addresses
                if count > MAX_ROWS:
                    raise ExportLimit
                total += (
                    count if not query else sum(1 for _ in _hosts(s, full, cidr, query))
                )
            else:
                total += sum(1 for _ in _hosts(s, full, cidr, query))
            if total > MAX_ROWS:
                raise ExportLimit
    return total


def _string(value):
    return "" if value is None else str(value)


def _evidence(space):
    for segment in space["segments"]:
        for host in segment["hosts"]:
            for fact in host["evidence"]:
                yield segment["cidr"], fact
    for fact in space["unplaced"]:
        yield "未分類", fact


def _attachments(fact):
    values = []
    for link in fact.get("attachments", []):
        fields = [link["host"], link["port"], "VLAN " + str(link["vlan"])]
        if link.get("vpc"):
            fields.append("vPC " + str(link["vpc"]))
        fields.extend(link["members"])
        fields.extend(
            "LLDP " + p["host"] + " " + p["remote_port"] for p in link["neighbors"]
        )
        fields.extend([link["source"], f"行 {link['line']}", link.get("at") or ""])
        values.append(" ".join(fields))
    return " / ".join(values)


def _rows(view, index, mask, full, cidr, query):
    def hide(value):
        return "***" if mask and value else value

    def join(rows, key):
        return ", ".join(sorted({str(r[key]) for r in rows if r.get(key) is not None}))

    for space in view["spaces"]:
        label = (space["name"], space["key"])
        if index == 0:
            yield (
                *label,
                view["generation"],
                "あり" if mask else "なし",
                "未観測は空き未確認",
                space["layer"],
            )
        elif index == 1:
            for m in space["members"]:
                yield (*label, m["name"], m["site"], m["vrf"], m["vni"])
        elif index in (4, 6):
            for net, f in _evidence(space):
                if index == 4:
                    yield (
                        *label,
                        net,
                        f["ip"],
                        f["fabric"],
                        hide(f.get("host")),
                        hide(f.get("interface")),
                        hide(f.get("mac")),
                        f["source"],
                        f.get("at"),
                        hide(f.get("record")),
                        hide(_attachments(f)),
                        hide(f.get("attachment_count")),
                    )
                elif "origin" in f:
                    yield (
                        *label,
                        net,
                        f["ip"],
                        f["origin"] or "未確認",
                        f["vrf"],
                        f["source"],
                    )
        elif index == 5:
            for r in space["ranges"]:
                yield (*label, r["cidr"], r["kind"], r.get("state"), *([""] * 9))
            groups = {}
            for seg in space["segments"]:
                net = ip_network(seg["cidr"])
                settings = space.get("hierarchy", {}).get(str(seg["af"]), {})
                for n in settings.get("lengths", []):
                    if n < net.prefixlen:
                        parent = str(net.supernet(new_prefix=n))
                        groups.setdefault(parent, []).append(seg)
            # A matching real prefix contributes the area outside its children.
            for seg in space["segments"]:
                if seg["cidr"] in groups:
                    groups[seg["cidr"]].append(seg)
            for parent, segments in groups.items():
                stats = aggregate_stats(parent, segments)
                yield (
                    *label,
                    parent,
                    "表示集約",
                    "管理側の既定",
                    len(segments),
                    stats["target"],
                    stats["used"],
                    stats["reference"],
                    stats["unseen"],
                    stats["rate"],
                    stats["area"],
                    stats["inside"],
                    stats["outside"],
                )
        elif index == 7:
            for g in view["generations"]:
                for f in g["facts"]:
                    if f["space"] == space["key"]:
                        yield (
                            *label,
                            g["id"],
                            g["at"],
                            f["ip"],
                            f["kind"],
                            f["source"],
                            f["at"],
                            hide(f["host"]),
                            hide(f.get("mac")),
                            hide(f.get("interface")),
                        )
        else:
            for s in space["segments"]:
                net = s["cidr"]
                if cidr and net != cidr:
                    continue
                if index == 2:
                    p = s["placements"]
                    t = s["stats"]
                    yield (
                        *label,
                        net,
                        t["target"],
                        t["used"],
                        t["reference"],
                        t["unseen"],
                        t["rate"],
                        join(p, "origin"),
                        join(p, "gateway"),
                        join(p, "vni"),
                    )
                    continue
                if index == 3:
                    for h in _hosts(s, full, cidr, query):
                        yield (
                            *label,
                            net,
                            h["ip"],
                            h["edge"] or LABELS[h["status"]],
                            " / ".join(h["alerts"]),
                            join(h["evidence"], "source"),
                            join(h["evidence"], "at"),
                        )
                    continue


def _cell(value):
    result = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "�", _string(value))
    if len(result) > 32767:
        raise ExportLimit
    return result


def _excel(out, tables):
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package = "http://schemas.openxmlformats.org/package/2006"
    content = "application/vnd.openxmlformats-officedocument.spreadsheetml."
    sheets = []
    links = []
    types = []
    with ZipFile(out, "w", ZIP_DEFLATED) as z:
        for i, (title, rows) in enumerate(tables, 1):
            path = f"worksheets/sheet{i}.xml"
            sheets.append(f'<sheet name="{title}" sheetId="{i}" r:id="s{i}"/>')
            links.append(
                f'<Relationship Id="s{i}" Type="{office}/worksheet" Target="{path}"/>'
            )
            types.append(
                f'<Override PartName="/xl/{path}" ContentType="{content}worksheet+xml"/>'
            )
            with z.open("xl/" + path, "w") as sheet:
                sheet.write(f'<worksheet xmlns="{main}"><sheetData>'.encode())
                for n, row in enumerate(rows, 1):
                    if n > 1048576:
                        raise ExportLimit
                    cells = "".join(
                        f'<c t="inlineStr"><is><t xml:space="preserve">{escape(v)}</t></is></c>'
                        for v in row
                    )
                    sheet.write(("<row>" + cells + "</row>").encode())
                sheet.write(b"</sheetData></worksheet>")
        z.writestr(
            "[Content_Types].xml",
            f'<Types xmlns="{package}/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/xl/workbook.xml" ContentType="{content}sheet.main+xml"/>{"".join(types)}</Types>',
        )
        z.writestr(
            "_rels/.rels",
            f'<Relationships xmlns="{package}/relationships"><Relationship Id="book" Type="{office}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        )
        z.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{main}" xmlns:r="{office}"><sheets>{"".join(sheets)}</sheets></workbook>',
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            f'<Relationships xmlns="{package}/relationships">{"".join(links)}</Relationships>',
        )


def _sheet_safe(v):
    return (
        "'" + v
        if v.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠"))
        or v.startswith(("\t", "\r", "\n"))
        else v
    )


def render(
    view,
    fmt,
    *,
    mask=True,
    full=False,
    split=False,
    cidr="",
    query="",
    progress=lambda n: None,
):
    count_rows(view, full=full, cidr=cidr, query=query)
    out = Buffer()
    if split:
        with ZipFile(out, "w", ZIP_DEFLATED) as z:
            for i, s in enumerate(view["spaces"], 1):
                z.writestr(
                    f"ipam-{i:03}.{fmt}",
                    render(
                        dict(view, spaces=[s]),
                        fmt,
                        mask=mask,
                        full=full,
                        progress=progress,
                    ),
                )
        return out.getvalue()

    def table(i):
        yield ("VRF", "空間 ID", *HEADERS[i])
        for n, row in enumerate(_rows(view, i, mask, full, cidr, query)):
            if n % 256 == 0:
                progress(n if i == 3 else -1)
            yield tuple(_cell(v) for v in row)

    indices = [3] if cidr else range(8)
    tables = [(TITLES[i], table(i)) for i in indices]
    if fmt == "xlsx":
        _excel(out, tables)
    elif fmt == "csv":
        buf = StringIO(newline="")
        writer = csv.writer(buf, quoting=csv.QUOTE_ALL)
        columns = list(
            dict.fromkeys(
                ["表", "VRF", "空間 ID"] + [c for i in indices for c in HEADERS[i]]
            )
        )

        def write(row):
            buf.seek(0)
            buf.truncate()
            writer.writerow(row)
            out.write(buf.getvalue().encode())

        out.write(b"\xef\xbb\xbf")
        write(columns)
        for title, rows in tables:
            keys = next(rows)
            for row in rows:
                data = dict(zip(keys, row))
                write([title] + [_sheet_safe(data.get(c, "")) for c in columns[1:]])
    elif fmt == "md":
        for n, row in enumerate(tables[0][1]):
            out.write(
                (
                    "| "
                    + " | ".join(
                        escape(v)
                        .replace("|", "&#124;")
                        .replace("\n", " ")
                        .replace("\r", " ")
                        .replace("[", "&#91;")
                        for v in row
                    )
                    + " |\n"
                ).encode()
            )
            if not n:
                out.write(("|" + "---|" * len(row) + "\n").encode())
    elif fmt == "html":
        out.write(
            """<!doctype html><html lang="ja"><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>Alred IPAM</title><style>body{font:15px system-ui;color:#163242;margin:2em}table{border-collapse:collapse}th,td{padding:.5em;border:1px solid #cad8de;white-space:nowrap}th{background:#e0f5f4}label{position:sticky;top:0;background:white;padding:1em}</style>
<h1>Alred IPAM</h1><label>検索 <input type="search"></label>""".encode()
        )
        for title, rows in tables:
            out.write(f"<h2>{title}</h2><table>".encode())
            for i, row in enumerate(rows):
                tag = "th" if i == 0 else "td"
                out.write(
                    (
                        "<tr>"
                        + "".join(f"<{tag}>{escape(v)}</{tag}>" for v in row)
                        + "</tr>"
                    ).encode()
                )
            out.write(b"</table>")
        out.write(
            b"""<script>document.querySelector('input').oninput=e=>{const q=e.target.value.toLowerCase(); for(const r of document.querySelectorAll('tr:not(:first-child)'))r.hidden=!r.textContent.toLowerCase().includes(q)}</script></html>"""
        )
    else:
        raise ValueError(fmt)
    return out.getvalue()
