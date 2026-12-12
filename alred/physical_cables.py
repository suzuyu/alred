"""Observed physical connections plus unverified cabling requirements; no guessing."""

import csv
import io
import re
import yaml

from .cable_rules import validate, default_catalog, EMPTY_COLORS
from .collection_catalog import encoded, sha, CatalogError
from .health.parsers import parse_nxos_command, ParserError
from .portable_evidence import load_collection_command_inputs
from .operation import atomic_write_bytes
from .report_export import write_report

END_COLUMNS = (
    "DeviceID",
    "DataCenterName",
    "Rack",
    "StartU",
    "EndU",
    "U",
    "Hostname",
    "Model",
    "Port",
    "SFP",
    "Connector",
    "MaxGbps",
    "InventoryObservedAt",
    "OperationalGbps",
    "InterfaceObservedAt",
)
COLUMNS = [
    "CableID",
    *("From" + c for c in END_COLUMNS),
    *("To" + c for c in END_COLUMNS),
    "ConnectorPair",
    "Media",
    "Specification",
    "Color",
    "Length",
    "Polarity",
    "Patch",
    "Category",
    "Purpose",
    "Status",
    "Compatibility",
    "Evidence",
    "Warning",
]


def port(value):
    match = re.fullmatch(
        r"(?:Eth(?:ernet)?)(\d+(?:/\d+){1,2})", str(value), re.IGNORECASE
    )
    return "Ethernet" + match[1] if match else str(value)


def build(
    source,
    locations,
    links,
    candidates=(),
    *,
    catalog=None,
    colors=EMPTY_COLORS,
    allow_external=False,
    check=lambda: None,
):
    catalog = validate(catalog if catalog is not None else default_catalog())
    validate(colors)
    if catalog["kind"] != "TransceiverCatalog" or colors["kind"] != "CableColorRules":
        raise CatalogError(
            "CABLE_RULE_INVALID", "辞書と色ルールの kind を確認してください。"
        )
    lookup = {r["PID"]: r for r in catalog["spec"]["entries"]}
    hosts = {r["Hostname"]: r for r in locations["rows"]}
    inputs = load_collection_command_inputs(source, {"inventory", "interface_status"})
    metadata = yaml.safe_load(source.collection_manifest.read_text())["spec"]["hosts"]
    sfps = {}
    for host, body in inputs["inventory"].items():
        check()
        if host not in hosts or hosts[host].get("SerialStatus") == "unsupported":
            continue
        try:
            parsed, _ = parse_nxos_command("inventory", body.decode("utf-8"))
        except (ParserError, UnicodeError):
            continue
        for c in parsed["inventory"]["components"]:
            name = port(c["name"])
            if re.fullmatch(r"Ethernet\d+(?:/\d+){1,2}", name):
                sfps.setdefault((host, name), set()).add(c["product_id"] or "UNKNOWN")

    from .interface_speed import parse as parse_speed, VERSION as speed_version

    speeds = {}
    link_states = {}
    for host, body in inputs["interface_status"].items():
        check()
        if host not in hosts or hosts[host].get("SerialStatus") == "unsupported":
            continue
        try:
            try:
                parsed_state, _ = parse_nxos_command('interface_status', body.decode('utf-8'))
                for interface, observation in parsed_state['interfaces'].items():
                    link_states[host, port(interface)] = observation
            except ParserError:
                pass
            for interface, observation in parse_speed(body.decode("utf-8")).items():
                speeds[host, interface] = observation
        except UnicodeError:
            continue

    endpoint_observations = {}
    for host, interface in sorted(set(sfps) | set(speeds) | set(link_states)):
        values = sfps.get((host, interface), set())
        pid = next(iter(values)) if len(values) == 1 else "UNKNOWN"
        spec = lookup.get(pid, {})
        speed = speeds.get((host, interface), {})
        command = metadata[host].get("commands", {}).get("interface_status", {})
        endpoint_observations[host + ":" + interface] = dict(
            sfp=pid,
            rated_gbps=spec.get("MaxGbps", "UNKNOWN"),
            connector=spec.get("Connector", "UNKNOWN"),
            observed_at=hosts[host]["InventoryObservedAt"],
            source="physical-cables.json",
            operational_speed=(speed["gbps"] + " Gbps") if speed.get("gbps") else None,
            operational_gbps=speed.get("gbps"),
            operational_duplex=speed.get("duplex"),
            link_state=link_states.get((host, interface)),
            state_observed_at=command.get("collected_at") if (host, interface) in link_states else None,
            speed_observed_at=command.get("collected_at") if speed else None,
            speed_source=dict(
                command_id="interface_status",
                sha256=command.get("sha256"),
                parser_version=speed_version,
                **speed,
            )
            if speed
            else None,
        )

    def endpoint(host, interface):
        location = hosts.get(host)
        if location is None:
            return dict(
                **{column: "UNKNOWN" for column in END_COLUMNS},
            ) | dict(Hostname=host, Port=port(interface)), {}
        u = "UNKNOWN"
        if location["LocationStatus"] == "parsed":
            start, end = location["Start-Unit-Number"], location["End-Unit-Number"]
            u = f"{start}U" if start == end else f"{start}U-{end}U"
        values = sfps.get((host, port(interface)), set())
        pid = next(iter(values)) if len(values) == 1 else "UNKNOWN"
        spec = lookup.get(pid, {})
        detail = endpoint_observations.get(host + ":" + port(interface), {})
        return dict(
            DeviceID=location["DeviceID"],
            DataCenterName=location["DataCenterName"],
            Rack=location["Rack"],
            StartU=location["Start-Unit-Number"],
            EndU=location["End-Unit-Number"],
            U=u,
            Hostname=host,
            Model=location["Model"],
            Port=port(interface),
            SFP=pid,
            Connector=spec.get("Connector", "UNKNOWN"),
            MaxGbps=spec.get("MaxGbps", "UNKNOWN"),
            InventoryObservedAt=location["InventoryObservedAt"],
            OperationalGbps=detail.get("operational_gbps") or "UNKNOWN",
            InterfaceObservedAt=detail.get("speed_observed_at") or "UNKNOWN",
        ), spec

    output = dict(confirmed=[], candidates=[])
    for classification, records in (("confirmed", links), ("candidates", candidates)):
        seen = {}
        for link in sorted(
            records,
            key=lambda r: (r["src_node"], r["src_if"], r["dst_node"], r["dst_if"]),
        ):
            check()
            if any(link[k] not in hosts for k in ("src_node", "dst_node")) and (
                not allow_external
                or all(link[k] not in hosts for k in ("src_node", "dst_node"))
            ):
                raise CatalogError(
                    "PHYSICAL_CABLE_SCOPE", "接続先が固定台帳・設置リストの範囲外です。"
                )
            ends = sorted(
                (
                    (link["src_node"], port(link["src_if"])),
                    (link["dst_node"], port(link["dst_if"])),
                )
            )
            key = tuple(ends)
            if key in seen:
                for column, field in (("Evidence", "evidence"), ("Warning", "warning")):
                    seen[key][column] = " / ".join(
                        sorted(
                            {v for v in (seen[key][column], link.get(field, "")) if v}
                        )
                    )
                continue
            a, sa = endpoint(*ends[0])
            b, sb = endpoint(*ends[1])
            identity = sorted(
                (
                    (
                        a["DeviceID"]
                        if a["DeviceID"] != "UNKNOWN"
                        else "external:" + a["Hostname"],
                        a["Port"],
                    ),
                    (
                        b["DeviceID"]
                        if b["DeviceID"] != "UNKNOWN"
                        else "external:" + b["Hostname"],
                        b["Port"],
                    ),
                )
            )
            row = {c: "UNKNOWN" for c in COLUMNS}
            row.update(
                CableID="C-" + sha(encoded(identity))[:24],
                Status="候補・要確認"
                if classification == "candidates"
                else "収集データ上で接続一致・配線仕様は要確認",
                Compatibility="UNVERIFIED",
                Evidence=link.get("evidence", ""),
                Warning=link.get("warning", ""),
            )
            row.update({"From" + k: v for k, v in a.items()})
            row.update({"To" + k: v for k, v in b.items()})
            if a["DeviceID"] == "UNKNOWN" or b["DeviceID"] == "UNKNOWN":
                row["Status"] = "管理外対向・配線仕様は要確認"
            row["ConnectorPair"] = a["Connector"] + " → " + b["Connector"]
            if sa and sb:
                if sa["Media"] != sb["Media"]:
                    row["Status"] = "矛盾・両端の媒体不一致"
                elif not set(sa["Specification"].split("|")) & set(
                    sb["Specification"].split("|")
                ):
                    row["Status"] = "矛盾・両端の規格候補不一致"
                else:
                    row["Media"] = sa["Media"]
            # SFP compatibility describes possibilities, not installed cable grade,
            # category, color, patch route, length or operational speed.
            output[classification].append(row)
            seen[key] = row
    return dict(
        schema_version=1,
        status="UNVERIFIED",
        catalog_sha256=sha(encoded(catalog)),
        colors_sha256=sha(encoded(colors)),
        locations_sha256=sha(encoded(locations)),
        endpoint_observations=endpoint_observations,
        **output,
    )


def write(directory, report, *, check=lambda: None):
    from pathlib import Path

    root = Path(directory)
    if any(p.is_symlink() for p in (root, *root.parents)):
        raise CatalogError(
            "PHYSICAL_CABLE_OUTPUT", "保存先に symlink は使用できません。"
        )
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    columns = list(COLUMNS)
    if "cable_plan_sha256" in report:
        from .cable_plan import INPUTS, DERIVED

        columns.extend((*INPUTS, *DERIVED))
    for group in ("confirmed", "candidates"):
        raw = io.StringIO(newline="")
        writer = csv.DictWriter(raw, fieldnames=columns)
        writer.writeheader()
        writer.writerows(report[group])
        for suffix, format in (("csv", "csv"), ("md", "markdown")):
            check()
            output = io.BytesIO()
            write_report(
                io.BytesIO(raw.getvalue().encode()),
                output,
                input_format="csv",
                format=format,
                check=lambda _: check(),
            )
            atomic_write_bytes(
                root, root / f"physical-cables-{group}.{suffix}", output.getvalue()
            )
    check()
    atomic_write_bytes(root, root / "physical-cables.json", encoded(report))
