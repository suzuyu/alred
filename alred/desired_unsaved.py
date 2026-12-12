"""Attribute pre-existing unsaved NX-OS configuration to verified, still-owned creations."""

import hashlib
from ipaddress import ip_network
from pathlib import Path
import re

from .allocation_observation import config_resources
from .allocation_vlan import claims_for_device
from .config_body import startup_body
from .desired_result import _document, _timestamp
from .desired_state import effective
from .desired_transit_origin import _creation, _sources, REDIRECT_DEFAULTS
from .desired_work import DesiredWork
from .health.commands import normalize_command
from .health.route_leak_sources import _read_source, load_config
from .lab_ports import vlan_set
from .removal_holds import reserved_vnis
from .resource_allocation import fail
from .route_leak_transition import _tree
from .schema import canonical_sha256, source_sha256
from .operation import open_operation_workspace
from .work_completion import verified_unsaved_completion


def _summary(tree):
    names = [
        k for k in tree if re.fullmatch(r"vlan [\d,-]+", k) and ("," in k or "-" in k)
    ]
    if not names:
        return set()
    if len(names) != 1 or tree.pop(names[0]):
        raise ValueError("VLAN 一覧の所有を確認できません。")
    return vlan_set(names[0][5:])


def _project(base, additions, actual):
    """Only add approved commands. Preserve the order of all pre-existing siblings."""
    if [k for k in actual if k in base] != list(
        base
    ) or actual.keys() != base.keys() | additions.keys():
        return False
    for key, children in actual.items():
        if key in base and key in additions and not additions[key]:
            return False
        if not _project(base.get(key, {}), additions.get(key, {}), children):
            return False
    return True


def owned_delta(before, after, config, placement, kind):
    def comments(body):
        return [
            s
            for s in body.splitlines()
            if s.strip().startswith("!") and s.strip() != "!"
        ]

    if comments(before) != comments(after):
        return False
    original, current, commands = map(_tree, (before, after, config))
    commands.pop("configure terminal", None)
    vlan = placement.get("vlan", placement.get("default_vlan"))
    old_numbers, new_numbers = _summary(original), _summary(current)
    if new_numbers or old_numbers:
        if (
            new_numbers != old_numbers | ({vlan} if vlan else set())
            or vlan in old_numbers
        ):
            return False
    svi = f"interface Vlan{vlan}"
    if kind == "l3vnis" and svi in commands and svi not in original:
        for line in REDIRECT_DEFAULTS:
            if current.get(svi, {}).get(line) == {}:
                commands[svi][line] = {}
    return bool(commands) and _project(original, commands, current)


def _vacant(row, host, body):
    found = config_resources(body, "nxos")
    vlans = claims_for_device(row, row["fabric_id"], host, None)
    vrf = row["vrf_name"]
    if (
        vlans.intersection(found["vlans"])
        or reserved_vnis(row).intersection(found["vnis"])
        or (
            row["new_l3vni"]
            and (
                vrf in found["vrfs"]
                or re.search(rf"(?m)^ +vrf (?:member )?{re.escape(vrf)}[ \t]*$", body)
            )
        )
    ):
        fail(
            "返却対象の VLAN・VNI・VRF が Config に残っています。",
            "ALLOCATION_CONFLICT",
        )
    for allowed in re.findall(r"(?m)^ +switchport trunk allowed vlan (.+)$", body):
        value = allowed.strip()
        if value not in {"all", "none"} and vlans.intersection(vlan_set(value)):
            fail(
                "明示した trunk の許可範囲に返却対象 VLAN が残っています。",
                "ALLOCATION_CONFLICT",
            )
    for svi in re.findall(r"(?im)^ *(?:ip|ipv6) route [^\n]*?\bVlan(\d+)\b", body):
        if int(svi) in vlans:
            fail(
                "static route の出力先に返却対象 VLAN が残っています。",
                "ALLOCATION_CONFLICT",
            )
    for segment in row["segments"]:
        for af in ("ipv4", "ipv6"):
            if segment.get(af):
                prefix = ip_network(segment[af]["subnet"])
                if any(
                    prefix.overlaps(ip_network(i["subnet"]))
                    for i in found["interfaces"]
                    if i["af"].lower() == af and i["vrf"] == row["vrf_name"]
                ):
                    fail(
                        "返却対象のサブネットが Config に残っています。",
                        "ALLOCATION_CONFLICT",
                    )


def _published_commands(snapshot, path, host):
    """Bind legacy envelopes without COLLECTION_ID to the same published raw attempt."""
    phase = snapshot["phase"]
    parent = Path(path).parent
    pointer_path = parent / "current.json"
    if not pointer_path.exists():
        return None
    if (
        phase not in {"before", "rollback"}
        or parent.name != phase
        or parent.parent.name != "health"
    ):
        fail("公開 Snapshot の工程を確認できません。", "ALLOCATION_COVERAGE")
    root = parent.parent.parent
    pointer = _document(root, pointer_path)
    ident = pointer["attempt_id"]
    if (
        root.name != snapshot["change_id"]
        or pointer["change_id"] != root.name
        or pointer["phase"] != phase
        or not re.fullmatch(r"[A-Za-z0-9_-]+", ident)
        or snapshot["collection_id"] != f"{root.name}-{ident}"
    ):
        fail("公開 Snapshot と収集世代が一致しません。", "ALLOCATION_COVERAGE")
    attempt = parent / "attempts" / ident
    result = _document(root, attempt / "result.json")
    if (
        result.get("status") != "COMPLETED"
        or result.get("phase") != phase
        or result.get("attempt_id") != ident
        or result.get("change_id") != root.name
        or source_sha256(path) != pointer["snapshot_sha256"]
        or (attempt / "snapshot.json").is_symlink()
        or source_sha256(attempt / "snapshot.json") != pointer["snapshot_sha256"]
    ):
        fail("公開 attempt と Snapshot の原本が一致しません。", "ALLOCATION_COVERAGE")
    return attempt / "raw" / host / "commands"


def _bodies(snapshot, path, host):
    data = snapshot["hosts"][host]["sources"]
    src = data.get("startup_config", {})
    if src.get("parse_status") != "parsed" or src.get("partial_records"):
        fail(
            "未保存差分の返却には Before と切り戻し後の show startup-config 原本が必要です。",
            "ALLOCATION_COVERAGE",
        )

    def scope(cmd):
        return normalize_command(cmd) == "show startup-config"

    command_dir = _published_commands(snapshot, path, host)
    output, _ = _read_source(
        src,
        path,
        host,
        scope,
        collection_id=snapshot["collection_id"],
        pinned_command_dir=command_dir,
    )
    running, evidence = load_config(snapshot, path, host)
    _read_source(
        evidence,
        path,
        host,
        lambda cmd: normalize_command(cmd) == "show running-config",
        collection_id=snapshot["collection_id"],
        pinned_command_dir=command_dir,
    )
    if re.findall(r"(?m)^hostname (\S+)[ \t]*\r?$", running) != [host]:
        fail(
            "Running Config の hostname が対象機器と一致しません。",
            "ALLOCATION_COVERAGE",
        )
    startup = startup_body(output, host).decode()

    def reference(source):
        return {
            key: source[key]
            for key in ("sha256", "start_line", "end_line", "collected_at")
        }

    return (
        running,
        startup,
        dict(
            collection=snapshot["collection_id"],
            running=reference(evidence),
            startup=reference(src),
        ),
    )


def _normalized(body):
    # Only collector headers have been removed. Retain every body line, including comments.
    return body.replace("\r\n", "\n").strip("\n")


def _prior_creations(store, work, host):
    with store.allocation.read_snapshot() as (db, ledger):
        wanted = store._candidate(db, work["candidate"])
        tasks = []
        matches = []
        for prior in ledger["reservations"]:
            if (
                prior["state"] != "used"
                or prior["fabric_id"] != store.fabric
                or not prior.get("operation_ref")
            ):
                continue
            op = DesiredWork(store)._read(db, prior["operation_ref"])
            if op and op["state"] == "verified" and op["revision"] < work["revision"]:
                tasks.append((op["revision"], prior, op))
        for _, prior, op in sorted(tasks, key=lambda t: t[0], reverse=True):
            src = store._candidate(db, op["candidate"])
            changes = src["changes"]
            if (
                not wanted["devices"].get(host)
                or src["devices"].get(host) != wanted["devices"].get(host)
                or len(changes) != 1
                or changes[0]["kind"] not in ("l2vnis", "l3vnis")
                or changes[0]["before"] is not None
            ):
                continue
            kind, resource = changes[0]["kind"], changes[0]["after"]
            if not resource or host not in resource["targets"]["devices"]:
                continue
            fixed = _creation(store, db, resource, host, kind)
            if fixed != op or prior["plan_hash"] != op["artifacts"][
                "execution_plan"
            ].removeprefix("sha256:"):
                continue
            matches.append((prior, op, resource, kind))
    return matches


def restored_pair(row, host, before, before_path, rollback, rollback_path):
    if before.get("collection_id") == rollback.get("collection_id") or _timestamp(
        before["created_at"]
    ) >= _timestamp(rollback["created_at"]):
        fail("Before と切り戻し後に独立した収集原本が必要です。", "ALLOCATION_COVERAGE")
    running, startup, first = _bodies(before, before_path, host)
    restored, saved, last = _bodies(rollback, rollback_path, host)
    if _normalized(running) != _normalized(restored) or _normalized(
        startup
    ) != _normalized(saved):
        fail(
            "工程前後の Running または Startup が一致しません。", "ALLOCATION_CONFLICT"
        )
    for body in (running, startup):
        _vacant(row, host, body)
    return _normalized(running), _normalized(startup), dict(before=first, rollback=last)


def clean_pair_proof(row, host, before, before_path, rollback, rollback_path):
    running, startup, proof = restored_pair(
        row, host, before, before_path, rollback, rollback_path
    )
    if running != startup:
        fail(
            "差分なしの判定と Running／Startup の本文が一致しません。",
            "ALLOCATION_CONFLICT",
        )
    return proof


def staged_proof(store, work, row, host, before, before_path, rollback, rollback_path):
    pending, baseline, proof = restored_pair(
        row, host, before, before_path, rollback, rollback_path
    )
    owners = prior_owners(store, work, host, before, pending, baseline)
    return dict(proof, owners=owners)


def prior_owners(store, work, host, before, pending, baseline):
    """Trace an unsaved Before to its complete, still-owned chain of creations."""
    from .desired_compensation import _execution_approvals

    if pending == baseline:
        fail(
            "Running／Startup 比較原本と各 Config 本文が一致しません。",
            "ALLOCATION_CONFLICT",
        )
    owners = []
    until = _timestamp(before["created_at"])
    for prior, op, resource, kind in _prior_creations(store, work, host):
        if pending == baseline:
            break
        pair = _sources(store, op, host)
        old, new = pair["before"][0], pair["after"][0]
        if _normalized(new) != pending:
            continue
        start = _timestamp(pair["before"][1]["created_at"])
        end = _timestamp(pair["after"][1]["created_at"])
        if not start < end < until or _normalized(old) == pending:
            fail("先行工程と Before の観測順が一致しません。", "ALLOCATION_CONFLICT")
        root = Path(op["operation"])
        plan = _document(root, "plan/execution-plan.json")
        rollback_plan = _document(root, "plan/rollback-plan.json")
        if (
            canonical_sha256(plan) != op["artifacts"]["execution_plan"]
            or canonical_sha256(rollback_plan) != op["artifacts"]["rollback_plan"]
        ):
            fail("先行工程の投入計画が一致しません。", "ALLOCATION_CONFLICT")
        approvals = _execution_approvals(root, op, plan["devices"], phases=("apply",))
        closure = verified_unsaved_completion(
            open_operation_workspace(root.parent, root.name)
        )
        if not end <= _timestamp(closure["closed_at"]) < until:
            fail(
                "先行工程の終了と次の Before の順序が一致しません。",
                "ALLOCATION_CONFLICT",
            )
        config = root / plan["devices"][host]["forward_config"]
        wire = config.read_bytes()
        if (
            "sha256:" + hashlib.sha256(wire).hexdigest()
            != plan["devices"][host]["forward_sha256"]
        ):
            fail("先行工程の投入 Config が一致しません。", "ALLOCATION_CONFLICT")
        if not owned_delta(old, new, wire.decode(), effective(resource, host), kind):
            fail(
                "先行工程の承認済み Config で説明できない差分があります。",
                "ALLOCATION_CONFLICT",
            )
        owners.append(
            dict(
                operation=op["operation"],
                token=op["token"],
                reservation=prior["id"],
                approval=approvals["apply"],
                plan=op["artifacts"]["execution_plan"],
                forward=plan["devices"][host]["forward_sha256"],
                completion=closure["sha256"],
                before=op["artifacts"]["before_snapshot"],
                after=op["configuration"]["snapshot_sha256"],
            )
        )
        pending = _normalized(old)
        until = start
    if not owners or pending != baseline:
        fail(
            "未保存差分を先行作業の承認・送信・構成照合から再現できません。",
            "ALLOCATION_CONFLICT",
        )
    return owners


def recheck(store, db, state, startup):
    for device in startup.values():
        for source in device.get("unsaved", {}).get("owners", ()):
            work = DesiredWork(store)._expect(
                db, source["operation"], source["token"], {"verified"}
            )
            row = store.allocation._row(state, source["reservation"])
            if (
                row["state"] != "used"
                or row["operation_ref"] != work["operation"]
                or row["plan_hash"] != source["plan"].removeprefix("sha256:")
            ):
                fail("先行作業の割当所有が変わりました。", "ALLOCATION_STALE")
