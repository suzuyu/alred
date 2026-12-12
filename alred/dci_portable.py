"""Bounded unmanaged DCI references portable without Project paths or IAM IDs."""
from copy import deepcopy
import json
import re

from .dci_boundaries import resolve as resolve_transport
from .project import fields, key, title, fail

KIND = 'DciBoundaryReferences'
MAX_BYTES = 4 * 1024**2
MAX_DOMAINS = 256
MAX_CIRCUITS = 20000


def names(values):
    if (not isinstance(values, list) or not values or len(values) > 10000
            or any(not isinstance(h, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,252}', h) for h in values)
            or values != sorted(set(values))):
        fail('DCI portable 参加機器は重複のない自然な hostname の整列 list にしてください。')
    return set(values)


def validate(document, selected):
    if len(json.dumps(document, ensure_ascii=False).encode()) > MAX_BYTES:
        fail("DCI portable 境界は 4 MiB 以下にしてください。")
    from .schema import validate_document
    try:
        validate_document(document, kind=KIND)
    except ValueError:
        fail("DCI portable 境界の schema を確認してください。")
    fields(document, {'schema_version', 'kind', 'inventory_revision', 'domains'})
    if (type(document.get('schema_version')) is not int or document['schema_version'] != 1
            or document.get('kind') != KIND or not isinstance(document.get('inventory_revision'), str)
            or not re.fullmatch(r'[a-f0-9]{32}(?:[a-f0-9]{32})?', document['inventory_revision'])
            or not isinstance(document.get('domains'), list) or len(document['domains']) > MAX_DOMAINS):
        fail('DCI portable 境界の version／台帳版／domain 件数を確認してください。')
    managed = set(selected)
    ids = set()
    circuits = 0
    for domain in document['domains']:
        fields(domain, {'id', 'name', 'members', 'bgws', 'rs', 'transport'})
        ident = key(domain.get('id'))
        if ident in ids:
            fail('DCI portable domain ID が重複しています。')
        ids.add(ident)
        title(domain.get('name'))
        members = names(domain.get('members'))
        bgws = names(domain.get('bgws'))
        route_servers = names(domain['rs']) if domain.get('rs') else set()
        if (len(bgws) < 2 or bgws & route_servers or members != bgws | route_servers
                or not members <= managed or 'rs' not in domain or not isinstance(domain['rs'], list)):
            fail('DCI portable 境界の BGW／RS と採用機器の全参加集合が一致しません。')
        transport = resolve_transport(domain.get('transport'), members, {h.casefold() for h in managed})
        if transport != domain['transport']:
            fail('DCI portable transport は正規化済みの定義で指定してください。')
        circuits += len(transport['circuits'])
        if circuits > MAX_CIRCUITS:
            fail('DCI portable 全回線数は 20,000 件以下にしてください。')
    if [d['id'] for d in document['domains']] != sorted(ids):
        fail('DCI portable domain は ID 順に並べてください。')
    return document


def build(domains, selected, inventory_revision):
    """Select before projection; never disclose partial-domain IDs or counts."""
    managed = set(selected)
    values = []
    for domain in domains:
        if domain.get('transport') is None or not set(domain['members']) <= managed:
            continue
        values.append({k: deepcopy(domain[k]) for k in ('id', 'name', 'members', 'bgws', 'rs', 'transport')})
    return validate(dict(schema_version=1, kind=KIND, inventory_revision=inventory_revision,
                         domains=sorted(values, key=lambda d: d['id'])), managed)


def reference_aliases(document):
    values = sorted({p["hostname"].casefold() for d in document["domains"]
                     for p in d["transport"]["pe_references"].values()})
    return {name: f"external-pe-{index:03d}" for index, name in enumerate(values, 1)}


def pseudonymize(document, hostnames):
    """Replace every administrative label, using the Package's host mapping."""
    validate(document, hostnames)
    value = deepcopy(document)
    external_names = reference_aliases(document)
    sites = sorted({p['site'] for d in value['domains'] for p in d['transport']['pe_references'].values()})
    site_names = {name: f'site-{index:03d}' for index, name in enumerate(sites, 1)}
    for index, domain in enumerate(value['domains'], 1):
        domain['id'] = f'dci-{index:03d}'
        domain['name'] = domain['id']
        for field in ('members', 'bgws', 'rs'):
            domain[field] = sorted(hostnames[h] for h in domain[field])
        transport = domain['transport']
        transport.update(provider=f'provider-{index:03d}', service_id=f'service-{index:03d}', display_name=domain['name'])
        refs = {}
        reference_ids = {}
        for number, (ident, item) in enumerate(sorted(transport['pe_references'].items()), 1):
            renamed = f'pe-{index:03d}-{number:03d}'
            reference_ids[ident] = renamed
            refs[renamed] = dict(hostname=external_names[item["hostname"].casefold()], display_name=renamed, site=site_names[item['site']])
        transport['pe_references'] = refs
        lines = {}
        for number, item in enumerate((line for _, line in sorted(transport['circuits'].items())), 1):
            line = deepcopy(item)
            line['local_hostname'] = hostnames[line['local_hostname']]
            line['pe_reference'] = reference_ids[line['pe_reference']]
            lines[f'circuit-{number:03d}'] = line
        transport['circuits'] = lines
    return validate(value, hostnames.values())


def decode(raw, selected):
    if len(raw) > MAX_BYTES:
        fail("DCI portable 境界は 4 MiB 以下にしてください。")
    def unique(items):
        values = {}
        for key, value in items:
            if key in values:
                raise ValueError("Duplicate DCI JSON key")
            values[key] = value
        return values
    try:
        value = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, UnicodeError, RecursionError):
        fail("DCI portable 境界の重複 key・JSON 形式を確認してください。")
    return validate(value, selected)
