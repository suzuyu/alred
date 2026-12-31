"""Review NX-OS text in memory. Persist only approved, sanitized, offline evidence."""

from datetime import datetime, timezone
import ipaddress
import os
from pathlib import Path
import re
import stat
import tempfile

import yaml

from . import source_material as storage
from .external_config_import import _embedded_hostname, ExternalConfigImportError
from .lab_groups import read_groups
from .parsing import parse_key_value_stanzas, record_key
from .portable_evidence import (
    CATALOG_SHA256,
    _protected_text,
    create_evidence_package,
    evidence_links,
    import_evidence_package,
    load_description_rules,
    load_mappings,
    resolve_imported_digital_twin,
)
from .project import digest, encoded
from .source_material import invalid
from .secret_scan import SecretScanLimitError

LIMIT = 16 * 1024**2
HOST = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,62}")
PROMPT = re.compile(r"^([a-zA-Z0-9_.-]+)[#>]\s*(.*)$")
BAD = re.compile(
    r"--\s*more\s*--|\x1b|\x08|^\s*%|^\s*(?:error:|invalid command|permission denied|connection closed|output truncated|incomplete command)",
    re.I | re.M,
)
COMMANDS = {
    "show running-config": "running_config",
    "show lldp neighbors detail": "lldp_neighbors_detail",
    "show version": "version",
}


def read_files(paths):
    remaining = LIMIT
    result = []
    for name in paths:
        if len(result) >= 128 or Path(name).is_symlink() or not Path(name).is_file():
            invalid("通常ファイルを 128 件以内で指定してください。")
        with os.fdopen(
            os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
        ) as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                invalid("通常ファイルを指定してください。")
            raw = file.read(remaining + 1)
            remaining -= len(raw)
            if remaining < 0:
                invalid("合計 16 MiB 以内で指定してください。")
            result.append(raw.decode("utf-8"))
    return result


def _sections(text):
    lines = text.lstrip("\ufeff").splitlines()
    prompts = [
        (i, match[1], " ".join(match[2].lower().split()))
        for i, line in enumerate(lines)
        if (match := PROMPT.fullmatch(line.strip()))
    ]
    if not prompts:
        yield None, "running_config", 1, len(lines), True, "\n".join(lines)
    for i, (line, host, command) in enumerate(prompts):
        if not command:
            continue
        end, following, _ = (
            prompts[i + 1] if i + 1 < len(prompts) else (len(lines), None, "")
        )
        yield (
            host,
            COMMANDS.get(command),
            line + 2,
            end,
            following == host,
            "\n".join(lines[line + 1 : end]),
        )


def _lldp(text):
    output = []
    for stanza in parse_key_value_stanzas(text):
        keys = ("System Name", "Port id", "Local Port id")
        if all(
            re.fullmatch(r"[a-zA-Z0-9_./:-]{1,128}", stanza.get(k, "")) for k in keys
        ):
            output.append("\n".join(k + ": " + stanza[k] for k in keys))
    return "\n\n".join(output)


def _group(host, inventory):
    if not inventory:
        return {}
    row = inventory[host]
    return dict(
        site=row.get("site", ""),
        role=row.get("role", ""),
        fabric_ids=row.get("fabric_ids", []),
        site_priority=999,
        role_priority=999,
    )


def _aliases(inventory):
    aliases = {}
    if not isinstance(inventory, dict):
        invalid("機器対応表を確認してください。")
    for name, row in inventory.items():
        if (
            not isinstance(row, dict)
            or set(row) - {"aliases", "site", "fabric_ids", "role"}
            or not isinstance(row.get("aliases", []), list)
        ):
            invalid(
                "対応表には機器名、aliases、site、fabric_ids、role を指定できます。"
            )
        for alias in [name, *row.get("aliases", [])]:
            if (
                not isinstance(alias, str)
                or not HOST.fullmatch(alias)
                or aliases.setdefault(alias.lower(), name) != name
            ):
                invalid("機器名が重複しているか不正です。")
    if inventory:
        from .lab_groups import encode_groups

        encode_groups({name: _group(name, inventory) for name in inventory}, inventory)
    return aliases


def _acquisition(body, acquired):
    for line in body.splitlines():
        if not line.strip():
            continue
        if not line.startswith("!"):
            break
        if line.startswith("!Time:"):
            try:
                at = datetime.fromisoformat(line[6:].strip())
                if at.tzinfo:
                    return at.astimezone(timezone.utc).isoformat(), "header"
            except (ValueError, OverflowError):
                pass
    return acquired, "operator" if acquired else "unknown"


def _extract(files, inventory, acquired):
    aliases = _aliases(inventory)
    rows, commands, seen = [], {}, set()
    for index, text in enumerate(files, 1):
        fingerprint = digest(text)
        before = len(rows)
        for prompt, kind, start, end, closed, body in _sections(text):
            row = dict(
                file=index,
                sha256=fingerprint,
                start=start,
                end=end,
                command=kind,
                acquired_at=acquired,
                status="ready",
            )
            row["acquired_at"], row["time_source"] = _acquisition(body, acquired)
            rows.append(row)
            if len(rows) > 4096:
                invalid("入力を 4,096 区間以内に分割してください。")
            if not kind:
                row["status"] = "unsupported"
                continue
            if not closed or not body.strip() or BAD.search(body):
                row["status"] = (
                    "truncated"
                    if not closed
                    else "empty"
                    if not body.strip()
                    else "failed"
                )
                continue
            try:
                embedded = (
                    _embedded_hostname(body) if kind == "running_config" else None
                )
            except ExternalConfigImportError:
                row["status"] = "conflict"
                continue

            def canonical(value):
                if not value or not HOST.fullmatch(value):
                    return None
                return aliases.get(value.lower()) if aliases else value

            name = canonical(embedded or prompt)
            if (
                not name
                or (prompt and canonical(prompt) != name)
                or (kind == "running_config" and not embedded)
            ):
                row["status"] = "identity"
                continue
            row["host"] = name
            key = (name.lower(), kind)
            if key in seen or any(
                h.lower() == name.lower() and h != name for h in commands
            ):
                row["status"] = "duplicate"
                continue
            seen.add(key)
            if kind == "running_config":
                if not re.search(r"^interface\s+\S+", body, re.M) or re.search(
                    r"^(?:[ \t]*show[ \t]+|!Command:[ \t]*(?!show running-config[ \t]*$)\S)",
                    body,
                    re.M | re.I,
                ):
                    row["status"] = "partial"
                    continue
                body = re.sub(
                    r"(?m)^hostname[ \t]+\S+[ \t]*$", "hostname " + name, body
                )
                try:
                    body, row["redactions"] = _protected_text(body)
                except SecretScanLimitError:
                    invalid(
                        "秘密値検査の上限を超えました。資料の内容を確認してください。"
                    )
            elif kind == "lldp_neighbors_detail":
                body = _lldp(body)
                row["neighbors"] = list(parse_key_value_stanzas(body)) if body else []
            else:
                match = re.search(
                    r"(?im)^\s*NXOS:\s*version\s+([a-zA-Z0-9.()_-]{1,64})\s*$", body
                )
                row["version"] = match[1] if match else None
                body = "NXOS: version " + match[1] if match else ""
            if not body:
                row["status"] = "unparsed"
                continue
            commands.setdefault(name, {})[kind] = (
                (body.strip() + "\n").encode(),
                row["acquired_at"],
            )
        if before == len(rows):
            rows.append(dict(file=index, sha256=fingerprint, status="empty"))
    return rows, commands


def _addresses(commands):
    from .lab_transform import split_config_sections

    addresses = {}
    for name, outputs in commands.items():
        if "running_config" not in outputs:
            continue
        values = [
            m[1]
            for section in split_config_sections(outputs["running_config"][0].decode())
            if section and section[0].strip().lower() == "interface mgmt0"
            for line in section[1:]
            if (m := re.match(r"^\s*ip address\s+(\S+)", line, re.I))
        ]
        if len(values) == 1:
            try:
                addresses[name] = str(ipaddress.IPv4Interface(values[0]).ip)
            except ValueError:
                continue
    from collections import Counter

    counts = Counter(addresses.values())
    return addresses, sorted(
        h
        for h, v in commands.items()
        if "running_config" in v and (h not in addresses or counts[addresses[h]] != 1)
    )


def _observations(item, commands):
    rows = item["provenance"]["rows"]
    for row in rows:
        host, kind = row["host"], row["command"]
        if host not in commands or kind in commands[host]:
            invalid("観測機器の Config と重複のない観測項目を選択してください。")
        if kind == "lldp_neighbors_detail" and row.get("neighbors"):
            body = "\n\n".join(
                "\n".join(
                    k + ": " + record[k]
                    for k in ("System Name", "Port id", "Local Port id")
                )
                for record in row["neighbors"]
            )
            if not body or _lldp(body) != body:
                invalid("観測の LLDP に不正な項目があります。")
        elif kind == "version" and re.fullmatch(
            r"[a-zA-Z0-9.()_-]{1,64}", row.get("version") or ""
        ):
            body = "NXOS: version " + row["version"]
        else:
            invalid("観測項目を確認できません。元のファイルから再登録してください。")
        commands[host][kind] = ((body + "\n").encode(), row["acquired_at"])
    return [
        dict(host=r["host"], command=r["command"], acquired_at=r["acquired_at"])
        for r in rows
    ]


def _include(project, base, commands, groups, owner):
    item, path = storage.resolve(project, base, expected=owner)
    with tempfile.TemporaryDirectory(dir=project.path(".alred")) as temp:
        checksum = Path(temp) / "external.sha256"
        checksum.write_text(item["archive_sha256"] + "  " + path.name + "\n")
        result = import_evidence_package(
            path,
            output_dir=Path(temp) / "verified",
            imported_at=datetime.now(timezone.utc),
            checksum_file=checksum,
        )
        root = Path(result["import_dir"])
        _, configs, _ = resolve_imported_digital_twin(root)
        old = read_groups(root)
        from .evidence_yaml import load_manifest

        hosts = load_manifest((root / "collection-manifest.yaml").read_bytes())["spec"][
            "hosts"
        ]
        included = []
        for name in sorted(configs):
            if name in commands:
                continue
            if not HOST.fullmatch(name) or name.lower() in {
                h.lower() for h in commands
            }:
                invalid("機器名と採用世代を照合できません。")
            included.append(name)
            if name in old:
                groups[name] = old[name]
            commands[name] = {}
            for kind in COMMANDS.values():
                record = hosts[name]["commands"].get(kind)
                file = root / "raw" / "sanitized" / name / (kind + ".txt")
                if (
                    record
                    and file.is_file()
                    and digest(file.read_bytes()) == record["sha256"]
                ):
                    commands[name][kind] = (file.read_bytes(), record["collected_at"])
            if "running_config" not in commands[name]:
                invalid("指定世代の Config を照合できません。")
        return included


def _link_details(hosts, lldp, descriptions, confirmed):
    """Show evidence by direction without copying free-form source or warnings."""
    from collections import defaultdict

    evidence = defaultdict(set)
    peers = defaultdict(set)
    accepted = set()
    for record in confirmed:
        a, port, b, remote = record_key(record)
        accepted.update([(a, port, b, remote), (b, remote, a, port)])
    for label, records in (("LLDP", lldp), ("description", descriptions)):
        for record in records:
            key = record_key(record)
            evidence[key].add(label)
            peers[key[:2]].add(key[2:])
    result = []
    for key, sources in sorted(evidence.items()):
        a, port, b, remote = key
        if a not in hosts:
            continue
        result.append(
            dict(
                host=a,
                port=port,
                peer=b if b in hosts else None,
                peer_port=remote if b in hosts else None,
                sources=sorted(sources),
                reverse=(b, remote, a, port) in evidence,
                confirmed=key in accepted,
                conflict=len(peers[(a, port)]) > 1
                or bool(peers.get((b, remote), set()) - {(a, port)}),
            )
        )
    return result


def review(
    project,
    files,
    *,
    inventory=None,
    acquired_at=None,
    include_from=None,
    expected=None,
    accept=None,
    confirm_source=False,
    actor="cli",
    check=lambda: None,
):
    with project.locked(readonly=True) as db:
        owner = storage._source(project, db, expected)
    if (
        not 1 <= len(files) <= 128
        or sum(len(f.encode()) for f in files) > LIMIT
        or any("\0" in f for f in files)
    ):
        invalid("UTF-8 のテキストを合計 16 MiB、128 件以内で指定してください。")
    if acquired_at is not None:
        try:
            timestamp = datetime.fromisoformat(acquired_at)
            if not timestamp.tzinfo:
                raise ValueError
            acquired_at = timestamp.astimezone(timezone.utc).isoformat()
        except (ValueError, OverflowError):
            invalid("取得日時はタイムゾーン付きの ISO 8601 で指定してください。")
    inventory = {} if inventory is None else inventory
    rows, commands = _extract(files, inventory, acquired_at)
    groups = {name: _group(name, inventory) for name in commands if inventory}
    missing = sorted(
        name for name in commands if "running_config" not in commands[name]
    )
    eligible = sorted(set(commands) - set(missing))
    issues = any(row["status"] != "ready" for row in rows)
    mode = (
        "hold"
        if issues or (missing and eligible)
        else "generation"
        if eligible
        else "observation"
    )
    included, observations = [], []
    if include_from:
        if mode != "generation":
            invalid("新しい完全な Config を確認してから旧世代を指定してください。")
        base = next(
            (
                i
                for i in storage.history(project, expected=owner)
                if i["id"] == include_from
            ),
            None,
        )
        if not base:
            invalid("採用する世代を選び直してください。")
        if base["archive_sha256"]:
            included = _include(project, include_from, commands, groups, owner)
        else:
            observations = _observations(base, commands)
    addresses, unresolved = _addresses(commands)
    if unresolved:
        mode = "hold"
    if groups:
        for name in commands:
            groups.setdefault(
                name,
                dict(
                    site="",
                    role="",
                    fabric_ids=[],
                    site_priority=999,
                    role_priority=999,
                ),
            )
    lldp, desc, ambiguous, confirmed, candidates = evidence_links(
        [
            (name, {k: v[0] for k, v in values.items()})
            for name, values in commands.items()
        ],
        {h: {"device_type": "nxos"} for h in commands},
        load_mappings(None),
        load_description_rules(None),
    )
    preview = dict(
        kind="files",
        parser=1,
        project_id=owner,
        mode=mode,
        rows=rows,
        missing=missing,
        hosts=sorted(commands),
        groups=groups,
        unresolved_management=unresolved,
        include_from=include_from,
        included=included,
        observations=observations,
        inventory_sha256=digest(encoded(inventory)),
        catalog_sha256=CATALOG_SHA256,
        link_details=_link_details(commands, lldp, desc, confirmed),
        links=dict(
            lldp=len(lldp),
            description=len(desc),
            ambiguous=len(ambiguous),
            confirmed=len(confirmed),
            candidates=len(candidates),
        ),
    )
    preview["sha256"] = digest(encoded(preview))
    if accept is None:
        return preview
    if mode == "hold" or not confirm_source or accept != preview["sha256"]:
        invalid("登録先・完全な Config・入力内容を再確認してください。")
    for item in storage.history(project, expected=owner):
        if item["provenance"] == preview:
            if mode == "generation":
                storage.resolve(project, item["id"], expected=owner)
            return item
    if mode == "observation":
        return storage.observe(project, preview, actor=actor, check=check)
    now = datetime.now(timezone.utc)
    project.capacity(4 * sum(len(f.encode()) for f in files))
    with tempfile.TemporaryDirectory(dir=project.path(".alred")) as scratch:
        root = Path(scratch)
        hosts = {}
        for n, (name, values) in enumerate(sorted(commands.items())):
            host = hosts[name] = dict(
                status="success", commands={}, address=addresses[name]
            )
            for kind, (data, at) in values.items():
                file = root / f"{n}-{kind}.txt"
                file.write_bytes(data)
                host["commands"][kind] = dict(
                    status="success",
                    collected_at=at,
                    file=file.name,
                    sha256=digest(data),
                    source="external_transcript",
                )
        doc = dict(
            api_version="alred/v1",
            kind="CollectionManifest",
            metadata=dict(
                collection_id="EXT-" + accept[:32],
                change_id="external",
                phase="before",
                started_at=now.isoformat(),
                completed_at=now.isoformat(),
                timezone="UTC",
            ),
            spec=dict(profiles=["external-files"], hosts=hosts),
        )
        manifest = root / "collection-manifest.yaml"
        manifest.write_text(yaml.safe_dump(doc))
        package = create_evidence_package(
            collection_manifest=manifest,
            raw_root=root,
            profile="digital-twin",
            output_dir=root / "package",
            created_at=now,
            lab_groups=groups or None,
            check=check,
        )
        return storage.add(
            project,
            package["archive"],
            package["checksum"],
            actor=actor,
            confirm_source=True,
            check=check,
            provenance=preview,
        )
