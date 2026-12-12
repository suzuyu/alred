"""Offline DCI participant resolution; ownership remains in Project inventory."""
from .device_groups import DeviceGroupError, resolve_device_groups
from .project import digest, fail, fields, key, title, yml
from .schema import DocumentValidationError, validate_document


def groups_document(document, names):
    try:
        validate_document(document, kind="OverlayDeviceGroups")
    except DocumentValidationError:
        fail("DCI の Project 共通 group は OverlayDeviceGroups 形式で指定してください。")
    definitions = document["spec"]["device_groups"]
    if len(definitions) > 256:
        fail("Project 共通 group は 256 件以下にしてください。")
    # Bound provenance paths before the existing resolver materializes them.
    costs = {}

    def cost(name, stack=()):
        if name in stack or len(stack) >= 8 or name not in definitions:
            fail("DCI group に循環・未知参照・8 階層を超える参照があります。")
        if name in costs:
            return costs[name]
        spec = definitions[name]
        if set(spec.get("devices", [])) - names:
            fail("DCI group に Project 未登録の機器があります。")
        value = len(spec.get("devices", [])) + sum(cost(child, (*stack, name)) for child in spec.get("groups", []))
        if value > 100000:
            fail("DCI group の参照経路が多すぎます。集合の階層を簡素化してください。")
        costs[name] = value
        return value

    for name in definitions:
        key(name)
        cost(name)
    if sum(costs.values()) > 100000:
        fail("DCI group 全体の参照経路が多すぎます。")
    try:
        return resolve_device_groups(definitions)
    except DeviceGroupError:
        fail("DCI group の機器・階層・未知参照を確認してください。")


def resolve_domains(rows, fabrics, definitions):
    document = definitions.get("dci", {"schema_version": 1, "dci_domains": {}})
    fields(document, {"schema_version", "dci_domains"})
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        fail("dci.yaml の schema_version は 1 にしてください。")
    domains = document.get("dci_domains")
    if not isinstance(domains, dict) or len(domains) > 256:
        fail("dci_domains は 256 件以下の mapping にしてください。")
    by_host = {r["hostname"]: r for r in rows}
    by_fabric = {f["id"]: f for f in fabrics}
    grouped = groups_document(definitions["device-groups"], set(by_host)) if "device-groups" in definitions else None

    def selection(names):
        if (not isinstance(names, list) or not names or any(not isinstance(n, str) for n in names)
                or len(names) != len(set(names)) or not grouped or set(names) - grouped.groups.keys()):
            fail("DCI の集合には空でない既存 group の list を指定してください。")
        return sorted({h for n in names for h in grouped.groups[n]["devices"]})

    result = []
    for ident, spec in sorted(domains.items()):
        key(ident)
        fields(spec, {"display_name", "device_group", "participant_group", "endpoints", "route_servers", "transport"})
        name = title(spec.get("display_name", ident))
        endpoints = spec.get("endpoints")
        if not isinstance(endpoints, dict) or not 2 <= len(endpoints) <= 256:
            fail("DCI は 2 件以上、256 件以下の endpoint が必要です。")
        resolved = []
        for endpoint, value in sorted(endpoints.items()):
            key(endpoint)
            fields(value, {"site", "fabric", "border_gateway_groups"})
            site, fabric = value.get("site"), value.get("fabric")
            key(site); key(fabric)
            if fabric not in by_fabric:
                fail("DCI endpoint の Fabric が Project 台帳にありません。")
            members = selection(value.get("border_gateway_groups"))
            if any(by_host[h]["site"] != site or fabric not in by_host[h]["fabric_ids"]
                   or by_host[h]["role"] != "border-gateway" for h in members):
                fail("DCI の BGW group と site／所有 Fabric／border-gateway role が一致しません。")
            resolved.append(dict(id=endpoint, site=site, fabric_id=fabric, members=members))
        if len({e["site"] for e in resolved}) < 2:
            fail("DCI には異なる site が 2 つ以上必要です。")
        bgws = sorted({h for e in resolved for h in e["members"]})
        if selection([spec.get("device_group")]) != bgws:
            fail("DCI の device_group は endpoint の全 BGW の和集合と一致させてください。")
        servers = spec.get("route_servers", {})
        if not isinstance(servers, dict) or len(servers) > 256:
            fail("DCI route_servers は 256 件以下の mapping にしてください。")
        rs = []
        for server, value in sorted(servers.items()):
            key(server)
            fields(value, {"groups", "client_endpoints"})
            clients = value.get("client_endpoints")
            if (not isinstance(clients, list) or not clients or any(not isinstance(c, str) for c in clients)
                    or len(clients) != len(set(clients)) or set(clients) - endpoints.keys()):
                fail("RS の client_endpoints は既存 endpoint の空でない list にしてください。")
            members = selection(value.get("groups"))
            if set(members) & set(bgws):
                fail("同じ DCI 内で BGW と RS を同じ機器に指定できません。")
            rs.append(dict(id=server, members=members, client_endpoints=sorted(clients)))
        route_servers = sorted({h for s in rs for h in s["members"]})
        participants = sorted(set(bgws) | set(route_servers))
        if "participant_group" in spec and selection([spec["participant_group"]]) != participants:
            fail("DCI の participant_group は全 BGW と RS の和集合と一致させてください。")
        for host in route_servers:
            by_host[host]["dci_route_server"] = True
        result.append(dict(id=ident, name=name, endpoints=resolved, route_servers=rs,
                           members=participants, bgws=bgws, rs=route_servers,
                           fabric_ids=sorted({e["fabric_id"] for e in resolved})))
        if 'transport' in spec:
            from .dci_boundaries import resolve
            result[-1]['transport']=resolve(spec['transport'],set(participants),{h.casefold() for h in by_host})
    if sum(len(d.get('transport',{}).get('circuits',{})) for d in result)>20000:
        fail('Project 全体の DCI 回線は 20,000 件以下にしてください。')
    return result


def domain_outputs(plan, metadata, previous):
    live = {d["id"]: d for d in plan.get("dci_domains", [])}
    prior = {d["id"]: d for d in previous.get("dci_domains", [])} if previous else {}
    files = {}
    for ident in sorted(live.keys() | prior.keys()):
        domain = live.get(ident)
        files[f"dci/{ident}/hosts.yaml"] = yml({"all": {"hosts": {
            h: plan["hosts"][h] for h in domain["members"]} if domain else {}}})
        files[f"dci/{ident}/context.yaml"] = yml(dict(
            schema_version=1, project_id=metadata["id"], dci_id=ident,
            inventory_revision=plan["id"], active=bool(domain),
            project_root="../..", collections_root="../../collections", operations_root="operations",
            operation_store_id=digest(metadata["id"] + ":dci:" + ident)[:32],
            participants=domain or {}))
    return files
