"""Read-only BGP evidence preview from the same saved collection as Config.

This is not a work acceptance gate. RIB population and forwarding remain
explicitly UNKNOWN until the fixed HealthSnapshot workflow supplies them.
"""

from .collection_catalog import CatalogError
from .desired_state import effective
from .health.route_leak import _matches
from .health.route_leak_bgp import supported, evaluate_prefix
from .health.parsers import parse_nxos_command, ParserError
from .log_command_index import load, command_body
from .project_collections import ProjectCollections


def review(project, candidate, observation):
    catalog = ProjectCollections(project)
    output = []
    budget = 128 * 1024**2
    for host, info in observation["hosts"].items():
        relations = [
            effective(c["after"], host)
            for c in candidate["changes"]
            if c["kind"] == "route_leaks"
            and c["after"]
            and host in c["after"]["targets"]["devices"]
        ]
        if not relations:
            continue
        row = dict(hostname=host, result="UNKNOWN", checks=[], sources=[])
        output.append(row)

        def check(plane, result, message, **data):
            row["checks"].append(
                dict(plane=plane, result=result, message=message, **data)
            )

        check(
            "RIB",
            "UNKNOWN",
            "作業に固定した完全な RouteSnapshot と起源経路の母集団は、この保存 Config プレビューでは未評価です。",
        )
        check(
            "EVPN・転送", "UNKNOWN", "EVPN の伝搬・FIB・通信端点は別途確認が必要です。"
        )
        try:
            config = catalog.catalog.load(info["source"]["record_id"])
            log = catalog.latest(host, "log")
            if log is None or log["source_id"] != config["source_id"]:
                check("BGP", "UNKNOWN", "Config と同じ収集世代のログがありません。")
                continue
            if log["object"]["size"] > min(64 * 1024**2, budget):
                check("BGP", "UNKNOWN", "保存ログの解析上限を超えています。")
                continue
            budget -= log["object"]["size"]
            index = load(catalog.catalog, log)
            if index is None:
                check(
                    "BGP",
                    "UNKNOWN",
                    "ログのコマンド境界情報がありません。元 Manifest から再登録してください。",
                )
                continue
            raw = catalog.catalog.content(log["id"])
            documents = []
            for entry in index["commands"]:
                if not supported(entry["id"]):
                    continue
                source = dict(
                    record_id=log["id"],
                    command_id=entry["id"],
                    sha256=entry["sha256"],
                    start_byte=entry["start"],
                    end_byte=entry["end"],
                    collected_at=log["collected_at"],
                )
                row["sources"].append(source)
                if entry["status"] != "success":
                    check(
                        "BGP",
                        "UNKNOWN",
                        "コマンドの取得が成功していません。",
                        source=source,
                    )
                    continue
                try:
                    _, profiles = parse_nxos_command(
                        entry["id"],
                        command_body(catalog.catalog, log, raw, entry["id"]).decode(
                            "utf-8"
                        ),
                        timezone="UTC",
                        device_type="nxos",
                    )
                    value = profiles["route-leak"]["bgp"][entry["id"]]
                except (ParserError, UnicodeError) as exc:
                    check("BGP", "UNKNOWN", str(exc), source=source)
                    continue
                documents.append((value, source))
            for relation in relations:
                af = relation["address_family"]
                receiver = (
                    relation["vrf"]["name"]
                    if relation["policy"]["type"] == "import"
                    else relation["peer_vrf"]["name"]
                )
                rts = relation.get(
                    "source_rts", relation["policy"].get("export_rts", [])
                )
                tables = [
                    (d, s)
                    for d, s in documents
                    if any(
                        not e["detail"] and e["vrf"] == receiver and e["af"] == af
                        for e in d["entries"]
                    )
                ]
                if len(tables) != 1:
                    check(
                        "BGP",
                        "UNKNOWN",
                        "受信 VRF の BGP 全表を一意に確認できません。",
                        vrf=receiver,
                        af=af,
                    )
                    continue
                for rule in relation["prefixes"]:
                    prefixes = {
                        e["prefix"]
                        for d, _ in tables
                        for e in d["entries"]
                        if e["vrf"] == receiver
                        and e["af"] == af
                        and _matches(rule, e["prefix"], af)
                    }
                    if (
                        rule.get("expectation") == "required"
                        and not {"ge", "le"} & rule.keys()
                    ):
                        prefixes.add(rule["prefix"])
                    if not prefixes:
                        check(
                            "BGP",
                            "UNKNOWN",
                            "該当 prefix は保存 BGP 表にありません。起源 RIB と必須条件を確認してください。",
                            vrf=receiver,
                            af=af,
                            rule=rule,
                        )
                    if len(prefixes) > 1000:
                        check(
                            "BGP",
                            "UNKNOWN",
                            "prefix の表示上限 1,000 件を超えています。対象範囲を分けてください。",
                            vrf=receiver,
                            af=af,
                        )
                        continue
                    for prefix in sorted(prefixes):
                        matches = [
                            (d, s)
                            for d, s in documents
                            if any(
                                e["detail"]
                                and (e["vrf"], e["af"], e["prefix"])
                                == (receiver, af, prefix)
                                for e in d["entries"]
                            )
                        ]
                        evidence = evaluate_prefix(
                            matches[0][0] if len(matches) == 1 else None,
                            vrf=receiver,
                            af=af,
                            prefix=prefix,
                            expectation="allowed",
                            source_rts=rts,
                        )
                        check(
                            "BGP",
                            evidence["result"],
                            evidence["reason"],
                            vrf=receiver,
                            af=af,
                            prefix=prefix,
                            paths=evidence["paths"],
                            source=matches[0][1] if len(matches) == 1 else None,
                        )
            if not documents:
                check(
                    "BGP",
                    "UNKNOWN",
                    "対応する BGP 全表・prefix 詳細がありません。nxos-route-leak と必要な補足コマンドを収集してください。",
                )
        except CatalogError as exc:
            check("BGP", "UNKNOWN", str(exc))
    return dict(result="UNKNOWN", scope="saved-reference-preview", devices=output)
