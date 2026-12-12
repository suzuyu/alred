"""NX-OS BGP evidence. Parsing never implies RIB or forwarding success."""

from __future__ import annotations

import hashlib
import ipaddress
import re

from ..schema import validate_document

VERSION = "1.1"
HEADER = re.compile(
    r"^BGP routing table information for VRF (.+), address family (IPv4 Unicast|IPv6 Unicast|L2VPN EVPN)$"
)
TYPES = {
    "i": "internal",
    "e": "external",
    "c": "confed",
    "l": "local",
    "a": "aggregate",
    "r": "redist",
    "I": "injected",
}


class BgpEvidenceError(ValueError):
    pass


def command_scope(command):
    """Only known CLI syntax; VRF case is significant and never shell-expanded."""
    match = re.fullmatch(
        r"show bgp vrf ([A-Za-z0-9_.-]+) (ipv[46]) unicast(?: ([0-9A-Fa-f:./]+))?",
        command.strip(),
        re.I,
    )
    if not match:
        return None
    vrf, af, prefix = match.groups()
    af = af.lower()
    if prefix:
        try:
            prefix = str(ipaddress.ip_network(prefix, strict=True))
            if ipaddress.ip_network(prefix).version != int(af[-1]):
                return None
        except ValueError:
            return None
    if vrf.lower() == "all" and not prefix:
        return dict(identifier=f"bgp_{af}_all_vrfs", vrf=None, af=af, prefix=None)
    suffix = hashlib.sha256(f"{vrf}\0{prefix or ''}".encode()).hexdigest()[:16]
    return dict(
        identifier=f"bgp_{af}_{'detail' if prefix else 'table'}_{suffix}",
        vrf=vrf,
        af=af,
        prefix=prefix,
    )


def supported(identifier):
    return bool(
        re.fullmatch(
            r"bgp_ipv[46]_(?:all_vrfs|(?:detail|table)_[0-9a-f]{16})", identifier
        )
    )


def _network(raw, af):
    if af == "evpn":
        match = re.fullmatch(r"\[5\]:\[\d+\]:\[\d+\]:\[(\d+)\]:\[([^]]+)\]/\d+", raw)
        if not match:
            raise BgpEvidenceError("unsupported EVPN NLRI")
        raw = f"{match[2]}/{match[1]}"
    try:
        net = ipaddress.ip_network(raw, strict=True)
        if af != "evpn" and net.version != int(af[-1]):
            raise ValueError()
        return str(net)
    except ValueError as exc:
        raise BgpEvidenceError("invalid prefix/AF") from exc


def imported_prefix(path, af):
    """Normalize the retained import NLRI without guessing its address family.

    This adds no fields to the existing parser document. Unknown import-source
    syntax remains unresolved for callers correlating distinct control planes.
    """
    rd, origin = path.get("source_rd"), path.get("imported_from", "")
    if not rd or not origin.startswith(rd + ":"):
        return None
    payload = origin[len(rd) + 1:]
    if path.get("source_vrf"):
        suffix = f" (VRF {path['source_vrf']})"
        if not payload.endswith(suffix):
            return None
        payload = payload[:-len(suffix)]
    elif not payload.startswith("[5]:"):
        return None
    try:
        return _network(payload, af if path.get("source_vrf") else "evpn")
    except BgpEvidenceError:
        return None


def parse(text):
    if not text.strip() or re.search(r"(?im)^\s*(?:%|ERROR:)|--More--|\x1b", text):
        raise BgpEvidenceError("empty or failed BGP output")
    lines = text.splitlines()
    entries = []
    scopes = []
    vrf = af = rd = None
    entry = path = None
    table = False
    pending = None
    pending_fields = []
    current_prefix = None

    def table_fields(item, fields, number):
        if not fields:
            return False
        try:
            item["paths"][0]["next_hop"] = str(ipaddress.ip_address(fields[0]))
        except ValueError as exc:
            raise BgpEvidenceError("invalid table next-hop") from exc
        complete = fields[-1] in {"i", "e", "?"}
        numeric = fields[1:-1] if complete else fields[1:]
        if any(not re.fullmatch(r"[0-9.{}(),]+", token) for token in numeric):
            raise BgpEvidenceError("unknown BGP table columns")
        if complete and len(fields) < 4:
            raise BgpEvidenceError("incomplete BGP table columns")
        item["paths"][0]["line_end"] = number
        return complete

    def finish():
        if entry is None:
            return
        if len(entry["paths"]) != entry["declared_paths"]:
            raise BgpEvidenceError("BGP declared path count mismatch")
        if sum(p["best"] for p in entry["paths"]) != (1 if entry["best_index"] else 0):
            raise BgpEvidenceError("BGP best path count mismatch")
        if entry["best_index"] > len(entry["paths"]):
            raise BgpEvidenceError("BGP best path index out of range")
        if entry["best_index"] and not entry["paths"][entry["best_index"] - 1]["best"]:
            raise BgpEvidenceError("BGP best path index disagrees")
        for p in entry["paths"]:
            if "next_hop" not in p:
                raise BgpEvidenceError("incomplete BGP path")
        entries.append(entry)

    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line:
            continue
        if match := HEADER.fullmatch(line):
            finish()
            if pending:
                raise BgpEvidenceError("incomplete wrapped BGP table row")
            vrf = match[1]
            af = {"IPv4 Unicast": "ipv4", "IPv6 Unicast": "ipv6", "L2VPN EVPN": "evpn"}[
                match[2]
            ]
            scopes.append(dict(vrf=vrf, af=af))
            entry = path = rd = None
            table = False
            current_prefix = None
            continue
        if vrf is None:
            raise BgpEvidenceError("BGP VRF/AF header missing")
        if pending:
            pending_fields.extend(line.split())
            if table_fields(pending, pending_fields, number):
                entries.append(pending)
                pending = None
                pending_fields = []
            continue
        if line.startswith("Route Distinguisher:"):
            finish()
            entry = path = None
            rd = line.split()[2]
            continue
        if match := re.fullmatch(
            r"BGP routing table entry for (.+), version \d+", line
        ):
            finish()
            entry = dict(
                vrf=vrf,
                af=af,
                prefix=_network(match[1], af),
                rd=rd,
                detail=True,
                paths=[],
                line=number,
                declared_paths=-1,
                best_index=0,
            )
            path = None
            continue
        if match := re.fullmatch(r"Paths: \((\d+) available, best #(\d+)\)", line):
            if entry is None or entry["declared_paths"] != -1:
                raise BgpEvidenceError("unexpected BGP path count")
            entry.update(declared_paths=int(match[1]), best_index=int(match[2]))
            continue
        if line.startswith("Path type: i-internal,"):
            continue
        if line.startswith("Path type:"):
            match = re.fullmatch(
                r"Path type: (\w+), path is (valid|invalid\([^)]*\))(.*)", line
            )
            if entry is None or not match or match[1] not in TYPES.values():
                raise BgpEvidenceError("unknown BGP path state")
            tail = match[3]
            path = dict(
                type=match[1],
                valid=match[2] == "valid",
                deleted="is deleted" in tail,
                best="is best path" in tail,
                rts=[],
                rts_observed=False,
                line_start=number,
                line_end=number,
            )
            if path["deleted"] and path["valid"]:
                raise BgpEvidenceError("contradictory BGP path state")
            entry["paths"].append(path)
            continue
        if path is not None:
            path["line_end"] = number
            if line.startswith("Imported from "):
                origin = line[len("Imported from ") :]
                path["imported_from"] = origin
                if m := re.fullmatch(r"(.+):(.+/\d+) \(VRF ([^)]+)\)", origin):
                    path["source_vrf"] = m[3]
                # RD is two components; preserve full NLRI separately for IPv6.
                if m := re.match(r"([^:]+:\d+):", origin):
                    path["source_rd"] = m[1]
            if match := re.fullmatch(
                r"(\S+) \(metric \d+\) from (\S+) \(([^)]+)\)", line
            ):
                try:
                    path.update(
                        next_hop=str(ipaddress.ip_address(match[1])),
                        peer=str(ipaddress.ip_address(match[2])),
                    )
                except ValueError as exc:
                    raise BgpEvidenceError("invalid BGP next-hop") from exc
            if line.startswith(("Extcommunity:", "RT:")):
                path["rts_observed"] = True
                tokens = [t[3:] for t in line.split() if t.startswith("RT:")]
                if any(not re.fullmatch(r"[0-9.]+:\d+", t) for t in tokens):
                    raise BgpEvidenceError("incomplete RT attributes")
                path["rts"] = sorted(set(path["rts"] + tokens))
            continue
        if line.startswith("Network") and "Next Hop" in line:
            table = True
            continue
        if table:
            # NX-OS uses three flag columns, then prefix or next-hop continuation.
            flags = raw[:3]
            if (
                len(flags) != 3
                or flags[2] not in TYPES
                or any(c not in " sxSdh*>|&2" for c in flags[:2])
            ):
                raise BgpEvidenceError("unknown BGP table row/flags")
            fields = raw[3:].split()
            if not fields:
                raise BgpEvidenceError("missing BGP table row")
            if "/" in fields[0]:
                current_prefix = _network(fields.pop(0), af)
            if current_prefix is None:
                raise BgpEvidenceError("BGP continuation without prefix")
            p = dict(
                type=TYPES[flags[2]],
                valid="*" in flags,
                deleted="x" in flags,
                best=">" in flags,
                rts=[],
                rts_observed=False,
                line_start=number,
                line_end=number,
            )
            item = dict(
                vrf=vrf,
                af=af,
                prefix=current_prefix,
                rd=None,
                detail=False,
                paths=[p],
                line=number,
                declared_paths=1,
                best_index=1 if p["best"] else 0,
            )
            if table_fields(item, fields, number):
                entries.append(item)
            else:
                pending = item
                pending_fields = fields
    finish()
    if pending or not scopes or not entries:
        # Header-only/table-only cannot prove an empty BGP table.
        raise BgpEvidenceError("BGP evidence is incomplete or empty")
    result = dict(
        schema_version=1, parser_version=VERSION, scopes=scopes, entries=entries
    )
    validate_document(result, kind="RouteLeakBgpEvidence")
    return result


def evaluate_prefix(
    evidence, *, vrf, af, prefix, expectation, source_rts=(), source_vrf=None
):
    """One prefix only. Never promote this result to whole-relation verification."""
    if expectation not in {"allowed", "forbidden"}:
        raise ValueError("invalid expectation")
    if evidence is None:
        return dict(result="UNKNOWN", reason="BGP evidence missing", paths=[])
    validate_document(evidence, kind="RouteLeakBgpEvidence")
    prefix = _network(prefix, af)
    entries = [
        e
        for e in evidence["entries"]
        if (e["vrf"], e["af"], e["prefix"]) == (vrf, af, prefix)
    ]
    if not entries or any(not e["detail"] for e in entries):
        return dict(result="UNKNOWN", reason="matching BGP detail missing", paths=[])
    valid = [p for e in entries for p in e["paths"] if p["valid"] and not p["deleted"]]
    matching = [
        p for p in valid
        if (not source_rts or (p.get("rts_observed") and set(source_rts).intersection(p["rts"])))
        and (not source_vrf or p.get("source_vrf") == source_vrf)
    ]
    if expectation == "forbidden" and matching:
        return dict(result="FAIL", reason=f"forbidden: {len(matching)} matching valid paths", paths=matching)
    if source_rts and any(not p.get("rts_observed") for p in valid):
        return dict(result="UNKNOWN", reason="RT attributes missing", paths=valid)
    if source_vrf and any("source_vrf" not in p for p in valid):
        return dict(
            result="UNKNOWN",
            reason="source VRF cannot be resolved for every path",
            paths=valid,
        )
    passed = bool(matching) if expectation == "allowed" else not matching
    return dict(
        result="PASS" if passed else "FAIL",
        reason=f"{expectation}: {len(matching)} matching valid paths",
        paths=matching,
    )
