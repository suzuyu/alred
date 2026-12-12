"""Per-relation route diagnostics over fixed work evidence, with explicit gates."""

from copy import deepcopy

from .desired_state import effective
from .health.route_leak import assess, _matches
from .health.route_leak_sources import load


def checks(change, host, before, after, before_path, after_path, *, bundles=None, separate_forwarding=False):
    old = (
        effective(change["before"], host)
        if change["before"] and host in change["before"]["targets"]["devices"]
        else None
    )
    new = (
        effective(change["after"], host)
        if change["after"] and host in change["after"]["targets"]["devices"]
        else None
    )
    old_bundle, bundle = bundles or (
        load(before, before_path, host),
        load(after, after_path, host),
    )
    relation = new or old
    resource = f"{relation['vrf']['name']} / {relation['peer_vrf']['name']} / {relation['address_family']}"
    output = []

    def emit(result, message, evidence, plane, *, retryable=False):
        output.append(
            dict(
                check_id="desired_route_leak_" + plane.lower(),
                section="operational",
                host=host,
                resource=resource,
                result=result,
                message=message,
                evidence=evidence,
                retryable=retryable,
            )
        )

    for label, value in (("Before", old_bundle), ("After", bundle)):
        for failure in value["failures"]:
            emit(
                "UNKNOWN", f"{label}: {failure['reason']}", [failure], failure["plane"]
            )
    expectations = []
    retired_expectation = None
    accepted_rts = set()
    if new:
        expectations.append(new)
    if old:
        # Enumerate concrete populations; never expand an IPv6 range to hosts.
        populations = set()
        source, receiver = (
            (old["peer_vrf"]["name"], old["vrf"]["name"])
            if old["policy"]["type"] == "import"
            else (old["vrf"]["name"], old["peer_vrf"]["name"])
        )
        af = old["address_family"]
        for value in (old_bundle, bundle):
            if value["rib"]:
                populations.update(
                    r["prefix"]
                    for r in value["rib"]["routes"]
                    if r["device"] == host
                    and r["family"] == af
                    and r["vrf"] in {source, receiver}
                )
            populations.update(
                e["prefix"]
                for d in value["bgp"]
                for e in d["entries"]
                if e["af"] == af and e["vrf"] in {source, receiver}
            )
        removed = [
            p
            for p in sorted(populations)
            if any(
                r.get("expectation", "allowed") != "forbidden" and _matches(r, p, af)
                for r in old["prefixes"]
            )
            and not any(
                r.get("expectation", "allowed") != "forbidden" and _matches(r, p, af)
                for r in (new or {}).get("prefixes", [])
            )
        ]
        if removed:
            forbidden = deepcopy(old)
            forbidden["prefixes"] = [
                dict(prefix=p, expectation="forbidden") for p in removed
            ]
            expectations.append(forbidden)
        if new:

            def rts(row):
                return set(
                    row.get("source_rts", [])
                    if row["policy"]["type"] == "import"
                    else row["policy"].get("export_rts", [])
                )

            retired_rts = rts(old) - rts(new)
            if retired_rts:
                # An unchanged prefix can retain a retired origin as a non-best
                # path. Check the withdrawn RTs independently of new RT success.
                retired = deepcopy(old)
                if retired["policy"]["type"] == "import":
                    retired["source_rts"] = sorted(retired_rts)
                else:
                    retired["policy"]["export_rts"] = sorted(retired_rts)
                retired["prefixes"] = [
                    dict(prefix=p, expectation="forbidden")
                    for p in sorted(populations)
                    if any(
                        r.get("expectation", "allowed") != "forbidden"
                        and _matches(r, p, af)
                        for r in old["prefixes"]
                    )
                ]
                if retired["prefixes"]:
                    retired_expectation = retired
                    accepted_rts = rts(new)
                    expectations.append(retired)
            if old_bundle["rib"] and bundle["rib"]:

                def originated(value):
                    return {
                        r["prefix"]
                        for r in value["rib"]["routes"]
                        if (r["device"], r["vrf"], r["family"]) == (host, source, af)
                    }

                disappeared = [
                    p
                    for p in sorted(originated(old_bundle) - originated(bundle))
                    if any(
                        r.get("expectation", "allowed") != "forbidden"
                        and _matches(r, p, af)
                        for r in new["prefixes"]
                    )
                ]
                if disappeared:
                    emit(
                        "UNKNOWN",
                        "Before の許可対象起源経路が消失しました。母集団を縮小して合格にせず、起源を再収集してください。",
                        [{"prefixes": disappeared}],
                        "population",
                    )
        if not old_bundle["rib"]:
            emit(
                "UNKNOWN",
                "Before の起源母集団が不足しているため、削除・保持範囲を確認できません。",
                [],
                "population",
            )
    for expected in expectations:
        for item in assess(expected, host=host, rib=bundle["rib"], bgp=bundle["bgp"]):
            if (
                expected is retired_expectation
                and item["plane"] == "BGP"
                and item["result"] == "FAIL"
            ):
                paths = item["evidence"].get("paths", [])
                if paths and all(set(p.get("rts", [])) & accepted_rts for p in paths):
                    item = dict(
                        item,
                        result="UNKNOWN",
                        message="旧 RT と許可中の RT が同じ path にあります。どの RT による取込かを属性だけでは特定できません。",
                    )
            emit(
                item["result"],
                item["message"],
                [item["evidence"], {"sources": bundle["sources"]}],
                item["plane"],
                retryable=item.get("retryable", False),
            )
            if item["plane"] == "BGP" and item["result"] == "PASS":
                prefix = item["evidence"].get("prefix")
                if prefix and any(
                    r.get("expectation", "allowed") != "forbidden"
                    and _matches(r, prefix, expected["address_family"])
                    for r in expected["prefixes"]
                ):
                    from .health.route_leak_evpn_check import correlate

                    source, receiver = (
                        (expected["peer_vrf"]["name"], expected["vrf"]["name"])
                        if expected["policy"]["type"] == "import"
                        else (expected["vrf"]["name"], expected["peer_vrf"]["name"])
                    )
                    correlated = correlate(
                        bundle["bgp"], bundle.get("evpn", []),
                        receiver=receiver, source=source,
                        af=expected["address_family"], prefix=prefix,
                        rts=expected.get("source_rts", [])
                        if expected["policy"]["type"] == "import"
                        else expected["policy"].get("export_rts", []),
                    )
                    emit(
                        correlated["result"],
                        "受信 VRF の起源・EVPN path 対応（通信成功とは別判定）",
                        [correlated, {"sources": bundle.get("evpn_sources", [])}],
                        "evpn",
                    )
    # These gates must not disappear when a narrower RIB/BGP check passes.
    emit(
        "UNKNOWN",
        "固定条件での連続観測の確認待ちです。単一世代の経路一致だけでは完了できません。",
        [],
        "convergence",
    )
    if not separate_forwarding:
        emit(
            "UNKNOWN",
            "FIB／必要な実通信の作業検証は未接続です。RIB／BGP・EVPN の対応は転送成功を保証しません。",
            [],
            "forwarding",
        )
    return output
