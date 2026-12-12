"""Authorized, bounded group selection using the existing Overlay resolver."""
import hashlib
import json

from ..device_groups import resolve_device_groups, DeviceGroupError
from ..project import load_text, ProjectError
from ..schema import validate_document, DocumentValidationError
from .config import WebUIError


def fail():
    raise WebUIError('WEBUI_DEVICE_GROUP_CHANGED', 'デバイスグループを確認できません。候補を再取得し、選択と対象を確認してください。', 409)


def catalog(inventory, jobs, token, project, scope):
    visible = inventory.read(token, project, scope)
    known = {row['hostname'] for row in visible['rows']}
    sources = ['settings/device-groups.yaml'] + [f"fabrics/{f['id']}/device-groups.yaml" for f in visible['fabrics']]
    with jobs.store.transaction() as db:
        jobs.access(db, token)
        _, service = inventory.registered(db, project)
    items, warnings = [], []
    for source in sources:
        try:
            path = service.path(source)
            if not path.exists():
                continue
            if not path.is_file():
                raise ValueError('regular file required')
            from .definition_editor import source_lock
            # Do not expose a candidate until its editor transaction finishes.
            with source_lock(jobs.store, path):
                with path.open('rb') as stream:
                    raw = stream.read(65537)
            if len(raw) > 65536:
                raise ValueError('size')
            document = load_text(raw.decode())
            validate_document(document, kind='OverlayDeviceGroups')
            definitions = document['spec']['device_groups']
            # Bound expansion paths before the resolver materializes their provenance.
            pending = [(name, 0) for name in definitions]
            budget = 10000
            while pending:
                name, depth = pending.pop()
                value = definitions[name]
                budget -= 1 + len(value.get('devices', []))
                if budget < 0 or depth > 16:
                    raise ValueError('expansion budget')
                pending.extend((child, depth + 1) for child in value.get('groups', []))
            resolved = resolve_device_groups(definitions)
            revision = hashlib.sha256(raw).hexdigest()
            for name, value in resolved.groups.items():
                hosts = value['devices']
                if not set(hosts) <= known:
                    continue
                items.append(dict(id=hashlib.sha256((source+'\0'+name).encode()).hexdigest(),
                                  name=name, source=source, revision=revision, hosts=hosts))
                if len(items) > 1000:
                    fail()
        except (OSError, ValueError, KeyError, ProjectError, DeviceGroupError, DocumentValidationError):
            warnings.append('読み込めない定義があります。管理者が device-groups.yaml の形式・参照・容量・配置を確認してください。')
    return dict(items=items, warnings=sorted(set(warnings)))


def selected(inventory, jobs, token, project, scope, references):
    if not references:
        return []
    available = {item['id']: item for item in catalog(inventory, jobs, token, project, scope)['items']}
    result = []
    for ref in references:
        item = available.get(ref.id)
        if not item or item['revision'] != ref.revision:
            fail()
        if item not in result:
            result.append(item)
    return sorted(result, key=lambda item: item['id'])


def evidence(selection):
    return json.dumps(dict(schema_version=1, groups=selection), ensure_ascii=False).encode()
