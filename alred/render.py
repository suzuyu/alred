"""
Rendering helpers for containerlab YAML, Mermaid, Graphviz, draw.io, and Terraform.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from .constants import (
    DEFAULT_SITE_PRIORITY,
    DRAWIO_HOST,
    DRAWIO_LAYOUT,
    DRAWIO_MODEL_ATTRIBUTES,
    DRAWIO_STYLE_CONTAINER,
    DRAWIO_STYLE_DEVICE_CONTAINER,
    DRAWIO_STYLE_DEVICE_LABEL,
    DRAWIO_STYLE_EDGE,
    DRAWIO_STYLE_EDGE_DASHED_SUFFIX,
    DRAWIO_STYLE_LEAF_CONTAINER,
    DRAWIO_STYLE_NIC,
    DRAWIO_STYLE_NODE,
    DRAWIO_STYLE_NOTICE,
    DRAWIO_VERSION,
)


def get_site_priority(site: str, sites: Optional[Dict[str, Any]]) -> int:
    """
    Return numeric sort priority for a site. Unknown sites default to 1000.
    """
    if not sites:
        return DEFAULT_SITE_PRIORITY
    rule = sites.get(site)
    if not isinstance(rule, dict):
        return DEFAULT_SITE_PRIORITY
    return int(rule.get("priority", DEFAULT_SITE_PRIORITY))


def site_sort_key(site: str, sites: Optional[Dict[str, Any]]) -> tuple[int, bool, str]:
    """
    Return stable site sort key using priority, keeping default sites last.
    """
    return (get_site_priority(site, sites), site == "default", site)


def resolve_node_role_priority(
    node: str,
    role: str,
    roles: Dict[str, Any],
    detect_node_role_func: Callable[[str, Dict[str, Any]], str],
    get_role_priority_func: Callable[[str, Dict[str, Any]], int],
) -> int:
    """
    Return role priority for a node, falling back to hostname detection.

    containerlab group names are useful as display labels, but they may be
    short aliases such as "bgw" while roles.yaml defines "border-gateway".
    """
    if role in roles:
        return get_role_priority_func(role, roles)
    detected_role = detect_node_role_func(node, roles)
    return get_role_priority_func(detected_role, roles)


def grouped_role_sort_key(
    role: str,
    nodes: List[str],
    roles: Dict[str, Any],
    detect_node_role_func: Callable[[str, Dict[str, Any]], str],
    get_role_priority_func: Callable[[str, Dict[str, Any]], int],
) -> tuple[int, int, str]:
    """
    Return sort key for a displayed role group.
    """
    if role in roles:
        return (
            get_role_priority_func(role, roles),
            int(roles[role].get("layout_order", 99)),
            role,
        )
    priorities = [
        resolve_node_role_priority(node, role, roles, detect_node_role_func, get_role_priority_func)
        for node in nodes
    ]
    return (min(priorities, default=99), 99, role)


def render_clab_lines(
    rendered_links: List[Dict[str, Any]],
    nodes: Dict[str, Dict[str, Any]],
    include_nodes: bool,
) -> List[str]:
    """
    Render containerlab topology YAML lines.

    Args:
        rendered_links: Rendered links.
        nodes: topology.nodes definitions.
        include_nodes: Whether to include nodes.

    Returns:
        YAML lines.
    """
    lines: List[str] = []
    lines.append("topology:")

    if include_nodes:
        lines.append("  nodes:")
        for node_name, attrs in nodes.items():
            lines.append(f"    {node_name}:")
            lines.append(f'      kind: {attrs["kind"]}')
            if "mgmt-ipv4" in attrs:
                lines.append(f'      mgmt-ipv4: {attrs["mgmt-ipv4"]}')
            if "group" in attrs:
                lines.append(f'      group: {attrs["group"]}')
        lines.append("")

    lines.append("  links:")

    current_left_node = None
    for link in rendered_links:
        ep1, ep2 = link["endpoints"]
        left_node = ep1.split(":", 1)[0]

        if left_node != current_left_node:
            if current_left_node is not None:
                lines.append("")
            lines.append(f"    # {left_node}")
            current_left_node = left_node

        lines.append(f'    - endpoints: ["{ep1}", "{ep2}"]')

    return lines


def mermaid_safe_node_id(name: str) -> str:
    """
    Convert node name into Mermaid-safe identifier.

    Args:
        name: Raw node name.

    Returns:
        Mermaid-safe node id.
    """
    return re.sub(r"[^A-Za-z0-9_]", "_", name)


def graphviz_escape(value: str) -> str:
    """
    Escape a string for Graphviz DOT quoted labels.

    Args:
        value: Raw label text.

    Returns:
        Escaped label text.
    """
    return value.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n").replace('"', '\\"')


def link_diagnostic_label(link: Dict[str, Any], newline: str = "\n") -> str:
    """Return a concise, deterministic edge diagnostic label."""
    diagnostics = sorted(
        list(link.get("diagnostics", [])),
        key=lambda item: (str(item.get("code", "")), str(item.get("diagnostic_id", ""))),
    )
    parts: List[str] = []
    for item in diagnostics[:2]:
        marker = "⚠" if item.get("classification") in {"conflict", "warning"} else "?"
        detail = ""
        observed = item.get("observed_endpoint")
        configured = item.get("configured_endpoint")
        if observed and configured:
            observed_text = f"{observed['node']}:{observed['interface']}" if observed.get("interface") else observed["node"]
            configured_text = f"{configured['node']}:{configured['interface']}" if configured.get("interface") else configured["node"]
            detail = f" LLDP={observed_text} DESC={configured_text}"
        elif configured:
            configured_text = f"{configured['node']}:{configured['interface']}" if configured.get("interface") else configured["node"]
            detail = f" DESC→{configured_text}"
        classification = str(item.get("classification", "unknown")).upper()
        parts.append(
            f"{marker} {classification}: {item.get('code', 'LINK_DIAGNOSTIC')}{detail}"
        )
    if len(diagnostics) > 2:
        parts.append(f"+{len(diagnostics) - 2} more")
    return newline.join(parts)


def mermaid_escape_label(value: str) -> str:
    """Escape generated text placed inside a Mermaid quoted edge label."""
    return value.replace("&", "&amp;").replace('"', "&quot;").replace("|", "&#124;")


def drawio_modified_timestamp() -> str:
    """
    Build draw.io-compatible modified timestamp in UTC.

    Returns:
        Timestamp like 2026-04-05T12:34:56.789Z.
    """
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def build_mermaid_node_line(node_name: str, mgmt_ip: str = "") -> str:
    """
    Build Mermaid node line.

    Args:
        node_name: Node name.
        mgmt_ip: Optional management IP label.

    Returns:
        Mermaid node declaration line.
    """
    node_id = mermaid_safe_node_id(node_name)
    label = f"{node_name}<br/>mgmt: {mgmt_ip}" if mgmt_ip else node_name
    return f'  {node_id}["{label}"]'


def build_mermaid_node_line_with_label(node_name: str, address_value: str = "", address_label: str = "mgmt") -> str:
    """
    Build Mermaid node line with custom address label.

    Args:
        node_name: Node name.
        address_value: Optional address value.
        address_label: Label prefix such as mgmt or lo0.

    Returns:
        Mermaid node declaration line.
    """
    node_id = mermaid_safe_node_id(node_name)
    label = f"{node_name}<br/>{address_label}: {address_value}" if address_value else node_name
    return f'  {node_id}["{label}"]'


def build_mermaid_node_line_with_lines(node_name: str, lines: List[str]) -> str:
    """
    Build Mermaid node line with multiple label lines.

    Args:
        node_name: Node name.
        lines: Label lines, e.g. ["lo0: 10.0.0.1/32", "lo1: 10.0.1.1/32"].

    Returns:
        Mermaid node declaration line.
    """
    node_id = mermaid_safe_node_id(node_name)
    if not lines:
        return f'  {node_id}["{node_name}"]'
    label = f"{node_name}<br/>" + "<br/>".join(lines)
    return f'  {node_id}["{label}"]'


def build_mermaid_link_line(
    left_node: str,
    left_if: str,
    right_node: str,
    right_if: str,
    candidate: bool = False,
    evidence: str = "",
    label_override: str = "",
) -> str:
    """
    Build Mermaid edge line.

    Args:
        left_node: Left node.
        left_if: Left interface.
        right_node: Right node.
        right_if: Right interface.
        candidate: Whether candidate link.
        evidence: Optional evidence label.
        label_override: Optional full edge label.

    Returns:
        Mermaid edge line.
    """
    left_id = mermaid_safe_node_id(left_node)
    right_id = mermaid_safe_node_id(right_node)

    if candidate:
        label = label_override or (
            f"{left_if} ? {right_if}<br/>{evidence}"
            if evidence
            else f"{left_if} ? {right_if}"
        )
        return f'  {left_id} -.->|"{mermaid_escape_label(label)}"| {right_id}'

    label = label_override or f"{left_if} ↔ {right_if}"
    return f'  {left_id} -->|"{mermaid_escape_label(label)}"| {right_id}'


def render_mermaid_graph_lines(
    rendered_links: List[Dict[str, Any]],
    roles: Dict[str, Any],
    normalized_inventory_map: Dict[str, Dict[str, Any]],
    normalized_mgmt_ip_map: Dict[str, str],
    detect_node_role_func: Callable[[str, Dict[str, Any]], str],
    get_role_priority_func: Callable[[str, Dict[str, Any]], int],
    is_network_device_type_func: Callable[[str], bool],
    direction: str,
    group_by_role: bool,
    add_comments: bool,
    candidate_links: Optional[List[Dict[str, Any]]] = None,
    node_address_map: Optional[Dict[str, str]] = None,
    node_address_label_map: Optional[Dict[str, str]] = None,
    node_address_lines_map: Optional[Dict[str, List[str]]] = None,
    link_label_map: Optional[Dict[str, str]] = None,
    extra_node_names: Optional[List[str]] = None,
    node_role_map: Optional[Dict[str, str]] = None,
    node_site_map: Optional[Dict[str, str]] = None,
    sites: Optional[Dict[str, Any]] = None,
    group_by_site: bool = False,
) -> List[str]:
    """
    Render Mermaid graph lines.

    Args:
        rendered_links: Confirmed rendered links.
        roles: Role rules.
        normalized_inventory_map: Inventory lookup.
        normalized_mgmt_ip_map: Mgmt IP lookup.
        detect_node_role_func: Injected role detection function.
        get_role_priority_func: Injected role priority function.
        is_network_device_type_func: Injected device type checker.
        direction: Mermaid direction.
        group_by_role: Whether to use role subgraphs.
        group_by_site: Whether to use site subgraphs.
        add_comments: Whether to add comments by left node.
        candidate_links: Optional candidate links.
        node_address_map: Optional node -> displayed address map.
        node_address_label_map: Optional node -> address label map.
        node_address_lines_map: Optional node -> multiple address label lines.
        link_label_map: Optional link label override map.
        extra_node_names: Optional standalone nodes to include.
        node_role_map: Optional node -> role/group override map.
        node_site_map: Optional node -> site/domain override map.
    Returns:
        Mermaid graph lines without markdown fences.
    """
    node_names = set()

    for link in rendered_links:
        ep1, ep2 = link["endpoints"]
        node_names.add(ep1.split(":", 1)[0])
        node_names.add(ep2.split(":", 1)[0])

    if candidate_links:
        for link in candidate_links:
            ep1, ep2 = link["endpoints"]
            node_names.add(ep1.split(":", 1)[0])
            node_names.add(ep2.split(":", 1)[0])

    for node in extra_node_names or []:
        node_names.add(node)

    def resolve_node_role(node: str) -> str:
        return (node_role_map or {}).get(node) or detect_node_role_func(node, roles)

    def resolve_node_site(node: str) -> str:
        return (node_site_map or {}).get(node) or "default"

    def render_node_line(node: str) -> str:
        host_info = normalized_inventory_map.get(node, {})
        if host_info.get('_boundary_reference'):
            label=host_info['_boundary_reference']['label']
            from html import escape
            label=escape(label).replace('|','&#124;').replace('\n','<br>')
            shape='{{' if host_info['_boundary_reference']['kind']=='cloud' else '['
            close='}}' if shape=='{{' else ']'
            return f'  {mermaid_safe_node_id(node)}{shape}"{label}"{close}'
        device_type = str(host_info.get("device_type", "unknown"))
        address_value = ""
        address_label = "mgmt"
        if is_network_device_type_func(device_type):
            if node_address_lines_map and node in node_address_lines_map:
                return build_mermaid_node_line_with_lines(node, node_address_lines_map[node])
            address_value = (node_address_map or normalized_mgmt_ip_map).get(node, "")
            address_label = (node_address_label_map or {}).get(node, "mgmt")
        return build_mermaid_node_line_with_label(node, address_value, address_label)

    sorted_nodes = sorted(
        node_names,
        key=lambda n: (
            site_sort_key(resolve_node_site(n), sites),
            resolve_node_role_priority(n, resolve_node_role(n), roles, detect_node_role_func, get_role_priority_func),
            n,
        ),
    )

    lines: List[str] = []
    lines.append(f"graph {direction}")

    if group_by_site:
        site_to_nodes: Dict[str, List[str]] = {}
        for node in sorted_nodes:
            site_to_nodes.setdefault(resolve_node_site(node), []).append(node)

        for site, site_nodes in sorted(site_to_nodes.items(), key=lambda x: site_sort_key(x[0], sites)):
            site_graph_name = mermaid_safe_node_id(f"site_{site}")
            lines.append(f"  subgraph {site_graph_name}[{site}]")

            if group_by_role:
                role_to_nodes: Dict[str, List[str]] = {}
                for node in site_nodes:
                    role_to_nodes.setdefault(resolve_node_role(node), []).append(node)
                for role, role_nodes in sorted(
                    role_to_nodes.items(),
                    key=lambda x: grouped_role_sort_key(
                        x[0],
                        x[1],
                        roles,
                        detect_node_role_func,
                        get_role_priority_func,
                    ),
                ):
                    role_graph_name = mermaid_safe_node_id(f"{site}_{role}")
                    lines.append(f"    subgraph {role_graph_name}[{role}]")
                    for node in role_nodes:
                        lines.append("  " + render_node_line(node))
                    lines.append("    end")
            else:
                for node in site_nodes:
                    lines.append(render_node_line(node))
            lines.append("  end")
    elif group_by_role:
        role_to_nodes: Dict[str, List[str]] = {}
        for node in sorted_nodes:
            role = resolve_node_role(node)
            role_to_nodes.setdefault(role, []).append(node)

        for role, nodes in sorted(
            role_to_nodes.items(),
            key=lambda x: grouped_role_sort_key(
                x[0],
                x[1],
                roles,
                detect_node_role_func,
                get_role_priority_func,
            ),
        ):
            subgraph_name = role.replace("-", "_")
            lines.append(f"  subgraph {subgraph_name}[{role}]")
            for node in nodes:
                lines.append(render_node_line(node))
            lines.append("  end")
    else:
        for node in sorted_nodes:
            lines.append(render_node_line(node))

    lines.append("")

    current_left_node = None
    edge_index = 0
    for link in rendered_links:
        ep1, ep2 = link["endpoints"]
        left_node, left_if = ep1.split(":", 1)
        right_node, right_if = ep2.split(":", 1)

        if add_comments and left_node != current_left_node:
            if current_left_node is not None:
                lines.append("")
            lines.append(f"  %% {left_node}")
            current_left_node = left_node

        link_key = f"{left_node}|{left_if}|{right_node}|{right_if}"
        label_override = (link_label_map or {}).get(link_key, "")
        diagnostic_label = link_diagnostic_label(link, "<br/>")
        if diagnostic_label:
            label_override = (
                f"{label_override}<br/>{diagnostic_label}"
                if label_override
                else f"{left_if} ↔ {right_if}<br/>{diagnostic_label}"
            )
        lines.append(
            build_mermaid_link_line(
                left_node,
                left_if,
                right_node,
                right_if,
                candidate=False,
                label_override=label_override,
            )
        )
        diagnostic_state = str(link.get("diagnostic_state", ""))
        if diagnostic_state == "conflict":
            lines.append(
                f"  linkStyle {edge_index} stroke:#dc2626,stroke-width:3px,color:#b91c1c"
            )
        elif diagnostic_state == "warning":
            lines.append(
                f"  linkStyle {edge_index} stroke:#d97706,stroke-width:2px,color:#b45309"
            )
        elif diagnostic_state == "unknown":
            lines.append(
                f"  linkStyle {edge_index} stroke:#d97706,stroke-width:2px,stroke-dasharray:2 4,color:#b45309"
            )
        edge_index += 1

    if candidate_links:
        lines.append("")
        lines.append("  %% candidate links")
        for link in candidate_links:
            ep1, ep2 = link["endpoints"]
            left_node, left_if = ep1.split(":", 1)
            right_node, right_if = ep2.split(":", 1)
            evidence = link.get("evidence", "")
            link_key = f"{left_node}|{left_if}|{right_node}|{right_if}"
            label_override = str(link.get("label", "")) or (
                link_label_map or {}
            ).get(link_key, "")
            diagnostic_label = link_diagnostic_label(link, "<br/>")
            if diagnostic_label:
                base_label = label_override or f"{left_if} ? {right_if}"
                label_override = f"{base_label}<br/>{diagnostic_label}"
            lines.append(
                build_mermaid_link_line(
                    left_node,
                    left_if,
                    right_node,
                    right_if,
                    candidate=True,
                    evidence=evidence,
                    label_override=label_override,
                )
            )
            diagnostic_state = str(link.get("diagnostic_state", ""))
            if diagnostic_state == "conflict":
                lines.append(
                    f"  linkStyle {edge_index} stroke:#dc2626,stroke-width:3px,color:#b91c1c"
                )
            elif diagnostic_state == "warning":
                lines.append(
                    f"  linkStyle {edge_index} stroke:#d97706,stroke-width:2px,color:#b45309"
                )
            elif diagnostic_state == "unknown":
                lines.append(
                    f"  linkStyle {edge_index} stroke:#d97706,stroke-width:2px,stroke-dasharray:2 4,color:#b45309"
                )
            edge_index += 1

    return lines


def render_mermaid_markdown_lines(
    rendered_links: List[Dict[str, Any]],
    roles: Dict[str, Any],
    normalized_inventory_map: Dict[str, Dict[str, Any]],
    normalized_mgmt_ip_map: Dict[str, str],
    detect_node_role_func: Callable[[str, Dict[str, Any]], str],
    get_role_priority_func: Callable[[str, Dict[str, Any]], int],
    is_network_device_type_func: Callable[[str], bool],
    direction: str,
    group_by_role: bool,
    add_comments: bool,
    title: str,
    candidate_links: Optional[List[Dict[str, Any]]] = None,
    node_address_map: Optional[Dict[str, str]] = None,
    node_address_label_map: Optional[Dict[str, str]] = None,
    node_address_lines_map: Optional[Dict[str, List[str]]] = None,
    link_label_map: Optional[Dict[str, str]] = None,
    extra_node_names: Optional[List[str]] = None,
    node_role_map: Optional[Dict[str, str]] = None,
    node_site_map: Optional[Dict[str, str]] = None,
    sites: Optional[Dict[str, Any]] = None,
    group_by_site: bool = False,
) -> List[str]:
    """
    Render Markdown lines containing Mermaid fenced block.

    Args:
        rendered_links: Confirmed rendered links.
        roles: Role rules.
        normalized_inventory_map: Inventory lookup.
        normalized_mgmt_ip_map: Mgmt IP lookup.
        detect_node_role_func: Injected role detection function.
        get_role_priority_func: Injected role priority function.
        is_network_device_type_func: Injected device type checker.
        direction: Mermaid direction.
        group_by_role: Whether to use subgraphs.
        group_by_site: Whether to use site subgraphs.
        add_comments: Whether to add comments.
        title: Markdown title.
        candidate_links: Optional candidate links.
        node_address_map: Optional node -> displayed address map.
        node_address_label_map: Optional node -> address label map.
        node_address_lines_map: Optional node -> multiple address label lines.
        link_label_map: Optional link label override map.
        extra_node_names: Optional standalone nodes to include.
        node_role_map: Optional node -> role/group override map.
        node_site_map: Optional node -> site/domain override map.
        sites: Optional site rules.

    Returns:
        Markdown lines.
    """
    graph_lines = render_mermaid_graph_lines(
        rendered_links=rendered_links,
        roles=roles,
        normalized_inventory_map=normalized_inventory_map,
        normalized_mgmt_ip_map=normalized_mgmt_ip_map,
        detect_node_role_func=detect_node_role_func,
        get_role_priority_func=get_role_priority_func,
        is_network_device_type_func=is_network_device_type_func,
        direction=direction,
        group_by_role=group_by_role,
        group_by_site=group_by_site,
        add_comments=add_comments,
        candidate_links=candidate_links,
        node_address_map=node_address_map,
        node_address_label_map=node_address_label_map,
        node_address_lines_map=node_address_lines_map,
        link_label_map=link_label_map,
        extra_node_names=extra_node_names,
        node_role_map=node_role_map,
        node_site_map=node_site_map,
        sites=sites,
    )

    lines: List[str] = []
    lines.append(f"# {title}")
    lines.append("")
    lines.append("```mermaid")
    lines.extend(graph_lines)
    lines.append("```")

    return lines


def render_graphviz_dot_lines(
    rendered_links: List[Dict[str, Any]],
    roles: Dict[str, Any],
    normalized_inventory_map: Dict[str, Dict[str, Any]],
    normalized_mgmt_ip_map: Dict[str, str],
    detect_node_role_func: Callable[[str, Dict[str, Any]], str],
    get_role_priority_func: Callable[[str, Dict[str, Any]], int],
    is_network_device_type_func: Callable[[str], bool],
    direction: str,
    group_by_role: bool,
    add_comments: bool,
    title: str,
    candidate_links: Optional[List[Dict[str, Any]]] = None,
    node_address_map: Optional[Dict[str, str]] = None,
    node_address_label_map: Optional[Dict[str, str]] = None,
    node_address_lines_map: Optional[Dict[str, List[str]]] = None,
    link_label_map: Optional[Dict[str, str]] = None,
    node_role_map: Optional[Dict[str, str]] = None,
    node_site_map: Optional[Dict[str, str]] = None,
    sites: Optional[Dict[str, Any]] = None,
    group_by_site: bool = False,
) -> List[str]:
    """
    Render Graphviz DOT lines.

    Args:
        rendered_links: Confirmed rendered links.
        roles: Role rules.
        normalized_inventory_map: Inventory lookup.
        normalized_mgmt_ip_map: Mgmt IP lookup.
        detect_node_role_func: Injected role detection function.
        get_role_priority_func: Injected role priority function.
        is_network_device_type_func: Injected device type checker.
        direction: Diagram direction.
        group_by_role: Whether to use role clusters.
        group_by_site: Whether to use site clusters.
        add_comments: Whether to add comments.
        title: Graph label shown at top.
        candidate_links: Optional candidate links.
        node_address_map: Optional node -> displayed address map.
        node_address_label_map: Optional node -> address label map.
        node_address_lines_map: Optional node -> multiple address label lines.
        link_label_map: Optional link label override map.
        node_role_map: Optional node -> role/group override map.
        node_site_map: Optional node -> site/domain override map.
        sites: Optional site rules.

    Returns:
        DOT lines.
    """
    rankdir_map = {
        "TD": "TB",
        "BT": "BT",
        "LR": "LR",
        "RL": "RL",
    }
    rankdir = rankdir_map.get(direction, "TB")

    node_names = set()

    for link in rendered_links:
        ep1, ep2 = link["endpoints"]
        node_names.add(ep1.split(":", 1)[0])
        node_names.add(ep2.split(":", 1)[0])

    if candidate_links:
        for link in candidate_links:
            ep1, ep2 = link["endpoints"]
            node_names.add(ep1.split(":", 1)[0])
            node_names.add(ep2.split(":", 1)[0])

    def resolve_node_role(node: str) -> str:
        return (node_role_map or {}).get(node) or detect_node_role_func(node, roles)

    def resolve_node_site(node: str) -> str:
        return (node_site_map or {}).get(node) or "default"

    sorted_nodes = sorted(
        node_names,
        key=lambda n: (
            site_sort_key(resolve_node_site(n), sites),
            resolve_node_role_priority(n, resolve_node_role(n), roles, detect_node_role_func, get_role_priority_func),
            n,
        ),
    )

    all_links = list(rendered_links) + list(candidate_links or [])
    directed_graph = any(bool(link.get("directed")) for link in all_links)
    lines: List[str] = []
    lines.append("digraph topology {" if directed_graph else "graph topology {")
    lines.append(f'  label="{graphviz_escape(title)}";')
    lines.append('  labelloc="t";')
    lines.append('  rankdir="%s";' % rankdir)
    lines.append('  graph [fontname="Helvetica"];')
    lines.append('  node [shape=box, style="rounded", fontname="Helvetica"];')
    lines.append('  edge [fontname="Helvetica"];')
    lines.append("")

    def build_node_label(node: str) -> str:
        host_info = normalized_inventory_map.get(node, {})
        device_type = str(host_info.get("device_type", "unknown"))
        label_lines = [node]
        if is_network_device_type_func(device_type):
            if node_address_lines_map and node in node_address_lines_map:
                label_lines.extend(node_address_lines_map[node])
            else:
                address_value = (node_address_map or normalized_mgmt_ip_map).get(node, "")
                address_label = (node_address_label_map or {}).get(node, "mgmt")
                if address_value:
                    label_lines.append(f"{address_label}: {address_value}")
        return graphviz_escape("\n".join(label_lines))

    if group_by_site:
        site_to_nodes: Dict[str, List[str]] = {}
        for node in sorted_nodes:
            site_to_nodes.setdefault(resolve_node_site(node), []).append(node)

        for site, site_nodes in sorted(site_to_nodes.items(), key=lambda x: site_sort_key(x[0], sites)):
            site_cluster_name = mermaid_safe_node_id(f"site_{site}")
            lines.append(f"  subgraph cluster_{site_cluster_name} {{")
            lines.append(f'    label="{graphviz_escape(site)}";')
            lines.append('    style="rounded";')

            if group_by_role:
                role_to_nodes: Dict[str, List[str]] = {}
                for node in site_nodes:
                    role_to_nodes.setdefault(resolve_node_role(node), []).append(node)
                for role, nodes in sorted(
                    role_to_nodes.items(),
                    key=lambda x: grouped_role_sort_key(
                        x[0],
                        x[1],
                        roles,
                        detect_node_role_func,
                        get_role_priority_func,
                    ),
                ):
                    role_cluster_name = mermaid_safe_node_id(f"{site}_{role}")
                    lines.append(f"    subgraph cluster_{role_cluster_name} {{")
                    lines.append(f'      label="{graphviz_escape(role)}";')
                    for node in nodes:
                        node_id = mermaid_safe_node_id(node)
                        lines.append(f'      {node_id} [label="{build_node_label(node)}"];')
                    lines.append("    }")
            else:
                for node in site_nodes:
                    node_id = mermaid_safe_node_id(node)
                    lines.append(f'    {node_id} [label="{build_node_label(node)}"];')
            lines.append("  }")
    elif group_by_role:
        role_to_nodes: Dict[str, List[str]] = {}
        for node in sorted_nodes:
            role = resolve_node_role(node)
            role_to_nodes.setdefault(role, []).append(node)

        for role, nodes in sorted(
            role_to_nodes.items(),
            key=lambda x: grouped_role_sort_key(
                x[0],
                x[1],
                roles,
                detect_node_role_func,
                get_role_priority_func,
            ),
        ):
            cluster_name = mermaid_safe_node_id(role)
            lines.append(f"  subgraph cluster_{cluster_name} {{")
            lines.append(f'    label="{graphviz_escape(role)}";')
            for node in nodes:
                node_id = mermaid_safe_node_id(node)
                lines.append(f'    {node_id} [label="{build_node_label(node)}"];')
            lines.append("  }")
    else:
        for node in sorted_nodes:
            node_id = mermaid_safe_node_id(node)
            lines.append(f'  {node_id} [label="{build_node_label(node)}"];')

    lines.append("")

    current_left_node = None
    for link in rendered_links:
        ep1, ep2 = link["endpoints"]
        left_node, left_if = ep1.split(":", 1)
        right_node, right_if = ep2.split(":", 1)
        left_id = mermaid_safe_node_id(left_node)
        right_id = mermaid_safe_node_id(right_node)

        if add_comments and left_node != current_left_node:
            if current_left_node is not None:
                lines.append("")
            lines.append(f"  // {left_node}")
            current_left_node = left_node

        link_key = f"{left_node}|{left_if}|{right_node}|{right_if}"
        label = (link_label_map or {}).get(link_key, "") or f"{left_if} ↔ {right_if}"
        diagnostic_label = link_diagnostic_label(link)
        if diagnostic_label:
            label = f"{label}\n{diagnostic_label}"
        operator = "->" if directed_graph else "--"
        direction_attr = "" if link.get("directed") else ", dir=none" if directed_graph else ""
        diagnostic_state = str(link.get("diagnostic_state", ""))
        diagnostic_attrs = ""
        if diagnostic_state == "conflict":
            diagnostic_attrs = ', color="#dc2626", fontcolor="#b91c1c", penwidth=3'
        elif diagnostic_state == "warning":
            diagnostic_attrs = ', color="#d97706", fontcolor="#b45309", penwidth=2'
        elif diagnostic_state == "unknown":
            diagnostic_attrs = ', color="#d97706", fontcolor="#b45309", penwidth=2, style=dotted'
        lines.append(
            f'  {left_id} {operator} {right_id} '
            f'[label="{graphviz_escape(label)}"{diagnostic_attrs}{direction_attr}];'
        )

    if candidate_links:
        lines.append("")
        lines.append("  // candidate links")
        for link in candidate_links:
            ep1, ep2 = link["endpoints"]
            left_node, left_if = ep1.split(":", 1)
            right_node, right_if = ep2.split(":", 1)
            evidence = str(link.get("evidence", "")).strip()
            link_key = f"{left_node}|{left_if}|{right_node}|{right_if}"
            label = str(link.get("label", "")) or (
                link_label_map or {}
            ).get(link_key, "") or f"{left_if} ? {right_if}"
            if evidence:
                label = f"{label}\n{evidence}"
            diagnostic_label = link_diagnostic_label(link)
            if diagnostic_label:
                label = f"{label}\n{diagnostic_label}"
            left_id = mermaid_safe_node_id(left_node)
            right_id = mermaid_safe_node_id(right_node)
            operator = "->" if directed_graph else "--"
            direction_attr = "" if link.get("directed") else ", dir=none" if directed_graph else ""
            diagnostic_state = str(link.get("diagnostic_state", ""))
            color = (
                "#dc2626"
                if diagnostic_state == "conflict"
                else "#d97706"
                if diagnostic_state in {"warning", "unknown"}
                else "gray50"
            )
            fontcolor = (
                ', fontcolor="#b91c1c", penwidth=3'
                if diagnostic_state == "conflict"
                else ', fontcolor="#b45309", penwidth=2'
                if diagnostic_state in {"warning", "unknown"}
                else ""
            )
            edge_style = "dotted" if diagnostic_state == "unknown" else "dashed"
            lines.append(
                f'  {left_id} {operator} {right_id} '
                f'[label="{graphviz_escape(label)}", style={edge_style}, color="{color}"{fontcolor}{direction_attr}];'
            )

    lines.append("}")
    return lines


@dataclass(frozen=True)
class TopologyLayout:
    """Shared, pre-XML placement. Cell IDs are local to this layout, not device IDs."""

    title: str
    cells: tuple[Dict[str, Any], ...]
    nodes: Dict[str, str]
    interfaces: Dict[tuple[str, str], str]


def build_topology_layout(
    rendered_links: List[Dict[str, Any]],
    roles: Dict[str, Any],
    normalized_inventory_map: Dict[str, Dict[str, Any]],
    normalized_mgmt_ip_map: Dict[str, str],
    detect_node_role_func: Callable[[str, Dict[str, Any]], str],
    get_role_priority_func: Callable[[str, Dict[str, Any]], int],
    is_network_device_type_func: Callable[[str], bool],
    direction: str,
    group_by_role: bool,
    add_comments: bool,
    title: str,
    candidate_links: Optional[List[Dict[str, Any]]] = None,
    extra_node_names: Optional[List[str]] = None,
    node_address_map: Optional[Dict[str, str]] = None,
    node_address_label_map: Optional[Dict[str, str]] = None,
    node_address_lines_map: Optional[Dict[str, List[str]]] = None,
    link_label_map: Optional[Dict[str, str]] = None,
    node_interface_label_map: Optional[Dict[str, str]] = None,
    node_role_map: Optional[Dict[str, str]] = None,
    node_site_map: Optional[Dict[str, str]] = None,
    node_layout_rank_map: Optional[Dict[str, int]] = None,
    sites: Optional[Dict[str, Any]] = None,
    group_by_site: bool = False,
    align_role_nodes_with_direction: bool = False,
    page_notice: str = "",
) -> TopologyLayout:
    """
    Build the shared topology placement before XML serialization.

    Args:
        rendered_links: Confirmed rendered links.
        roles: Role rules.
        normalized_inventory_map: Inventory lookup.
        normalized_mgmt_ip_map: Mgmt IP lookup.
        detect_node_role_func: Injected role detection function.
        get_role_priority_func: Injected role priority function.
        is_network_device_type_func: Injected device type checker.
        direction: Diagram direction.
        group_by_role: Whether to use role containers.
        add_comments: Whether to add section comments.
        title: Diagram title.
        candidate_links: Optional candidate links.
        extra_node_names: Optional standalone nodes to include.
        node_address_map: Optional node -> displayed address map.
        node_address_label_map: Optional node -> address label map.
        node_address_lines_map: Optional node -> multiple address label lines.
        link_label_map: Optional link label override map.
        node_interface_label_map: Optional "node|interface" -> displayed NIC label map.
        node_role_map: Optional node -> role/group override map.
        node_site_map: Optional node -> site/domain override map.
        node_layout_rank_map: Optional node -> layout rank override map.
        sites: Optional site rules.
        group_by_site: Whether to use site containers.
        align_role_nodes_with_direction: Whether nodes within one role follow
            the page direction instead of the normal cross-axis role layout.
        page_notice: Optional warning text rendered at the top of the page.

    Returns:
        Shared cells and host/interface identity mappings.
    """
    del add_comments

    all_links = list(rendered_links)
    if candidate_links:
        all_links.extend(candidate_links)

    node_names = set()
    for link in all_links:
        ep1, ep2 = link["endpoints"]
        node_names.add(ep1.split(":", 1)[0])
        node_names.add(ep2.split(":", 1)[0])
    node_names.update(extra_node_names or [])

    def resolve_node_role(node: str) -> str:
        return (node_role_map or {}).get(node) or detect_node_role_func(node, roles)

    def resolve_node_site(node: str) -> str:
        return (node_site_map or {}).get(node) or "default"

    sorted_nodes = sorted(
        node_names,
        key=lambda n: (
            site_sort_key(resolve_node_site(n), sites),
            resolve_node_role_priority(n, resolve_node_role(n), roles, detect_node_role_func, get_role_priority_func),
            n,
        ),
    )

    origin_x = int(DRAWIO_LAYOUT["origin_x"])
    origin_y = int(DRAWIO_LAYOUT["origin_y"])
    node_width = int(DRAWIO_LAYOUT["node_width"])
    node_height = int(DRAWIO_LAYOUT["node_height"])
    node_gap_x = int(DRAWIO_LAYOUT["node_gap_x"])
    node_gap_y = int(DRAWIO_LAYOUT["node_gap_y"])
    container_padding = int(DRAWIO_LAYOUT["container_padding"])
    container_header = int(DRAWIO_LAYOUT["container_header"])
    container_gap = int(DRAWIO_LAYOUT["container_gap"])
    nic_top_gap = int(DRAWIO_LAYOUT["nic_top_gap"])
    nic_box_width = int(DRAWIO_LAYOUT["nic_box_width"])
    nic_box_height = int(DRAWIO_LAYOUT["nic_box_height"])
    nic_box_gap = int(DRAWIO_LAYOUT["nic_box_gap"])

    node_role_map = {node: resolve_node_role(node) for node in sorted_nodes}
    node_site_map = {node: resolve_node_site(node) for node in sorted_nodes}
    node_role_priority_map = {
        node: resolve_node_role_priority(
            node,
            node_role_map[node],
            roles,
            detect_node_role_func,
            get_role_priority_func,
        )
        for node in sorted_nodes
    }
    role_priority_map = {
        role: min(
            node_role_priority_map[node]
            for node in sorted_nodes
            if node_role_map[node] == role
        )
        for role in {node_role_map[node] for node in sorted_nodes}
    }
    horizontal = direction in {"LR", "RL"}
    leaf_roles = sorted(
        [role for role in set(node_role_map.values()) if "leaf" in role.lower()],
        key=lambda role: (role_priority_map.get(role, 9999), role),
    )
    primary_leaf_role = leaf_roles[0] if leaf_roles else None
    leaf_priority = role_priority_map.get(primary_leaf_role, 9999)
    node_is_network_device_map = {}
    for node in sorted_nodes:
        host_info = normalized_inventory_map.get(node, {})
        device_type = str(host_info.get("device_type", "unknown"))
        node_is_network_device_map[node] = is_network_device_type_func(device_type)
    adjacency_map: Dict[str, List[str]] = {node: [] for node in sorted_nodes}
    node_interfaces_map: Dict[str, List[str]] = {node: [] for node in sorted_nodes}
    node_interface_side_map: Dict[tuple[str, str], str] = {}

    def infer_interface_side(node_name: str, peer_name: str) -> str:
        node_site_priority = get_site_priority(node_site_map.get(node_name, "default"), sites)
        peer_site_priority = get_site_priority(node_site_map.get(peer_name, "default"), sites)
        if node_site_priority != peer_site_priority:
            if horizontal:
                return "left" if peer_site_priority < node_site_priority else "right"
            return "top" if peer_site_priority < node_site_priority else "bottom"

        node_priority = node_role_priority_map.get(node_name, 9999)
        peer_priority = node_role_priority_map.get(peer_name, 9999)
        if horizontal:
            return "left" if peer_priority < node_priority else "right"
        return "top" if peer_priority < node_priority else "bottom"

    for link in all_links:
        ep1, ep2 = link["endpoints"]
        left_node = ep1.split(":", 1)[0]
        right_node = ep2.split(":", 1)[0]
        adjacency_map.setdefault(left_node, []).append(right_node)
        adjacency_map.setdefault(right_node, []).append(left_node)
        left_if = ep1.split(":", 1)[1]
        right_if = ep2.split(":", 1)[1]
        if left_if and left_if not in node_interfaces_map.setdefault(left_node, []):
            node_interfaces_map[left_node].append(left_if)
            node_interface_side_map[(left_node, left_if)] = infer_interface_side(left_node, right_node)
        if right_if and right_if not in node_interfaces_map.setdefault(right_node, []):
            node_interfaces_map[right_node].append(right_if)
            node_interface_side_map[(right_node, right_if)] = infer_interface_side(right_node, left_node)

    def build_node_value(node: str) -> str:
        host_info = normalized_inventory_map.get(node, {})
        if host_info.get('_boundary_reference'):
            from html import escape
            return escape(host_info['_boundary_reference']['label']).replace('\n','<br>')
        device_type = str(host_info.get("device_type", "unknown"))
        lines = [node]
        if node_address_lines_map and node in node_address_lines_map:
            lines.extend(node_address_lines_map[node])
        elif is_network_device_type_func(device_type):
            address_value = (node_address_map or normalized_mgmt_ip_map).get(node, "")
            address_label = (node_address_label_map or {}).get(node, "mgmt")
            if address_value:
                lines.append(f"{address_label}: {address_value}")
        return "<br>".join(lines)

    def get_node_content_height(node: str) -> int:
        line_count = max(build_node_value(node).count("<br>") + 1, 1)
        return max(node_height, 28 + max(line_count - 1, 0) * 20)

    cell_specs: List[Dict[str, Any]] = []
    node_id_map: Dict[str, str] = {}
    node_geometry_map: Dict[str, Dict[str, Any]] = {}
    nic_id_map: Dict[tuple[str, str], str] = {}
    next_id = 2

    def alloc_id() -> str:
        nonlocal next_id
        next_id += 1
        return str(next_id)

    def add_node(node: str, x: int, y: int, parent_id: str = "1") -> None:
        reference=normalized_inventory_map.get(node,{}).get('_boundary_reference')
        if node_interfaces_map.get(node):
            node_id = alloc_id()
            node_id_map[node] = node_id
            footprint_height = get_node_footprint_height(node)
            footprint_width = get_node_footprint_width(node)
            interfaces = node_interfaces_map.get(node, [])
            top_count = sum(1 for iface in interfaces if node_interface_side_map.get((node, iface)) == "top")
            bottom_count = sum(1 for iface in interfaces if node_interface_side_map.get((node, iface)) == "bottom")
            left_count = sum(1 for iface in interfaces if node_interface_side_map.get((node, iface)) == "left")
            right_count = sum(1 for iface in interfaces if node_interface_side_map.get((node, iface)) == "right")
            top_extra = nic_box_height if top_count else 0
            bottom_extra = nic_box_height if bottom_count else 0
            left_extra = nic_box_width + nic_top_gap if left_count else 0
            right_extra = nic_box_width + nic_top_gap if right_count else 0
            content_x = left_extra
            content_y = top_extra
            content_width = max(footprint_width - left_extra - right_extra, node_width)
            content_height = max(footprint_height - top_extra - bottom_extra, get_node_content_height(node))
            node_geometry_map[node] = {
                "parent": parent_id,
                "x": x,
                "y": y,
                "width": footprint_width,
                "height": footprint_height,
                "container_id": node_id,
                "content_x": content_x,
                "content_y": content_y,
                "content_width": content_width,
                "content_height": content_height,
            }
            cell_specs.append(
                {
                    "kind": "vertex",
                    "id": node_id,
                    "value": "",
                    "style": DRAWIO_STYLE_DEVICE_CONTAINER,
                    "parent": parent_id,
                    "x": x,
                    "y": y,
                    "width": footprint_width,
                    "height": footprint_height,
                    **({'reference':reference} if reference else {}),
                }
            )
            label_id = alloc_id()
            cell_specs.append(
                {
                    "kind": "vertex",
                    "id": label_id,
                    "value": build_node_value(node),
                    "style": DRAWIO_STYLE_DEVICE_LABEL,
                    "parent": str(node_id),
                    "x": content_x,
                    "y": content_y,
                    "width": content_width,
                    "height": content_height,
                }
            )
            add_nic_boxes_for_node(node)
            return

        node_id = alloc_id()
        node_id_map[node] = node_id
        node_geometry_map[node] = {
            "parent": parent_id,
                "x": x,
                "y": y,
                "width": node_width,
                "height": get_node_content_height(node),
                "container_id": node_id,
            }
        cell_specs.append(
            {
                "kind": "vertex",
                "id": node_id,
                "value": build_node_value(node),
                "style": DRAWIO_STYLE_NODE + ('shape=cloud;' if reference and reference['kind']=='cloud' else ''),
                "parent": parent_id,
                "x": x,
                "y": y,
                "width": node_width,
                "height": get_node_content_height(node),
                **({'reference':reference} if reference else {}),
            }
        )

    def get_node_footprint_height(node: str) -> int:
        base_content_height = get_node_content_height(node)
        if not node_interfaces_map.get(node):
            return base_content_height
        interfaces = node_interfaces_map.get(node, [])
        top_count = sum(1 for iface in interfaces if node_interface_side_map.get((node, iface)) == "top")
        bottom_count = sum(1 for iface in interfaces if node_interface_side_map.get((node, iface)) == "bottom")
        left_count = sum(1 for iface in interfaces if node_interface_side_map.get((node, iface)) == "left")
        right_count = sum(1 for iface in interfaces if node_interface_side_map.get((node, iface)) == "right")
        vertical_extra = 0
        if top_count:
            vertical_extra += nic_top_gap + nic_box_height
        if bottom_count:
            vertical_extra += nic_top_gap + nic_box_height
        side_column_height = 0
        if left_count:
            side_column_height = max(side_column_height, nic_top_gap + left_count * nic_box_height + max(left_count - 1, 0) * nic_box_gap)
        if right_count:
            side_column_height = max(side_column_height, nic_top_gap + right_count * nic_box_height + max(right_count - 1, 0) * nic_box_gap)
        return max(base_content_height + vertical_extra, base_content_height + side_column_height)

    def get_node_footprint_width(node: str) -> int:
        if not node_interfaces_map.get(node):
            return node_width
        interfaces = node_interfaces_map.get(node, [])
        top_count = sum(1 for iface in interfaces if node_interface_side_map.get((node, iface)) == "top")
        bottom_count = sum(1 for iface in interfaces if node_interface_side_map.get((node, iface)) == "bottom")
        left_count = sum(1 for iface in interfaces if node_interface_side_map.get((node, iface)) == "left")
        right_count = sum(1 for iface in interfaces if node_interface_side_map.get((node, iface)) == "right")

        row_width = 0
        if top_count:
            row_width = max(row_width, top_count * nic_box_width + max(top_count - 1, 0) * nic_box_gap)
        if bottom_count:
            row_width = max(row_width, bottom_count * nic_box_width + max(bottom_count - 1, 0) * nic_box_gap)
        center_width = max(node_width, row_width)
        left_extra = nic_box_width + nic_top_gap if left_count else 0
        right_extra = nic_box_width + nic_top_gap if right_count else 0
        return max(center_width + left_extra + right_extra, node_width)

    def add_nic_boxes_for_node(node: str) -> None:
        if not node_interfaces_map.get(node):
            return
        geom = node_geometry_map.get(node)
        if not geom:
            return
        interfaces = node_interfaces_map.get(node, [])
        parent_id = str(geom["container_id"])

        grouped_interfaces = {
            "top": [iface for iface in interfaces if node_interface_side_map.get((node, iface)) == "top"],
            "bottom": [iface for iface in interfaces if node_interface_side_map.get((node, iface)) == "bottom"],
            "left": [iface for iface in interfaces if node_interface_side_map.get((node, iface)) == "left"],
            "right": [iface for iface in interfaces if node_interface_side_map.get((node, iface)) == "right"],
        }

        total_width = int(geom["width"])
        total_height = int(geom["height"])
        content_y = int(geom.get("content_y", 0))
        content_height = int(geom.get("content_height", node_height))

        for side, side_interfaces in grouped_interfaces.items():
            for index, iface in enumerate(side_interfaces):
                if side == "top":
                    row_width = len(side_interfaces) * nic_box_width + max(len(side_interfaces) - 1, 0) * nic_box_gap
                    nic_x = max((total_width - row_width) // 2, 0) + index * (nic_box_width + nic_box_gap)
                    nic_y = 0
                elif side == "bottom":
                    row_width = len(side_interfaces) * nic_box_width + max(len(side_interfaces) - 1, 0) * nic_box_gap
                    nic_x = max((total_width - row_width) // 2, 0) + index * (nic_box_width + nic_box_gap)
                    nic_y = total_height - nic_box_height
                elif side == "left":
                    nic_x = nic_top_gap
                    nic_y = content_y + max((content_height - (len(side_interfaces) * nic_box_height + max(len(side_interfaces) - 1, 0) * nic_box_gap)) // 2, 0) + index * (nic_box_height + nic_box_gap)
                else:
                    nic_x = total_width - nic_box_width - nic_top_gap
                    nic_y = content_y + max((content_height - (len(side_interfaces) * nic_box_height + max(len(side_interfaces) - 1, 0) * nic_box_gap)) // 2, 0) + index * (nic_box_height + nic_box_gap)

                nic_id = alloc_id()
                nic_id_map[(node, iface)] = nic_id
                if node_interface_label_map is not None:
                    nic_value = (node_interface_label_map or {}).get(f"{node}|{iface}", "IP Unknown")
                else:
                    nic_value = iface
                cell_specs.append(
                    {
                        "kind": "vertex",
                        "id": nic_id,
                        "value": nic_value,
                        "style": DRAWIO_STYLE_NIC,
                        "parent": parent_id,
                        "x": nic_x,
                        "y": nic_y,
                        "width": nic_box_width,
                        "height": nic_box_height,
                    }
                )

    def add_container(
        container_id: str,
        label: str,
        x: int,
        y: int,
        width: int,
        height: int,
        style: str,
        parent_id: str = "1",
    ) -> None:
        cell_specs.append(
            {
                "kind": "vertex",
                "id": container_id,
                "value": label,
                "style": style,
                "parent": parent_id,
                "x": x,
                "y": y,
                "width": width,
                "height": height,
            }
        )

    def plan_nodes_in_role(
        nodes: List[str],
        *,
        horizontal_nodes: bool,
    ) -> Dict[str, Any]:
        rank_groups: Dict[int, List[str]] = {}
        for node in nodes:
            if node not in (node_layout_rank_map or {}):
                rank_groups = {}
                break
            rank_groups.setdefault(int((node_layout_rank_map or {})[node]), []).append(node)

        placements: List[tuple[str, int, int]] = []
        if len(rank_groups) > 1:
            bands = [rank_groups[rank] for rank in sorted(rank_groups)]
            if horizontal:
                band_widths = [
                    max(get_node_footprint_width(node) for node in band)
                    for band in bands
                ]
                band_heights = [
                    sum(get_node_footprint_height(node) for node in band)
                    + max(len(band) - 1, 0) * node_gap_y
                    for band in bands
                ]
                content_height = max(band_heights)
                cursor_x = container_padding
                for band, band_width, band_height in zip(
                    bands, band_widths, band_heights
                ):
                    cursor_y = (
                        container_header
                        + container_padding
                        + (content_height - band_height) // 2
                    )
                    for node in band:
                        placements.append((node, cursor_x, cursor_y))
                        cursor_y += get_node_footprint_height(node) + node_gap_y
                    cursor_x += band_width + container_gap
                width = (
                    sum(band_widths)
                    + max(len(bands) - 1, 0) * container_gap
                    + container_padding * 2
                )
                height = content_height + container_header + container_padding * 2
            else:
                band_widths = [
                    sum(get_node_footprint_width(node) for node in band)
                    + max(len(band) - 1, 0) * node_gap_x
                    for band in bands
                ]
                band_heights = [
                    max(get_node_footprint_height(node) for node in band)
                    for band in bands
                ]
                content_width = max(band_widths)
                cursor_y = container_header + container_padding
                for band, band_width, band_height in zip(
                    bands, band_widths, band_heights
                ):
                    cursor_x = container_padding + (content_width - band_width) // 2
                    for node in band:
                        placements.append((node, cursor_x, cursor_y))
                        cursor_x += get_node_footprint_width(node) + node_gap_x
                    cursor_y += band_height + container_gap
                width = content_width + container_padding * 2
                height = (
                    sum(band_heights)
                    + max(len(bands) - 1, 0) * container_gap
                    + container_header
                    + container_padding * 2
                )
            return {"placements": placements, "width": width, "height": height}

        if horizontal_nodes:
            cursor_x = container_padding
            maximum_height = 0
            for node in nodes:
                placements.append(
                    (node, cursor_x, container_header + container_padding)
                )
                cursor_x += get_node_footprint_width(node) + node_gap_x
                maximum_height = max(maximum_height, get_node_footprint_height(node))
            width = max(
                cursor_x - node_gap_x + container_padding,
                node_width + container_padding * 2,
            )
            height = maximum_height + container_header + container_padding * 2
        else:
            cursor_y = container_header + container_padding
            maximum_width = 0
            for node in nodes:
                placements.append((node, container_padding, cursor_y))
                cursor_y += get_node_footprint_height(node) + node_gap_y
                maximum_width = max(maximum_width, get_node_footprint_width(node))
            width = maximum_width + container_padding * 2
            height = max(
                cursor_y - node_gap_y + container_padding,
                node_height + container_padding * 2,
            )
        return {"placements": placements, "width": width, "height": height}

    if group_by_site:
        def build_container_style(is_leaf: bool = False) -> str:
            base_style = DRAWIO_STYLE_LEAF_CONTAINER if is_leaf else DRAWIO_STYLE_CONTAINER
            return f"{base_style}startSize={container_header};"

        def layout_nodes_in_container(nodes: List[str], parent_id: str, horizontal_nodes: bool) -> tuple[int, int]:
            plan = plan_nodes_in_role(
                nodes,
                horizontal_nodes=horizontal_nodes,
            )
            for node, node_x, node_y in plan["placements"]:
                add_node(
                    node=node,
                    x=node_x,
                    y=node_y,
                    parent_id=parent_id,
                )
            return int(plan["width"]), int(plan["height"])

        site_to_nodes: Dict[str, List[str]] = {}
        for node in sorted_nodes:
            site_to_nodes.setdefault(node_site_map[node], []).append(node)

        site_specs: List[Dict[str, Any]] = []
        for site, site_nodes in sorted(site_to_nodes.items(), key=lambda x: site_sort_key(x[0], sites)):
            role_to_nodes: Dict[str, List[str]] = {}
            if group_by_role:
                for node in site_nodes:
                    role_to_nodes.setdefault(node_role_map[node], []).append(node)
            else:
                role_to_nodes = {site: site_nodes}

            role_items = sorted(
                role_to_nodes.items(),
                key=lambda x: grouped_role_sort_key(
                    x[0],
                    x[1],
                    roles,
                    detect_node_role_func,
                    get_role_priority_func,
                ),
            )

            role_specs: List[Dict[str, Any]] = []
            for role, nodes in role_items:
                role_priority = grouped_role_sort_key(
                    role,
                    nodes,
                    roles,
                    detect_node_role_func,
                    get_role_priority_func,
                )[0]
                horizontal_nodes = (
                    horizontal
                    if align_role_nodes_with_direction
                    else not horizontal
                )
                node_plan = plan_nodes_in_role(
                    nodes,
                    horizontal_nodes=horizontal_nodes,
                )
                role_specs.append({
                    "role": role,
                    "priority": role_priority,
                    "nodes": nodes,
                    "horizontal_nodes": horizontal_nodes,
                    "width": int(node_plan["width"]),
                    "height": int(node_plan["height"]),
                })

            role_bands: Dict[int, List[Dict[str, Any]]] = {}
            for role_spec in role_specs:
                role_bands.setdefault(int(role_spec["priority"]), []).append(role_spec)

            if horizontal:
                band_widths = [
                    max(int(spec["width"]) for spec in band)
                    for band in role_bands.values()
                ]
                band_heights = [
                    sum(int(spec["height"]) for spec in band) + max(len(band) - 1, 0) * container_gap
                    for band in role_bands.values()
                ]
                site_width = sum(band_widths) + max(len(band_widths) - 1, 0) * container_gap + container_padding * 2
                site_height = max(band_heights, default=node_height) + container_header + container_padding * 2
            else:
                band_widths = [
                    sum(int(spec["width"]) for spec in band) + max(len(band) - 1, 0) * container_gap
                    for band in role_bands.values()
                ]
                band_heights = [
                    max(int(spec["height"]) for spec in band)
                    for band in role_bands.values()
                ]
                site_width = max(band_widths, default=node_width) + container_padding * 2
                site_height = sum(band_heights) + max(len(band_heights) - 1, 0) * container_gap + container_header + container_padding * 2

            site_specs.append({
                "site": site,
                "priority": get_site_priority(site, sites),
                "role_specs": role_specs,
                "role_bands": role_bands,
                "width": site_width,
                "height": site_height,
            })

        def add_site_spec(spec: Dict[str, Any], x: int, y: int) -> None:
            site_id = alloc_id()
            add_container(
                container_id=site_id,
                label=str(spec["site"]),
                x=x,
                y=y,
                width=int(spec["width"]),
                height=int(spec["height"]),
                style=build_container_style(),
            )

            role_bands = spec["role_bands"]
            if horizontal:
                role_cursor_x = container_padding
                for priority in sorted(role_bands):
                    role_cursor_y = container_header + container_padding
                    band_width = 0
                    for role_spec in role_bands[priority]:
                        role_id = alloc_id()
                        role_label = str(role_spec["role"]) if group_by_role else ""
                        add_container(
                            container_id=role_id,
                            label=role_label,
                            x=role_cursor_x,
                            y=role_cursor_y,
                            width=int(role_spec["width"]),
                            height=int(role_spec["height"]),
                            style=build_container_style(str(role_spec["role"]) == primary_leaf_role),
                            parent_id=site_id,
                        )
                        layout_nodes_in_container(
                            list(role_spec["nodes"]),
                            role_id,
                            bool(role_spec["horizontal_nodes"]),
                        )
                        role_cursor_y += int(role_spec["height"]) + container_gap
                        band_width = max(band_width, int(role_spec["width"]))
                    role_cursor_x += band_width + container_gap
            else:
                role_cursor_y = container_header + container_padding
                for priority in sorted(role_bands):
                    role_cursor_x = container_padding
                    band_height = 0
                    for role_spec in role_bands[priority]:
                        role_id = alloc_id()
                        role_label = str(role_spec["role"]) if group_by_role else ""
                        add_container(
                            container_id=role_id,
                            label=role_label,
                            x=role_cursor_x,
                            y=role_cursor_y,
                            width=int(role_spec["width"]),
                            height=int(role_spec["height"]),
                            style=build_container_style(str(role_spec["role"]) == primary_leaf_role),
                            parent_id=site_id,
                        )
                        layout_nodes_in_container(
                            list(role_spec["nodes"]),
                            role_id,
                            bool(role_spec["horizontal_nodes"]),
                        )
                        role_cursor_x += int(role_spec["width"]) + container_gap
                        band_height = max(band_height, int(role_spec["height"]))
                    role_cursor_y += band_height + container_gap

        site_bands: Dict[int, List[Dict[str, Any]]] = {}
        for spec in site_specs:
            site_bands.setdefault(int(spec["priority"]), []).append(spec)

        if horizontal:
            cursor_x = origin_x
            for priority in sorted(site_bands):
                cursor_y = origin_y
                band_width = 0
                for spec in site_bands[priority]:
                    add_site_spec(spec, cursor_x, cursor_y)
                    cursor_y += int(spec["height"]) + container_gap
                    band_width = max(band_width, int(spec["width"]))
                cursor_x += band_width + container_gap
        else:
            cursor_y = origin_y
            for priority in sorted(site_bands):
                cursor_x = origin_x
                band_height = 0
                for spec in site_bands[priority]:
                    add_site_spec(spec, cursor_x, cursor_y)
                    cursor_x += int(spec["width"]) + container_gap
                    band_height = max(band_height, int(spec["height"]))
                cursor_y += band_height + container_gap
    elif group_by_role:
        role_to_nodes: Dict[str, List[str]] = {}
        for node in sorted_nodes:
            role = node_role_map[node]
            role_to_nodes.setdefault(role, []).append(node)

        role_items = sorted(
            role_to_nodes.items(),
            key=lambda x: grouped_role_sort_key(
                x[0],
                x[1],
                roles,
                detect_node_role_func,
                get_role_priority_func,
            ),
        )
        leaf_nodes = role_to_nodes.get(primary_leaf_role or "", [])
        leaf_order_map = {node: index for index, node in enumerate(leaf_nodes)}

        def get_attached_leaf_index(node: str) -> float:
            if node in leaf_order_map:
                return float(leaf_order_map[node])
            attached_leaf_indexes = sorted(
                leaf_order_map[neighbor]
                for neighbor in adjacency_map.get(node, [])
                if neighbor in leaf_order_map
            )
            if attached_leaf_indexes:
                return sum(attached_leaf_indexes) / len(attached_leaf_indexes)
            return float(len(leaf_order_map) + 1000)

        def get_node_sort_key(node: str) -> tuple[float, str]:
            role = node_role_map[node]
            if role == primary_leaf_role:
                return (get_attached_leaf_index(node), node)
            if role_priority_map.get(role, 9999) > leaf_priority and leaf_order_map:
                return (get_attached_leaf_index(node), node)
            return (float(sorted_nodes.index(node)), node)

        for role, nodes in role_items:
            role_to_nodes[role] = sorted(nodes, key=get_node_sort_key)

        role_nodes_horizontal = (
            horizontal if align_role_nodes_with_direction else not horizontal
        )

        def compute_container_dimensions(role: str, nodes: List[str]) -> tuple[int, int, int]:
            plan = plan_nodes_in_role(
                nodes,
                horizontal_nodes=role_nodes_horizontal,
            )
            columns = max(len(nodes), 1) if role_nodes_horizontal else 1
            return columns, int(plan["width"]), int(plan["height"])

        def compute_role_anchor(role: str, nodes: List[str]) -> float | None:
            if role == primary_leaf_role or not leaf_order_map:
                return None
            if role_priority_map.get(role, 9999) <= leaf_priority:
                return None
            anchor_values = [
                get_attached_leaf_index(node)
                for node in nodes
                if get_attached_leaf_index(node) < float(len(leaf_order_map) + 999)
            ]
            if not anchor_values:
                return None
            return sum(anchor_values) / len(anchor_values)

        def build_container_style(is_leaf: bool = False) -> str:
            base_style = DRAWIO_STYLE_LEAF_CONTAINER if is_leaf else DRAWIO_STYLE_CONTAINER
            return f"{base_style}startSize={container_header};"

        def group_roles_by_priority(role_pairs: List[tuple[str, List[str]]]) -> List[List[tuple[str, List[str]]]]:
            grouped: Dict[int, List[tuple[str, List[str]]]] = {}
            for role, nodes in role_pairs:
                grouped.setdefault(role_priority_map.get(role, 9999), []).append((role, nodes))
            return [grouped[key] for key in sorted(grouped.keys())]

        if horizontal and primary_leaf_role:
            left_roles = []
            right_roles = []
            for role, nodes in role_items:
                if role == primary_leaf_role:
                    continue
                if role_priority_map.get(role, 9999) <= leaf_priority:
                    left_roles.append((role, nodes))
                else:
                    right_roles.append((role, nodes))

            def estimate_vertical_stack_height(role_pairs: List[tuple[str, List[str]]]) -> int:
                if not role_pairs:
                    return 0
                heights = [compute_container_dimensions(role, nodes)[2] for role, nodes in role_pairs]
                return sum(heights) + max(len(heights) - 1, 0) * container_gap

            leaf_nodes_sorted = role_to_nodes[primary_leaf_role]
            leaf_columns, leaf_width, leaf_height = compute_container_dimensions(primary_leaf_role, leaf_nodes_sorted)
            right_role_bands = group_roles_by_priority(right_roles)

            def estimate_right_band_height(band: List[tuple[str, List[str]]]) -> int:
                if not band:
                    return 0
                sorted_band = sorted(
                    band,
                    key=lambda item: (
                        compute_role_anchor(item[0], item[1]) if compute_role_anchor(item[0], item[1]) is not None else float(len(leaf_nodes_sorted) + 1000),
                        role_priority_map.get(item[0], 9999),
                        item[0],
                    ),
                )
                row_bottom_map: Dict[int, int] = {}
                next_free_y = 0
                max_bottom = 0
                for role, nodes in sorted_band:
                    _columns, _container_width, container_height = compute_container_dimensions(role, nodes)
                    anchor = compute_role_anchor(role, nodes)
                    if anchor is None:
                        row_key = len(row_bottom_map) + 1000
                    else:
                        row_key = int(round(anchor))
                    if row_key not in row_bottom_map:
                        row_y = max(next_free_y, row_key * (node_height + node_gap_y))
                    else:
                        row_y = row_bottom_map[row_key]
                    row_bottom_map[row_key] = row_y + container_height + container_gap
                    next_free_y = max(next_free_y, row_bottom_map[row_key])
                    max_bottom = max(max_bottom, row_y + container_height)
                return max_bottom

            left_total_height = estimate_vertical_stack_height(left_roles)
            right_total_height = max([estimate_right_band_height(band) for band in right_role_bands], default=0)
            overall_height = max(left_total_height, leaf_height, right_total_height, node_height)
            leaf_y = origin_y + max((overall_height - leaf_height) // 2, 0)
            right_base_y = origin_y + max((overall_height - right_total_height) // 2, 0)

            cursor_x = origin_x
            for role, nodes in left_roles:
                columns, container_width, container_height = compute_container_dimensions(role, nodes)
                container_y = origin_y + max((overall_height - container_height) // 2, 0)
                container_id = alloc_id()
                add_container(
                    container_id=container_id,
                    label=role,
                    x=cursor_x,
                    y=container_y,
                    width=container_width,
                    height=container_height,
                    style=build_container_style(),
                )
                node_cursor_y = container_header + container_padding
                for node in nodes:
                    add_node(
                        node=node,
                        x=container_padding,
                        y=node_cursor_y,
                        parent_id=container_id,
                    )
                    node_cursor_y += get_node_footprint_height(node) + node_gap_y
                cursor_x += container_width + container_gap

            leaf_x = cursor_x
            leaf_container_id = alloc_id()
            add_container(
                container_id=leaf_container_id,
                label=primary_leaf_role,
                x=leaf_x,
                y=leaf_y,
                width=leaf_width,
                height=leaf_height,
                style=build_container_style(is_leaf=True),
            )
            node_cursor_y = container_header + container_padding
            for node in leaf_nodes_sorted:
                add_node(
                    node=node,
                    x=container_padding,
                    y=node_cursor_y,
                    parent_id=leaf_container_id,
                )
                node_cursor_y += get_node_footprint_height(node) + node_gap_y

            current_band_x = leaf_x + leaf_width + container_gap
            for band in right_role_bands:
                sorted_band = sorted(
                    band,
                    key=lambda item: (
                        compute_role_anchor(item[0], item[1]) if compute_role_anchor(item[0], item[1]) is not None else float(len(leaf_nodes_sorted) + 1000),
                        role_priority_map.get(item[0], 9999),
                        item[0],
                    ),
                )
                row_right_x: Dict[int, int] = {}
                row_y_map: Dict[int, int] = {}
                band_width = 0
                next_free_y = right_base_y
                for role, nodes in sorted_band:
                    columns, container_width, container_height = compute_container_dimensions(role, nodes)
                    anchor = compute_role_anchor(role, nodes)
                    if anchor is None:
                        row_key = len(row_y_map) + 1000
                    else:
                        row_key = int(round(anchor))

                    if row_key not in row_y_map:
                        anchor_y = leaf_y + container_header + container_padding + row_key * (node_height + node_gap_y)
                        row_y_map[row_key] = max(next_free_y, anchor_y - container_header - container_padding)
                        next_free_y = row_y_map[row_key] + container_height + container_gap

                    container_x = row_right_x.get(row_key, current_band_x)
                    container_y = row_y_map[row_key]
                    container_id = alloc_id()
                    add_container(
                        container_id=container_id,
                        label=role,
                        x=container_x,
                        y=container_y,
                        width=container_width,
                        height=container_height,
                        style=build_container_style(),
                    )
                    node_cursor_y = container_header + container_padding
                    for node in nodes:
                        add_node(
                            node=node,
                            x=container_padding,
                            y=node_cursor_y,
                            parent_id=container_id,
                        )
                        node_cursor_y += get_node_footprint_height(node) + node_gap_y
                    row_right_x[row_key] = container_x + container_width + container_gap
                    band_width = max(band_width, row_right_x[row_key] - current_band_x)
                current_band_x += band_width + container_gap
        elif primary_leaf_role:
            top_roles = []
            bottom_roles = []
            for role, nodes in role_items:
                if role == primary_leaf_role:
                    continue
                if role_priority_map.get(role, 9999) <= leaf_priority:
                    top_roles.append((role, nodes))
                else:
                    bottom_roles.append((role, nodes))

            top_role_bands = group_roles_by_priority(top_roles)
            bottom_role_bands = group_roles_by_priority(bottom_roles)

            def estimate_band_width(band: List[tuple[str, List[str]]]) -> int:
                if not band:
                    return 0
                widths = [compute_container_dimensions(role, role_to_nodes[role])[0 if False else 1] for role, _nodes in band]
                return sum(widths) + max(len(widths) - 1, 0) * container_gap

            top_band_widths = [estimate_band_width(band) for band in top_role_bands]
            bottom_band_widths = [estimate_band_width(band) for band in bottom_role_bands]

            top_band_heights = [
                max(compute_container_dimensions(role, role_to_nodes[role])[2] for role, _nodes in band)
                for band in top_role_bands
            ]
            top_total_height = sum(top_band_heights)
            if top_role_bands:
                top_total_height += container_gap * len(top_role_bands)

            leaf_nodes_sorted = role_to_nodes[primary_leaf_role]
            leaf_columns, leaf_width, leaf_height = compute_container_dimensions(primary_leaf_role, leaf_nodes_sorted)
            overall_width = max([leaf_width] + top_band_widths + bottom_band_widths + [node_width])
            leaf_x = origin_x + max((overall_width - leaf_width) // 2, 0)
            leaf_y = origin_y + top_total_height

            current_band_y = origin_y
            for band, band_height, band_width in zip(top_role_bands, top_band_heights, top_band_widths):
                top_cursor_x = origin_x + max((overall_width - band_width) // 2, 0)
                for role, nodes in band:
                    columns, container_width, container_height = compute_container_dimensions(role, role_to_nodes[role])
                    container_id = alloc_id()
                    add_container(
                        container_id=container_id,
                        label=role,
                        x=top_cursor_x,
                        y=current_band_y,
                        width=container_width,
                        height=container_height,
                        style=build_container_style(),
                    )
                    node_cursor_x = container_padding
                    for node in role_to_nodes[role]:
                        add_node(
                            node=node,
                            x=node_cursor_x,
                            y=container_header + container_padding,
                            parent_id=container_id,
                        )
                        node_cursor_x += get_node_footprint_width(node) + node_gap_x
                    top_cursor_x += container_width + container_gap
                current_band_y += band_height + container_gap

            leaf_container_id = alloc_id()
            add_container(
                container_id=leaf_container_id,
                label=primary_leaf_role,
                x=leaf_x,
                y=leaf_y,
                width=leaf_width,
                height=leaf_height,
                style=build_container_style(is_leaf=True),
            )
            node_cursor_x = container_padding
            for node in leaf_nodes_sorted:
                add_node(
                    node=node,
                    x=node_cursor_x,
                    y=container_header + container_padding,
                    parent_id=leaf_container_id,
                )
                node_cursor_x += get_node_footprint_width(node) + node_gap_x

            def compute_bottom_x(role: str, nodes: List[str], container_width: int, band_origin_x: int) -> int:
                anchor = compute_role_anchor(role, nodes)
                if anchor is None:
                    return band_origin_x
                anchor_x = leaf_x + int(anchor * (node_width + node_gap_x))
                return max(band_origin_x, anchor_x - (container_width // 2))

            current_band_y = leaf_y + leaf_height + (container_gap if bottom_role_bands else 0)
            for band, band_width in zip(bottom_role_bands, bottom_band_widths):
                sorted_band = sorted(
                    band,
                    key=lambda item: (
                        compute_role_anchor(item[0], item[1]) if compute_role_anchor(item[0], item[1]) is not None else float(len(leaf_nodes_sorted) + 1000),
                        role_priority_map.get(item[0], 9999),
                        item[0],
                    ),
                )
                band_height = 0
                column_bottom_y: Dict[int, int] = {}
                column_x_map: Dict[int, int] = {}
                band_origin_x = origin_x + max((overall_width - band_width) // 2, 0)
                next_free_x = band_origin_x
                for role, nodes in sorted_band:
                    columns, container_width, container_height = compute_container_dimensions(role, role_to_nodes[role])
                    preferred_x = compute_bottom_x(role, nodes, container_width, band_origin_x)
                    anchor = compute_role_anchor(role, nodes)
                    if anchor is None:
                        column_key = len(column_x_map) + 1000
                    else:
                        column_key = int(round(anchor))

                    if column_key not in column_x_map:
                        column_x_map[column_key] = max(next_free_x, preferred_x)
                        next_free_x = column_x_map[column_key] + container_width + container_gap

                    container_x = column_x_map[column_key]
                    container_y = column_bottom_y.get(column_key, current_band_y)
                    container_id = alloc_id()
                    add_container(
                        container_id=container_id,
                        label=role,
                        x=container_x,
                        y=container_y,
                        width=container_width,
                        height=container_height,
                        style=build_container_style(),
                    )
                    node_cursor_x = container_padding
                    for node in role_to_nodes[role]:
                        add_node(
                            node=node,
                            x=node_cursor_x,
                            y=container_header + container_padding,
                            parent_id=container_id,
                        )
                        node_cursor_x += get_node_footprint_width(node) + node_gap_x
                    column_bottom_y[column_key] = container_y + container_height + container_gap
                    band_height = max(band_height, column_bottom_y[column_key] - current_band_y)
                current_band_y += band_height + container_gap
        else:
            cursor_x = origin_x
            cursor_y = origin_y
            for role, nodes in role_items:
                columns, container_width, container_height = compute_container_dimensions(role, role_to_nodes[role])
                container_id = alloc_id()
                add_container(
                    container_id=container_id,
                    label=role,
                    x=cursor_x,
                    y=cursor_y,
                    width=container_width,
                    height=container_height,
                    style=build_container_style(),
                )

                node_plan = plan_nodes_in_role(
                    role_to_nodes[role],
                    horizontal_nodes=role_nodes_horizontal,
                )
                for node, node_x, node_y in node_plan["placements"]:
                    add_node(
                        node=node,
                        x=node_x,
                        y=node_y,
                        parent_id=container_id,
                    )

                if horizontal:
                    cursor_x += container_width + container_gap
                else:
                    cursor_y += container_height + container_gap
    else:
        columns = 3 if horizontal else 2
        for index, node in enumerate(sorted_nodes):
            col = index % columns
            row = index // columns
            add_node(
                node=node,
                x=origin_x + col * (node_width + node_gap_x),
                y=origin_y + row * (node_height + node_gap_y),
            )

    def build_drawio_edge_label(
        left_node: str,
        left_if: str,
        right_node: str,
        right_if: str,
        evidence: str = "",
    ) -> str:
        if node_interface_label_map:
            return ""
        label_parts: List[str] = []
        if (left_node, left_if) not in nic_id_map:
            label_parts.append(left_if)
        if (right_node, right_if) not in nic_id_map:
            label_parts.append(right_if)
        label = " ↔ ".join([part for part in label_parts if part])
        if evidence:
            label = f"{label}<br>{evidence}" if label else evidence
        return label

    vertex_spec_by_id = {
        str(spec["id"]): spec
        for spec in cell_specs
        if spec.get("kind") == "vertex"
    }

    def absolute_vertex_center(vertex_id: str) -> tuple[float, float]:
        spec = vertex_spec_by_id[vertex_id]
        x = float(spec["x"])
        y = float(spec["y"])
        parent_id = str(spec.get("parent", "1"))
        visited: set[str] = set()
        while parent_id not in {"0", "1"} and parent_id not in visited:
            visited.add(parent_id)
            parent = vertex_spec_by_id.get(parent_id)
            if parent is None:
                break
            x += float(parent["x"])
            y += float(parent["y"])
            parent_id = str(parent.get("parent", "1"))
        return (
            x + float(spec["width"]) / 2,
            y + float(spec["height"]) / 2,
        )

    def nearest_node_sides(
        source_node: str,
        target_node: str,
    ) -> tuple[str, str]:
        source_x, source_y = absolute_vertex_center(node_id_map[source_node])
        target_x, target_y = absolute_vertex_center(node_id_map[target_node])
        delta_x = target_x - source_x
        delta_y = target_y - source_y
        if abs(delta_x) >= abs(delta_y):
            return ("right", "left") if delta_x >= 0 else ("left", "right")
        return ("bottom", "top") if delta_y >= 0 else ("top", "bottom")

    def logical_node_sides(
        source_node: str,
        target_node: str,
    ) -> tuple[str, str]:
        source_site_priority = get_site_priority(
            node_site_map.get(source_node, "default"), sites
        )
        target_site_priority = get_site_priority(
            node_site_map.get(target_node, "default"), sites
        )
        source_role_priority = node_role_priority_map.get(source_node, 9999)
        target_role_priority = node_role_priority_map.get(target_node, 9999)
        if (
            source_site_priority != target_site_priority
            or source_role_priority != target_role_priority
        ):
            return (
                infer_interface_side(source_node, target_node),
                infer_interface_side(target_node, source_node),
            )
        return nearest_node_sides(source_node, target_node)

    directed_node_pairs = {
        (
            str(link["endpoints"][0]).split(":", 1)[0],
            str(link["endpoints"][1]).split(":", 1)[0],
        )
        for link in all_links
        if bool(link.get("directed")) and len(link.get("endpoints", [])) == 2
    }

    def reciprocal_lane(source_node: str, target_node: str) -> float:
        if (target_node, source_node) not in directed_node_pairs:
            return 0.5
        return 0.35 if (source_node, target_node) < (target_node, source_node) else 0.65

    def build_edge_anchor_style(
        source_side: str,
        target_side: str,
        lane: float,
    ) -> str:
        if not source_side or not target_side:
            return ""

        def point(side: str) -> tuple[str, str]:
            lane_value = f"{lane:.2f}".rstrip("0").rstrip(".")
            if side == "left":
                return "0", lane_value
            if side == "right":
                return "1", lane_value
            if side == "top":
                return lane_value, "0"
            if side == "bottom":
                return lane_value, "1"
            return "0.5", "0.5"

        exit_x, exit_y = point(source_side)
        entry_x, entry_y = point(target_side)
        return (
            f"exitX={exit_x};exitY={exit_y};exitDx=0;exitDy=0;"
            f"entryX={entry_x};entryY={entry_y};entryDx=0;entryDy=0;"
        )

    def add_edge(
        source_id: str,
        target_id: str,
        label: str,
        dashed: bool = False,
        directed: bool = False,
        state: str = "",
        diagnostic_state: str = "",
        source_side: str = "",
        target_side: str = "",
        lane: float = 0.5,
    ) -> None:
        edge_id = alloc_id()
        style = DRAWIO_STYLE_EDGE
        if dashed:
            style += DRAWIO_STYLE_EDGE_DASHED_SUFFIX
        if directed:
            style = style.replace("endArrow=none;", "endArrow=block;endFill=1;")
        if diagnostic_state == "conflict":
            style += "strokeColor=#dc2626;fontColor=#b91c1c;strokeWidth=3;"
        elif diagnostic_state in {"warning", "unknown"}:
            style += "strokeColor=#d97706;fontColor=#b45309;strokeWidth=2;"
            if diagnostic_state == "unknown":
                style += "dashed=1;dashPattern=1 3;"
        elif state == "degraded":
            style += "strokeColor=#dc2626;fontColor=#b91c1c;"
        elif state == "conflict":
            style += "strokeColor=#d97706;fontColor=#b45309;"
        style += build_edge_anchor_style(source_side, target_side, lane)
        cell_specs.append(
            {
                "kind": "edge",
                "id": edge_id,
                "value": "<br>".join(label.split("\n")),
                "style": style,
                "parent": "1",
                "source": source_id,
                "target": target_id,
            }
        )

    for link in rendered_links:
        ep1, ep2 = link["endpoints"]
        left_node, left_if = ep1.split(":", 1)
        right_node, right_if = ep2.split(":", 1)
        source_id = nic_id_map.get((left_node, left_if), node_id_map[left_node])
        target_id = nic_id_map.get((right_node, right_if), node_id_map[right_node])
        nearest_source_side, nearest_target_side = logical_node_sides(
            left_node, right_node
        )
        source_side = node_interface_side_map.get(
            (left_node, left_if), nearest_source_side
        )
        target_side = node_interface_side_map.get(
            (right_node, right_if), nearest_target_side
        )
        link_key = f"{left_node}|{left_if}|{right_node}|{right_if}"
        edge_label = ""
        if not node_interface_label_map:
            edge_label = (link_label_map or {}).get(link_key, "")
        if not edge_label:
            edge_label = build_drawio_edge_label(left_node, left_if, right_node, right_if)
        diagnostic_label = link_diagnostic_label(link)
        if diagnostic_label:
            edge_label = f"{edge_label}\n{diagnostic_label}" if edge_label else diagnostic_label
        add_edge(
            source_id,
            target_id,
            edge_label,
            dashed=False,
            directed=bool(link.get("directed")),
            state=str(link.get("state", "")),
            diagnostic_state=str(link.get("diagnostic_state", "")),
            source_side=source_side,
            target_side=target_side,
            lane=reciprocal_lane(left_node, right_node),
        )

    if candidate_links:
        for link in candidate_links:
            ep1, ep2 = link["endpoints"]
            left_node, left_if = ep1.split(":", 1)
            right_node, right_if = ep2.split(":", 1)
            source_id = nic_id_map.get((left_node, left_if), node_id_map[left_node])
            target_id = nic_id_map.get((right_node, right_if), node_id_map[right_node])
            nearest_source_side, nearest_target_side = logical_node_sides(
                left_node, right_node
            )
            source_side = node_interface_side_map.get(
                (left_node, left_if), nearest_source_side
            )
            target_side = node_interface_side_map.get(
                (right_node, right_if), nearest_target_side
            )
            link_key = f"{left_node}|{left_if}|{right_node}|{right_if}"
            label = str(link.get("label", "")) or (
                link_label_map or {}
            ).get(link_key, "") or build_drawio_edge_label(
                left_node, left_if, right_node, right_if
            )
            diagnostic_label = link_diagnostic_label(link)
            if diagnostic_label:
                label = f"{label}\n{diagnostic_label}" if label else diagnostic_label
            add_edge(
                source_id,
                target_id,
                label,
                dashed=True,
                directed=bool(link.get("directed")),
                state=str(link.get("state", "")),
                diagnostic_state=str(link.get("diagnostic_state", "")),
                source_side=source_side,
                target_side=target_side,
                lane=reciprocal_lane(left_node, right_node),
            )

    def center_vertices_vertically() -> None:
        if not horizontal:
            return

        vertex_specs = [spec for spec in cell_specs if spec.get("kind") == "vertex"]
        if not vertex_specs:
            return

        vertex_by_id = {str(spec["id"]): spec for spec in vertex_specs}
        absolute_cache: Dict[str, tuple[int, int]] = {}

        def get_absolute_position(spec: Dict[str, Any]) -> tuple[int, int]:
            spec_id = str(spec["id"])
            if spec_id in absolute_cache:
                return absolute_cache[spec_id]

            local_x = int(spec["x"])
            local_y = int(spec["y"])
            parent_id = str(spec.get("parent", "1"))
            parent_spec = vertex_by_id.get(parent_id)
            if parent_spec is None:
                absolute_cache[spec_id] = (local_x, local_y)
                return absolute_cache[spec_id]

            parent_x, parent_y = get_absolute_position(parent_spec)
            absolute_cache[spec_id] = (parent_x + local_x, parent_y + local_y)
            return absolute_cache[spec_id]

        top_level_vertices = []
        min_y = None
        max_y = None
        for spec in vertex_specs:
            abs_x, abs_y = get_absolute_position(spec)
            del abs_x
            spec_max_y = abs_y + int(spec["height"])
            min_y = abs_y if min_y is None else min(min_y, abs_y)
            max_y = spec_max_y if max_y is None else max(max_y, spec_max_y)
            if str(spec.get("parent")) == "1":
                top_level_vertices.append(spec)

        if min_y is None or max_y is None or not top_level_vertices:
            return

        content_height = max_y - min_y
        page_height = int(DRAWIO_MODEL_ATTRIBUTES.get("pageHeight", "1080"))
        target_min_y = max((page_height - content_height) // 2, 0)
        offset_y = target_min_y - min_y
        if offset_y == 0:
            return
        for spec in top_level_vertices:
            spec["y"] = int(spec["y"]) + offset_y

    center_vertices_vertically()

    if page_notice:
        page_width = int(DRAWIO_MODEL_ATTRIBUTES.get("pageWidth", "1920"))
        cell_specs.append(
            {
                "kind": "vertex",
                "id": alloc_id(),
                "value": page_notice,
                "style": DRAWIO_STYLE_NOTICE,
                "parent": "1",
                "x": origin_x,
                "y": 20,
                "width": max(page_width - (origin_x * 2), node_width),
                "height": 44,
            }
        )

    return TopologyLayout(title, tuple(cell_specs), node_id_map, nic_id_map)


def render_drawio_xml_lines(*args: Any, **kwargs: Any) -> List[str]:
    """Compatibility entry point using the shared placement and XML serializer."""
    return serialize_drawio_layout(build_topology_layout(*args, **kwargs))


def serialize_drawio_layout(layout: TopologyLayout) -> List[str]:
    """Serialize an already resolved layout without changing its placement."""
    title, cell_specs = layout.title, layout.cells
    mxfile = ET.Element(
        "mxfile",
        {
            "host": DRAWIO_HOST,
            "modified": drawio_modified_timestamp(),
            "agent": "alred",
            "version": DRAWIO_VERSION,
        },
    )
    diagram = ET.SubElement(mxfile, "diagram", {"id": "topology", "name": title})
    model = ET.SubElement(
        diagram,
        "mxGraphModel",
        DRAWIO_MODEL_ATTRIBUTES,
    )
    root = ET.SubElement(model, "root")
    ET.SubElement(root, "mxCell", {"id": "0"})
    ET.SubElement(root, "mxCell", {"id": "1", "parent": "0"})

    for spec in cell_specs:
        if spec["kind"] == "vertex":
            cell = ET.SubElement(
                root,
                "mxCell",
                {
                    "id": str(spec["id"]),
                    "value": str(spec["value"]),
                    "style": str(spec["style"]),
                    "vertex": "1",
                    "parent": str(spec["parent"]),
                },
            )
            ET.SubElement(
                cell,
                "mxGeometry",
                {
                    "x": str(spec["x"]),
                    "y": str(spec["y"]),
                    "width": str(spec["width"]),
                    "height": str(spec["height"]),
                    "as": "geometry",
                },
            )
            continue

        cell = ET.SubElement(
            root,
            "mxCell",
            {
                "id": str(spec["id"]),
                "value": str(spec["value"]),
                "style": str(spec["style"]),
                "edge": "1",
                "parent": str(spec["parent"]),
                "source": str(spec["source"]),
                "target": str(spec["target"]),
            },
        )
        ET.SubElement(cell, "mxGeometry", {"relative": "1", "as": "geometry"})

    tree = ET.ElementTree(mxfile)
    ET.indent(tree, space="  ")
    xml_text = ET.tostring(mxfile, encoding="unicode", short_empty_elements=True)
    return xml_text.splitlines()
