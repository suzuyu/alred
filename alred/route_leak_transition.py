"""Offline Config contracts for the supported route-leak command subset.

This is neither an NX-OS emulator nor execution/health approval. Unknown
commands fail closed. Other configuration is retained for preservation checks;
only hashes of its sections are returned, never secret-bearing Config bodies.
"""

from copy import deepcopy
from hashlib import sha256
import re

from .config_body import extract_nxos_config
from .desired_state import effective
from .schema import canonical_sha256, validate_document, DocumentValidationError

VERSION = "route-leak-transition-2"


def _hosts(candidate):
    hosts = set()
    for change in candidate["changes"]:
        old, new = change["before"], change["after"]
        left = (old or {}).get("targets", {}).get("devices", {})
        right = (new or {}).get("targets", {}).get("devices", {})
        for host in set(left) | set(right):
            if (effective(old, host) if host in left else None) != (
                effective(new, host) if host in right else None
            ):
                hosts.add(host)
    return hosts


def _hash(text):
    return sha256(text.encode()).hexdigest()


def _body(text, host):
    if not isinstance(text, str):
        raise ValueError("Config 本文がありません。")
    body = extract_nxos_config(text.encode(), hostname=host).body.decode()
    if re.findall(r"(?m)^hostname (\S+)\s*$", body) != [host]:
        raise ValueError("Config の hostname を一意に照合できません。")
    return body


def _leaves(command):
    match = re.fullmatch(r"route-target both (\S+)( evpn)?", command)
    if match:
        return [
            f"route-target {direction} {match[1]}{match[2] or ''}"
            for direction in ("import", "export")
        ]
    return [command]


def _tree(body):
    root, stack = {}, []
    for line in body.splitlines():
        command = line.strip()
        if not command or command.startswith("!") or command in {"exit", "end"}:
            continue
        if command.startswith("banner ") or "\t" in line:
            raise ValueError("banner または tab 字下げの Config は未対応です。")
        indent = len(line) - len(line.lstrip())
        while stack and stack[-1][0] >= indent:
            stack.pop()
        if indent and not stack:
            raise ValueError("Config の親 section を確認できません。")
        if len(stack) > 64:
            raise ValueError("Config の階層が解析上限を超えています。")
        parent = stack[-1][1] if stack else root
        values = _leaves(command)
        for value in values:
            if value in parent:
                raise ValueError("Config に重複した設定があります。")
            parent[value] = {}
        stack.append((indent, parent[values[-1]]))
    seen = set()
    for key in root:
        match = re.fullmatch(r"route-map (\S+) (?:permit|deny) (\d+)", key)
        if match:
            ident = ("map", match[1], int(match[2]))
        elif match := re.match(
            r"((?:ip|ipv6) prefix-list \S+|ip extcommunity-list (?:standard|expanded) \S+) seq (\d+) ",
            key,
        ):
            ident = ("list", match[1], int(match[2]))
        else:
            continue
        if ident in seen:
            raise ValueError("Config の seq が一意ではありません。")
        seen.add(ident)
    return root


def _remove(parent, prefix, *, exact=False):
    keys = [
        k for k in parent if k == prefix or (not exact and k.startswith(prefix + " "))
    ]
    if not keys:
        raise ValueError("削除対象の設定を確認できません。")
    for key in keys:
        del parent[key]


def _entry(parent, command, prefix):
    if any(k == prefix or k.startswith(prefix + " ") for k in parent):
        raise ValueError("既存の seq／適用先を暗黙に上書きできません。")
    parent[command] = {}


def _apply(original, commands):
    root, stack = deepcopy(original), []
    for raw in commands.splitlines():
        command = raw.strip()
        if not command or command.startswith("!"):
            continue
        if ";" in command or any(ord(c) < 32 for c in command):
            raise ValueError("生成 Config に制御文字または区切りがあります。")
        if command in {"configure terminal", "end"}:
            stack = []
            continue
        if command == "exit":
            if stack:
                stack.pop()
            continue
        negative = command.startswith("no ")
        value = command[3:] if negative else command
        if m := re.fullmatch(r"vrf context (\S+)", value):
            if negative or value not in root:
                raise ValueError("既存 VRF の参照以外は未対応です。")
            stack = [("vrf", root[value])]
        elif re.fullmatch(r"address-family ipv[46] unicast", value):
            if negative or not stack or stack[0][0] != "vrf":
                raise ValueError("VRF AF の参照が不正です。")
            vrf = stack[0][1]
            if value not in vrf:
                raise ValueError("既存 VRF AF を確認できません。")
            stack = [stack[0], ("af", vrf[value])]
        elif m := re.fullmatch(r"route-map (\S+)(?: (permit|deny) (\d+))?", value):
            stack = []
            if negative:
                _remove(root, value, exact=bool(m[2]))
            elif m[2]:
                if any(
                    f"route-map {m[1]} {action} {m[3]}" in root
                    for action in ("permit", "deny")
                ):
                    raise ValueError("既存の route-map seq は上書きできません。")
                root[value] = {}
                stack = [("map", root[value])]
            else:
                raise ValueError("route-map seq がありません。")
        elif m := re.fullmatch(
            r"((?:ip|ipv6) prefix-list \S+|ip extcommunity-list (?:standard|expanded) \S+)"
            r"(?: seq (\d+))?(?: (permit|deny) (.+))?",
            value,
        ):
            stack = []
            prefix = m[1] + (f" seq {m[2]}" if m[2] else "")
            if negative:
                _remove(root, value if m[3] else prefix, exact=bool(m[3]))
            elif m[3]:
                # Legacy RT lists may omit seq. Preserve the exact statement.
                _entry(root, value, prefix if m[2] else value)
            else:
                raise ValueError("list の条件がありません。")
        elif (
            stack
            and stack[-1][0] == "map"
            and re.fullmatch(
                r"match (?:extcommunity \S+|(?:ip|ipv6) address prefix-list \S+)"
                r"|set extcommunity rt [0-9.: ]+ additive",
                value,
            )
        ):
            if negative:
                _remove(stack[-1][1], value, exact=True)
            else:
                _entry(stack[-1][1], value, value)
        elif (
            stack
            and stack[-1][0] == "af"
            and re.fullmatch(
                r"(?:import|export) map \S+|route-target (?:import|export|both) \S+(?: evpn)?",
                value,
            )
        ):
            for leaf in _leaves(value):
                parent = stack[-1][1]
                if negative:
                    _remove(parent, leaf, exact=True)
                else:
                    if " map " in leaf:
                        _entry(parent, leaf, leaf.split(" map ")[0] + " map")
                    elif leaf in parent:
                        raise ValueError("RT 設定が重複しています。")
                    else:
                        parent[leaf] = {}
        elif (
            stack
            and stack[-1][0] == "vrf"
            and re.fullmatch(r"(?:ip|ipv6) route [0-9a-fA-F:./]+ Vlan\d+", value)
        ):
            if negative:
                _remove(stack[-1][1], value, exact=True)
            else:
                _entry(stack[-1][1], value, value)
        else:
            raise ValueError("生成 Config に構成照合の未対応コマンドがあります。")
    return root


def _projection(tree):
    # Opaque section identities avoid exposing usernames/passwords, SNMP
    # communities or an unknown section's arbitrary text in API responses.
    return {_hash(key): canonical_sha256(value) for key, value in sorted(tree.items())}


def _labels(tree):
    labels = {}
    for key in tree:
        match = re.match(
            r"^(vrf context [\w.-]+|route-map [\w.-]+(?: (?:permit|deny) \d+)?"
            r"|(?:ip|ipv6) prefix-list [\w.-]+|ip extcommunity-list (?:standard|expanded) [\w.-]+)(?: |$)",
            key,
        )
        labels[_hash(key)] = match[1] if match else "その他の設定 section"
    return labels


def contract(candidate, bodies, devices):
    """Bind expected states to exact generated artifacts; no live side effects."""
    rows = {}
    changed_hosts = _hosts(candidate) | set(devices)
    for host in sorted(changed_hosts):
        row = dict(result="UNKNOWN")
        rows[host] = row
        try:
            body = _body(bodies[host], host)
            configs = devices[host]
            if not isinstance(configs, dict):
                raise ValueError("生成 Config の形式が不正です。")
            before = _tree(body)
            forward, rollback = (
                configs[k + "_config"] for k in ("forward", "rollback")
            )
            for direction, text in (("forward", forward), ("rollback", rollback)):
                if not isinstance(text, str):
                    raise ValueError("生成 Config がありません。")
                if configs[direction + "_sha256"] != _hash(text):
                    raise ValueError("生成 Config の hash が一致しません。")
            after = _apply(before, forward)
            restored = _apply(after, rollback)
            if restored != before:
                raise ValueError("生成した切り戻し Config では Before に戻りません。")
            row.update(
                result="PASS",
                before_sha256=_hash(body),
                forward_sha256=_hash(forward),
                rollback_sha256=_hash(rollback),
                before=_projection(before),
                after=_projection(after),
                sections={**_labels(before), **_labels(after)},
            )
        except ValueError as exc:
            row.update(reason=str(exc))
        except KeyError:
            row.update(reason="固定 Config・生成 Config の必須情報が不足しています。")
    value = dict(
        kind="RouteLeakConfigContract",
        version=VERSION,
        candidate_hash=candidate["candidate_hash"],
        devices=rows,
        result="PASS"
        if rows and all(r["result"] == "PASS" for r in rows.values())
        else "UNKNOWN",
        health="NOT_EVALUATED",
        executable=False,
    )
    value["hash"] = canonical_sha256(value)
    validate_document(value, kind="RouteLeakConfigContract")
    return value


def assess(candidate, before_bodies, current_bodies, *, phase, configuration_contract):
    """Compare fixed Configs, preserving UNKNOWN for missing/stale evidence.

    The caller must pin/authenticate this generated contract, snapshots and
    command provenance. Its content hash is not an authorization signature.
    """
    if phase not in {"after", "rollback"}:
        raise ValueError("phase は after または rollback を指定してください。")
    rows = []
    hosts = _hosts(candidate)
    c = configuration_contract
    try:
        validate_document(c, kind="RouteLeakConfigContract")
    except DocumentValidationError:
        c = None
    valid = (
        isinstance(c, dict)
        and c.get("kind") == "RouteLeakConfigContract"
        and c.get("version") in {"route-leak-transition-1", VERSION}
        and c.get("candidate_hash") == candidate["candidate_hash"]
        and isinstance(c.get("devices"), dict)
        and hosts <= set(c["devices"])
        and c.get("hash")
        == canonical_sha256({k: v for k, v in c.items() if k != "hash"})
    )
    if valid:
        hosts = set(c["devices"])
    for host in sorted(hosts):
        check = dict(
            kind="route_leaks", key="configuration", result="UNKNOWN", differences=[]
        )
        try:
            if not valid or c["devices"][host].get("result") != "PASS":
                raise ValueError("固定した構成照合契約がありません。")
            fixed = c["devices"][host]
            before = _body(before_bodies[host], host)
            actual = _body(current_bodies[host], host)
            if (
                _hash(before) != fixed["before_sha256"]
                or _projection(_tree(before)) != fixed["before"]
            ):
                raise ValueError("固定 Before が一致しません。")
            expected = fixed["before" if phase == "rollback" else "after"]
            observed = _projection(_tree(actual))
            check["differences"] = [
                dict(
                    field="config_section",
                    section_sha256=key,
                    section=fixed.get("sections", {}).get(
                        key, "追加・変更された設定 section"
                    ),
                    desired=expected.get(key),
                    observed=observed.get(key),
                )
                for key in sorted(set(expected) | set(observed))
                if expected.get(key) != observed.get(key)
            ]
            check.update(
                result="FAIL" if check["differences"] else "PASS",
                reason="生成 Config の反映・変更対象外の設定保全",
            )
        except (ValueError, KeyError):
            check["reason"] = "固定 Config・構成照合契約の完全性を確認してください。"
        rows.append(dict(hostname=host, result=check["result"], checks=[check]))
    result = dict(
        kind="OverlayDesiredTransitionReview",
        phase=phase,
        result="UNKNOWN"
        if not rows or any(r["result"] == "UNKNOWN" for r in rows)
        else "FAIL"
        if any(r["result"] == "FAIL" for r in rows)
        else "PASS",
        candidate_hash=candidate["candidate_hash"],
        parser_version=VERSION,
        scope="fixed_route_leak_config",
        health="NOT_EVALUATED",
        saved="NOT_EVALUATED",
        full_rollback_diff="NOT_EVALUATED",
        devices=rows,
    )
    result["hash"] = canonical_sha256(result)
    return result
