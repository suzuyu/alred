"""Shared FAIL-before completeness gate; never rewrite recorded evidence."""

from .health.bgp_applicability import optional_unicast_absence
from .health.ospf_applicability import optional_ospf_absence


def incomplete_observations(snapshot, roles=None, profiles=None, *, route_snapshot_path=None):
    """Distinguish optional unconfigured functions from missing required evidence.

    Policy documents must be the verified definitions pinned to this before.
    A CLI rejection alone never establishes that a function is not applicable.
    """
    devices = (roles or {}).get("spec", {}).get("devices", {})
    collectors = (profiles or {}).get("spec", {}).get("resolved", {}).get(
        "effective", {}).get("spec", {}).get("collectors", {})
    problems, exclusions = [], []
    for host, record in sorted(snapshot["hosts"].items()):
        if record.get("collection_status") == "success":
            continue
        sources = record.get("sources", {})
        config_source = sources.get("running_config", {})
        config = record.get("profiles", {}).get("nxos-overlay", {}).get("config", {})
        policy = {c["id"]: c for c in collectors.get("nxos", {}).get("commands", [])}
        vpc_source = sources.get("vpc_brief", {})
        role = devices.get(host)
        vpc_not_applicable = (
            record.get("collection_status") == "partial"
            and (roles or {}).get("spec", {}).get("role_schema_version") == 2
            and role is not None
            and role.get("functions", {}).get("vpc", {}).get("expectation") != "required"
            and policy.get("vpc_brief", {}).get("required") is False
            and config_source.get("status") == "success"
            and config_source.get("parse_status") == "parsed"
            and config.get("vpc", {}).get("configured") is False
            and vpc_source.get("status") == "success"
            and vpc_source.get("parse_status") == "unknown"
            and vpc_source.get("parse_warning") == "NX-OS command returned an error"
        )
        ospf_reason = (
            optional_ospf_absence(record)
            if record.get("collection_status") == "partial"
            and policy.get("ospf_neighbors", {}).get("required") is False
            else None
        )
        non_applicable = {}
        if route_snapshot_path and record.get("collection_status") == "partial":
            from .health.route_leak_sources import verified_ipam_exclusions
            resolved = (profiles or {}).get("spec", {}).get("resolved", {})
            for key, reason in verified_ipam_exclusions(snapshot, host, resolved, route_snapshot_path).items():
                if policy.get(key, {}).get("required") is False:
                    non_applicable[key] = reason
        if vpc_not_applicable:
            non_applicable["vpc_brief"] = "Optional vPC is not configured in the pinned Config and is not required by the pinned role policy."
        if ospf_reason:
            non_applicable["ospf_neighbors"] = ospf_reason
        if (record.get("collection_status") == "partial"
                and config_source.get("source") == "alred_collect"
                and config_source.get("confidence") == "high"
                and config_source.get("normalized_command") == "show running-config"):
            for af in ("ipv4", "ipv6"):
                identifier = f"bgp_{af}_all_vrfs"
                command = f"show bgp vrf all {af} unicast"
                source = sources.get(identifier, {})
                if (policy.get(identifier, {}).get("command") == command
                        and source.get("normalized_command") == command
                        and source.get("parse_status") == "unknown"):
                    reason = optional_unicast_absence(record, identifier)
                    if reason:
                        non_applicable[identifier] = reason
        failures = []
        for command, source in sorted(sources.items()):
            # The Snapshot builder deliberately leaves supplementary commands
            # without a Health parser as unsupported, without failing the host.
            if source.get("status") == "success" and source.get("parse_status") in {"parsed", "unsupported"}:
                continue
            if command in non_applicable:
                continue
            failures.append(command)
        if non_applicable:
            for command, definition in policy.items():
                if (definition.get("required") and command not in non_applicable
                        and sources.get(command, {}).get("parse_status") != "parsed"):
                    failures.append(command)
        # An unexplained partial/failed host must not be accepted by filtering.
        if not failures and not non_applicable:
            failures.append("collection_status=" + str(record.get("collection_status")))
        if failures:
            problems.append(host + ": " + ", ".join(sorted(set(failures))[:8]))
        else:
            exclusions.extend(
                {"host": host, "command": command, "reason": reason}
                for command, reason in non_applicable.items()
            )
    return problems, exclusions
