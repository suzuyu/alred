"""Published inventory ancestry for server-trunk-only changes."""

from .project import ProjectError


def _inventory_without_server_trunks(plan):
    # Retain unknown semantic fields. Omit only planning provenance and the
    # explicitly allowed port classification in its source and derived rows.
    metadata = {
        "id",
        "created",
        "base",
        "observed",
        "changes",
        "reference_preview",
        "source",
    }
    definitions = dict(plan["definitions"])
    fabrics = dict(definitions["fabrics"])
    overrides = {}
    for host, fields in fabrics.pop("host_overrides", {}).items():
        other = {key: value for key, value in fields.items() if key != "server_trunks"}
        if other:
            overrides[host] = other
    if overrides:
        fabrics["host_overrides"] = overrides
    definitions["fabrics"] = fabrics
    return {
        **{key: value for key, value in plan.items() if key not in metadata},
        "definitions": definitions,
        "rows": [
            {k: v for k, v in row.items() if k != "server_trunks"}
            for row in plan["rows"]
        ],
    }


def server_trunk_ancestors(service, plan, requested, *, load_plan=None):
    expected = _inventory_without_server_trunks(plan)
    matched, seen = set(), {plan["id"]}
    while requested - matched and plan["base"] and plan["base"] not in seen:
        parent = plan["base"]
        try:
            plan = (load_plan or service.saved_plan)(parent)
        except (ProjectError, OSError):
            break
        if plan["id"] != parent or _inventory_without_server_trunks(plan) != expected:
            break
        seen.add(parent)
        if parent in requested:
            matched.add(parent)
    return matched
