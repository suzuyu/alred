"""Review saved Project definitions without re-uploading or replacing hosts."""

import difflib
from pathlib import Path
import tempfile

from .project import (
    MAX_INPUT,
    fail,
    normalize_definitions,
    classify,
    yml,
    digest,
    encoded,
)

KINDS = ("roles", "sites", "fabrics")


def policy_view(definitions, rows):
    from .health.roles import load_role_config, resolve_role_policy
    from .health.profile import resolve_profiles
    from .health.role_commands import build_role_command_groups
    from .cli import resolve_show_commands_for_host
    from datetime import datetime, timezone

    with tempfile.TemporaryDirectory(prefix="alred-definition-impact-") as folder:
        path = Path(folder) / "roles.yaml"
        path.write_text(yml(definitions["roles"]), encoding="utf-8")
        config, source = load_role_config(path)
        roles = resolve_role_policy(
            config,
            [r["hostname"] for r in rows],
            change_id="definition-review",
            resolved_at="2000-01-01T00:00:00Z",
            timezone="UTC",
            source_path=source,
        )["spec"]["devices"]
    effective = resolve_profiles(
        ["network-baseline-nxos", "nxos-overlay"],
        change_id="definition-review",
        resolved_at=datetime(2000, 1, 1, tzinfo=timezone.utc),
        timezone="UTC",
    )["spec"]["resolved"]["effective"]
    groups = build_role_command_groups(effective, config)
    return {
        r["hostname"]: dict(
            role=roles[r["hostname"]]["topology_role"],
            functions=roles[r["hostname"]]["functions"],
            commands=resolve_show_commands_for_host(r, groups, config["role_detection"])
            if r["device_type"] == "nxos"
            else [],
        )
        for r in rows
    }


def preview(project, state):
    if state["project"].get("backend") == "containerlab":
        fail(
            "Containerlab Project は専用の生成・公開手順を使用してください。",
            "PROJECT_LAB_GENERATION_REQUIRED",
        )
    previous = state["plan"]
    texts, hashes, diffs = {}, {}, []
    for kind in KINDS:
        rel = f"settings/{kind}.yaml"
        if rel not in state["drift"]:
            continue
        path = project.path(rel)
        if not path.is_file():
            fail(
                "定義ファイルがありません。削除を自動反映できません。",
                "PROJECT_REFERENCE_UNAVAILABLE",
            )
        try:
            with path.open("rb") as stream:
                raw = stream.read(MAX_INPUT + 1)
            if len(raw) > MAX_INPUT:
                fail("定義ファイルは 2 MiB 以下にしてください。")
            texts[kind] = raw.decode("utf-8")
        except (OSError, UnicodeError):
            fail(
                "定義ファイルの読み取り権限・UTF-8 を確認してください。",
                "PROJECT_REFERENCE_UNAVAILABLE",
            )
        hashes[rel] = digest(raw)
        diffs.extend(
            difflib.unified_diff(
                yml(previous["definitions"][kind]).splitlines(True),
                texts[kind].splitlines(True),
                fromfile="公開済み/" + rel,
                tofile="保存済み/" + rel,
            )
        )
    definitions = normalize_definitions(texts, previous["definitions"])
    rows, fabrics = classify(previous["hosts"], definitions)
    from .project_dci import resolve_domains

    resolve_domains(rows, fabrics, definitions)
    old_rows = {r["hostname"]: r for r in previous["rows"]}
    changes, memberships = [], []
    before, after = (
        policy_view(previous["definitions"], previous["rows"]),
        policy_view(definitions, rows),
    )
    effects = []
    for row in rows:
        h = row["hostname"]
        for field in ("role", "site", "infrastructure", "fabric_type", "fabric_ids"):
            if old_rows[h].get(field) != row.get(field):
                changes.append(
                    dict(
                        hostname=h,
                        field=field,
                        before=old_rows[h].get(field),
                        after=row.get(field),
                    )
                )
        if any(
            old_rows[h].get(k) != row.get(k) for k in ("infrastructure", "fabric_ids")
        ):
            memberships.append(
                dict(
                    hostname=h,
                    before={
                        k: old_rows[h][k] for k in ("infrastructure", "fabric_ids")
                    },
                    after={k: row[k] for k in ("infrastructure", "fabric_ids")},
                )
            )
        if before[h] != after[h]:
            effects.append(
                dict(
                    hostname=h,
                    before=before[h]["functions"],
                    after=after[h]["functions"],
                    added_commands=sorted(
                        set(after[h]["commands"]) - set(before[h]["commands"])
                    ),
                    removed_commands=sorted(
                        set(before[h]["commands"]) - set(after[h]["commands"])
                    ),
                )
            )
    fingerprint = digest(
        encoded(
            dict(
                policy=1,
                source="definitions",
                project=state["project"]["id"],
                current=state["current"],
                hashes=hashes,
            )
        )
    )
    result = dict(
        source="definitions",
        path=", ".join(hashes) or "settings",
        current=state["current"],
        changed=bool(hashes),
        sha256=digest(encoded(hashes)),
        confirmation=fingerprint,
        changes=changes,
        added=[],
        updated=sorted({c["hostname"] for c in changes + effects}),
        classification_changes=memberships,
        blockers=[],
        definition_updates=[],
        omitted=[],
        count=len(rows),
        other_changes=[p for p in state["drift"] if p not in hashes],
        definition_files=list(hashes),
        definition_hashes=hashes,
        definition_diff="".join(diffs),
        function_changes=effects,
    )
    return result, texts, state
