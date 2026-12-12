"""Distinguish explicit profile exclusions from unresolved execution scope."""


def unresolved_profiles(health):
    """Known OS/role exclusions are N/A; missing/unknown reasons fail closed.

    This does not assess command completeness or individual health checks.
    Callers must continue validating their fixed targets and all other gates.
    """
    rows = health.get("unexecuted_hosts", [])
    if not isinstance(rows, list):
        return True
    for row in rows:
        if not isinstance(row, dict) or (
            row.get("profile_result") != "NOT_APPLICABLE"
            or row.get("reason_code") not in (
                "PROFILE_PLATFORM_EXCLUDED", "PROFILE_ROLE_EXCLUDED"
            )
            or any(not isinstance(row.get(key), str) or not row[key]
                   for key in ("host", "profile", "platform", "reason_code"))
            or row.get("platform") in {None, "", "unknown"}
            or (row.get("reason_code") == "PROFILE_ROLE_EXCLUDED"
                and (not isinstance(row.get("topology_role"), str)
                     or row.get("topology_role") in {"", "unknown"}))
        ):
            return True
    return False
