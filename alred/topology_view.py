"""Plain-text interactive view adapter for the shared draw.io placement.

This is not an authorization boundary. Callers must first resolve the complete
permitted input scope, then fix it to a generation. No source paths or raw config
are included. Browser consumers render text, never HTML or draw.io styles.
"""

from html import unescape
import re

from .render import TopologyLayout


_COLOR = re.compile(r"#[0-9a-fA-F]{6}\Z")


def _style(value):
    return dict(part.split("=", 1) for part in value.split(";") if "=" in part)


def _color(value, fallback):
    return value if isinstance(value, str) and _COLOR.fullmatch(value) else fallback


def _anchor(style, prefix):
    return {axis.lower(): float(style.get(prefix + axis, "0.5")) for axis in ("X", "Y")}


def _side(style, prefix):
    point = _anchor(style, prefix)
    if point["x"] == 0:
        return "left"
    if point["x"] == 1:
        return "right"
    return "top" if point["y"] == 0 else "bottom"


def interactive_view(layout: TopologyLayout):
    """Adapt the shared cells, preserving placement and physical endpoint IDs."""
    vertices = {str(c["id"]): c for c in layout.cells if c["kind"] == "vertex"}
    hosts = {str(ident): host for host, ident in layout.nodes.items()}
    interfaces = {str(ident): endpoint for endpoint, ident in layout.interfaces.items()}

    def owner(ident):
        seen = set()
        while ident in vertices:
            if ident in seen:
                raise ValueError("Cyclic topology placement")
            seen.add(ident)
            if ident in hosts:
                return hosts[ident]
            if ident in interfaces:
                return interfaces[ident][0]
            ident = str(vertices[ident].get("parent", "1"))
        return None

    nodes, edges = [], []
    # Parents precede children for React Flow, including later-created containers.
    pending = dict(vertices)
    emitted = set()
    while pending:
        ready = [
            ident
            for ident, c in pending.items()
            if str(c["parent"]) not in vertices or str(c["parent"]) in emitted
        ]
        if not ready:
            raise ValueError("Cyclic topology placement")
        for ident in ready:
            cell = pending.pop(ident)
            style = _style(cell["style"])
            host = owner(ident)
            endpoint = interfaces.get(ident)
            reference=vertices.get(str(layout.nodes.get(host,'')),{}).get('reference')
            # Preserve literal text. Only renderer-inserted line separators become
            # newlines; an uploaded HTML-looking hostname must remain inert text.
            label = unescape(str(cell["value"]).replace("<br>", "\n"))
            item = dict(
                id=ident,
                type="alredTopology",
                position=dict(x=cell["x"], y=cell["y"]),
                width=cell["width"],
                height=cell["height"],
                data=dict(
                    label=label,
                    hostname=host,
                    interface=endpoint[1] if endpoint else None,
                    kind="interface"
                    if endpoint
                    else "device"
                    if ident in hosts
                    else "label"
                    if host
                    else "group",
                    stroke=_color(style.get("strokeColor"), "#6a6e73"),
                    fill="transparent"
                    if style.get("fillColor") == "none"
                    else _color(style.get("fillColor"), "#ffffff"),
                    border=style.get("strokeColor") != "none",
                    **({'reference':reference} if reference else {}),
                ),
            )
            if str(cell["parent"]) in vertices:
                item["parentId"] = str(cell["parent"])
            nodes.append(item)
            emitted.add(ident)
    for cell in layout.cells:
        if cell["kind"] != "edge":
            continue
        style = _style(cell["style"])
        source, target = str(cell["source"]), str(cell["target"])
        if source not in vertices or target not in vertices:
            raise ValueError("Missing topology endpoint")
        edges.append(
            dict(
                id=str(cell["id"]),
                source=source,
                target=target,
                label=unescape(str(cell["value"]).replace("<br>", "\n")),
                sourceHandle=_side(style, "exit"),
                targetHandle=_side(style, "entry"),
                data=dict(
                    source_host=owner(source),
                    target_host=owner(target),
                    source_interface=interfaces.get(source, (None, None))[1],
                    target_interface=interfaces.get(target, (None, None))[1],
                    stroke=_color(style.get("strokeColor"), "#6a6e73"),
                    dashed=style.get("dashed") == "1",
                    width=int(style.get("strokeWidth", "1")),
                    dash_pattern=style.get("dashPattern", "5 5")
                    if style.get("dashed") == "1"
                    else None,
                    source_anchor=_anchor(style, "exit"),
                    target_anchor=_anchor(style, "entry"),
                    directed=style.get("endArrow", "none") != "none",
                ),
            )
        )
    return dict(
        schema_version=1,
        kind="TopologyView",
        title=layout.title,
        nodes=nodes,
        edges=edges,
    )
