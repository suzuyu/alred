"""Pure projections of sanitized Config and verified NTP command slices."""

import ipaddress
import re
from .config_search import ConfigSearch, config_lines
from .config_body import ConfigBodyError
from .health.ntp_state import ntp_state_view, NtpEvidenceError
from .health.parsers import parse_nxos_command, ParserError
from .collection_catalog import sha

VERSION = "survey-1"


def endpoint(value):
    if "%" not in value:
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            pass
    host = value.removesuffix(".")
    if (
        len(host) > 253
        or not re.search("[a-zA-Z]", host)
        or not all(
            re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
            for label in host.split(".")
        )
        or host.lower()
        in {"masked", "redacted", "prefer", "vrf", "use-vrf", "key", "source", "iburst"}
    ):
        raise ConfigBodyError("設定先を確認できません。")
    return host.lower()


def server(tokens, eos):
    args = list(tokens)
    vrf = None
    if eos and len(args) >= 2 and args[0] == "vrf":
        _, vrf, *args = args
    if not args:
        raise ConfigBodyError("設定先がありません。")
    name = endpoint(args.pop(0))
    prefer = False
    while args:
        opt = args.pop(0)
        if opt == "prefer" and not prefer:
            prefer = True
        elif opt == "use-vrf" and not eos and vrf is None and args:
            vrf = args.pop(0)
        else:
            raise ConfigBodyError("未対応の引数です。")
    if vrf is not None and (
        not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", vrf)
        or vrf.lower() in {"masked", "redacted"}
    ):
        raise ConfigBodyError("VRF が不明です。")
    return name, vrf, prefer


def declarations(view, host, relation, query: ConfigSearch | None = None, argument=0):
    eos = view.normalizer_version == "eos-config-body-1"
    found = {}
    negative = set()
    for number, raw, modified in config_lines(view, hostname=host):
        if raw.rstrip().endswith("\\") or len(raw) > 65536:
            raise ConfigBodyError("設定行が不完全です。")
        words = raw.split()
        if modified:
            words = words[1:]
        if not words:
            continue
        vrf = None
        prefer = False
        if relation == "lines":
            if not query.matches(raw, modified):
                continue
            name = query.term
            if argument:
                pos = len(name.split()) + argument - 1
                if (
                    pos >= len(words)
                    or not re.fullmatch("[a-zA-Z0-9_.:-]{1,128}", words[pos])
                    or words[pos].lower() in {"masked", "redacted"}
                ):
                    raise ConfigBodyError("引数を確認できません。")
                name = words[pos]
        elif relation == "features":
            if words[0].lower() != "feature":
                continue
            if (
                raw[0].isspace()
                or len(words) != 2
                or words[1].lower() in {"masked", "redacted"}
                or not re.fullmatch("[a-zA-Z0-9_-]{1,64}", words[1])
            ):
                raise ConfigBodyError("feature 宣言を確認できません。")
            name = words[1].lower()
        elif relation == "ntp_servers":
            if [w.lower() for w in words[:2]] != ["ntp", "server"]:
                continue
            if raw[0].isspace():
                raise ConfigBodyError("NTP の文脈が不明です。")
            name, vrf, prefer = server(words[2:], eos)
        else:
            raise ValueError(relation)
        if modified:
            negative.add((name, vrf))
            continue
        item = found.setdefault(
            (name, vrf, prefer),
            dict(value=name, vrf=vrf, prefer=prefer, line=number, occurrences=0),
        )
        item["occurrences"] += 1
        if len(found) > 512:
            raise ConfigBodyError("設定先が多すぎます。")
    if relation != "lines" and any((v, r) in negative for v, r, _ in found):
        raise ConfigBodyError("設定が競合しています。")
    return list(found.values())


def synchronization(raw, index):
    """Use only the indexed, successful NTP columns of the same host log."""
    if not index:
        return None
    sources = {}
    ntp = {}
    for entry in index["commands"]:
        ident = entry["id"]
        if ident not in {"ntp_status", "ntp_peers", "ntp_peer_status"}:
            continue
        text = raw[entry["start"] : entry["end"]]
        if sha(text) != entry["sha256"] or entry["status"] != "success":
            return None
        try:
            parsed, _ = parse_nxos_command(ident, text.decode())
        except (ParserError, UnicodeError):
            return None
        ntp.update(parsed["ntp"])
        sources[ident] = {"status": "success", "parse_status": "parsed"}
    try:
        state = ntp_state_view({"sources": sources, "common": {"ntp": ntp}})
    except NtpEvidenceError:
        return None
    if not state["configured"] or state["synchronized"] is None:
        return None
    return dict(
        value="yes" if state["synchronized"] else "no",
        commands=sorted(sources),
        peers=state["selected_peers"],
    )
