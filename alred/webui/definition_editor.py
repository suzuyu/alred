"""Administrator-only definition editing with pinned previews and recoverable writes."""
from contextlib import contextmanager, nullcontext
from copy import deepcopy
import difflib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys

import yaml
from ruamel.yaml import YAML

from ..cable_rules import default_catalog, EMPTY_COLORS, validate as validate_cables, import_csv, export_csv
from ..location_codec import DEFAULT_RULES as LOCATION_RULES, validate_rules as validate_location_rules
from ..collection_catalog import CatalogError
from ..constants import DEFAULT_ROLES, DEFAULT_MAPPINGS, DEFAULT_DESCRIPTION_RULES
from ..project import load_text, normalize_definitions, yml, ProjectError
from ..schema import validate_document
from ..device_groups import resolve_group_document
from ..runtime_locks import LockRoot
from .config import WebUIError, atomic_private, private_directory
from .audit_usage import require_capacity

from .evidence_imports import DEFAULT_LIMITS as EVIDENCE_LIMITS, validate_policy

LIMIT = 65536
KINDS = ('transceiver_catalog', 'cable_colors', 'location_rules', 'roles', 'sites', 'fabrics', 'mappings', 'description_rules', 'device_groups', 'health_observation', 'config_storage')
DEFAULTS = dict(ssh_bastion={'schema_version': 1, 'ssh_profiles': {}, 'ssh_routes': {}}, transceiver_catalog=default_catalog(), cable_colors=EMPTY_COLORS, location_rules=LOCATION_RULES, evidence_import=dict(EVIDENCE_LIMITS), config_storage={'schema_version': 1, 'git': {'enabled': False, 'content': 'sanitized'}}, health_observation={'schema_version': 1, 'reviewed_at': '', 'max_age_hours': 168, 'devices': {}}, roles=DEFAULT_ROLES, sites={'site_detection': {}}, fabrics={'schema_version': 1, 'fabric_instances': {}},
                mappings=DEFAULT_MAPPINGS, description_rules=DEFAULT_DESCRIPTION_RULES,
                device_groups={'api_version': 'alred/v1', 'kind': 'OverlayDeviceGroups', 'metadata': {'name': 'device-groups'}, 'spec': {'device_groups': {}}})


def fail(message, code='WEBUI_DEFINITION_INVALID', status=422):
    raise WebUIError(code, message, status)


def digest(raw):
    return hashlib.sha256(raw).hexdigest() if raw is not None else 'missing'


@contextmanager
def source_lock(store, path):
    lease = LockRoot(store.state / 'runtime-locks').acquire(['output:definition-' + digest(str(path).encode())], 'definition-editor')
    try:
        yield
    finally:
        lease.release()


def topology_definition(store, project, settings, kind):
    """Read a validated rendering definition in the same order for both diagrams."""
    filename = {
        "location_rules": "location-rules",
        "transceiver_catalog": "transceiver-catalog",
        "cable_colors": "CableColor",
    }.get(kind, kind)
    source = project.path(f"settings/{filename}.yaml")
    with source_lock(store, source):
        raw = regular(source)
    if raw is None and settings and kind in settings.definitions:
        source = settings.definitions[kind]
        with source_lock(store, source):
            raw = regular(source)
    if raw is not None:
        validate(kind, parse(raw))
    content = raw.decode("utf-8") if raw is not None else yaml.safe_dump(DEFAULTS[kind])
    return content, dict(
        path=str(source) if raw is not None else None,
        sha256=digest(content.encode()),
        builtin=raw is None,
    )


def regular(path):
    for part in [path, *path.parents]:
        if part.is_symlink():
            fail('定義の保存先に symlink は使用できません。')
    if not path.exists():
        return None
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
            fail('定義は 64 KiB 以下の通常ファイルにしてください。')
        raw = os.read(fd, LIMIT + 1)
        if len(raw) > LIMIT:
            fail('定義は 64 KiB 以下にしてください。')
        return raw
    finally:
        os.close(fd)


def parse(raw):
    try:
        if len(raw) > LIMIT:
            raise ValueError()
        if any(isinstance(t, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken, yaml.tokens.TagToken)) for t in yaml.scan(raw)):
            raise ValueError()
        value = load_text(raw.decode('utf-8'))
        remaining = [5000]
        def walk(v, depth=0):
            remaining[0] -= 1
            if depth > 20 or remaining[0] < 0:
                raise ValueError()
            if isinstance(v, dict):
                if any(not isinstance(k, str) or k == '<<' for k in v):
                    raise ValueError()
                for child in v.values():
                    walk(child, depth + 1)
            elif isinstance(v, list):
                for child in v:
                    walk(child, depth + 1)
        walk(value)
        return value
    except (ValueError, yaml.YAMLError, ProjectError, RecursionError):
        fail('YAML の形式・重複キー・秘密値・alias・サイズ・階層を確認してください。')


def rendered(raw, value):
    """Preserve untouched comments/order/styles; changes are applied recursively."""
    if raw is not None and json.dumps(parse(raw), sort_keys=True) == json.dumps(value, sort_keys=True):
        return raw
    serializer = YAML()
    serializer.preserve_quotes = True
    old = serializer.load(raw.decode()) if raw is not None else None
    def patch(before, after):
        if json.dumps(before, sort_keys=True) == json.dumps(after, sort_keys=True):
            return before
        if isinstance(before, dict) and isinstance(after, dict):
            for k in list(before):
                if k not in after:
                    del before[k]
            for k, v in after.items():
                before[k] = patch(before.get(k), v)
            return before
        if isinstance(before, list) and isinstance(after, list):
            # Keep comments associated with unchanged list elements when reordering.
            from ruamel.yaml.comments import CommentedSeq
            result = CommentedSeq()
            if hasattr(before, 'ca'):
                result.ca.comment = deepcopy(before.ca.comment)
                if before.fa.flow_style():
                    result.fa.set_flow_style()
            for i, v in enumerate(after):
                match = next((j for j, x in enumerate(before) if x == v), i if i < len(before) else None)
                result.append(patch(deepcopy(before[match]) if match is not None else None, v))
                if match is not None and hasattr(before, 'ca') and match in before.ca.items:
                    result.ca.items[i] = deepcopy(before.ca.items[match])
            return result
        return before if type(before) is type(after) and before == after else after
    out = io.StringIO()
    serializer.dump(patch(old, value), out)
    result = out.getvalue().encode()
    if parse(result) != value:
        fail('元定義を保持して変換できません。')
    return result


def validate(kind, value, hosts=None):
    """Reuse CLI validators; reject fields the permissive legacy loaders ignore."""
    try:
        if kind in {'roles', 'sites', 'fabrics'}:
            normalize_definitions({kind: yml(value)}, None)
            for axis in ('role_detection', 'site_detection', 'fabric_detection', 'infrastructure_detection'):
                for rule in value.get(axis, {}).values():
                    if 'priority' in rule and type(rule['priority']) is not int:
                        raise ValueError()
            if kind == 'fabrics':
                from ..project import classify
                # Full member consistency is tested against the published inventory, when available.
                defaults = deepcopy({k: DEFAULTS[k] for k in ('roles', 'sites', 'fabrics')})
                defaults['fabrics'] = value
                names = hosts
                if names is None:
                    names = list(value.get('host_overrides', {}))
                    for instance in value.get('fabric_instances', {}).values():
                        members = instance.get('members', [])
                        if not isinstance(members, list) or any(not isinstance(h, str) for h in members):
                            raise ValueError()
                        names.extend(members)
                fake = {h: {'ansible_host': '192.0.2.1'} for h in names}
                classify(fake, defaults, allow_empty=True)
        elif kind in {'transceiver_catalog', 'cable_colors'}:
            try:
                validate_cables(value)
                expected = 'TransceiverCatalog' if kind == 'transceiver_catalog' else 'CableColorRules'
                if value['kind'] != expected:
                    fail('選択した定義と kind が一致しません。')
            except CatalogError as exc:
                fail(str(exc))
        elif kind == 'location_rules':
            try:
                validate_location_rules(value)
            except CatalogError as exc:
                fail(str(exc))
        elif kind == 'ssh_bastion':
            from ..ssh_bastion import validate as validate_bastion
            validate_bastion(value)
        elif kind == 'evidence_import':
            validate_policy(value)
        elif kind == 'config_storage':
            from ..config_storage import validate as validate_storage
            validate_storage(value)
        elif kind == 'health_observation':
            from ..health.observation import validate_relations
            validate_relations(value, hosts)
        elif kind == 'device_groups':
            return resolve_group_document(value, hosts).groups
        elif kind == 'mappings':
            if set(value) - set(DEFAULT_MAPPINGS):
                raise ValueError()
            for k, v in value.items():
                if k.endswith('_map'):
                    if not isinstance(v, dict) or any(not isinstance(x, str) or not isinstance(y, str) or not x for x, y in v.items()):
                        raise ValueError()
                elif not isinstance(v, list) or any(not isinstance(x, str) or not x for x in v):
                    raise ValueError()
        elif kind == 'description_rules':
            if set(value) != {'description_rules'} or not isinstance(value['description_rules'], list) or len(value['description_rules']) > 100:
                raise ValueError()
            names = set()
            for rule in value['description_rules']:
                if set(rule) != {'name', 'regex'} or not all(isinstance(v, str) and v for v in rule.values()) or rule['name'] in names or len(rule['regex']) > 4096:
                    raise ValueError()
                names.add(rule['name'])
                if 'remote_host' not in re.compile(rule['regex']).groupindex:
                    raise ValueError()
        return {}
    except (ValueError, KeyError, TypeError, AttributeError, ProjectError, re.error):
        fail('定義の型・対応項目・参照・条件を確認してください。既存 CLI と互換の形式が必要です。')


class Definitions:
    def __init__(self, settings, store, inventory, jobs):
        self.settings, self.store, self.inventory, self.jobs = settings, store, inventory, jobs

    def admin(self, token):
        with self.store.transaction() as db:
            _, error = self.store._administrator(db, token, 'definition.read')
            if error:
                raise error

    def sources(self, token, project=None):
        self.admin(token)
        sources = []
        def add(kind, path, scope, hosts=None):
            sources.append(dict(id=digest(str(path).encode()), kind=kind, path=str(path), scope=scope, hosts=hosts))
        add("ssh_bastion", self.store.state / "ssh-bastion-profiles.yaml", "サーバー共通")
        add("evidence_import", self.store.state / "evidence-import-policy.yaml", "サーバー共通")
        for kind, path in self.settings.definitions.items():
            add(kind, path, 'サーバー共通')
        if project:
            data = self.inventory.read(token, project)
            with self.store.transaction() as db:
                _, service = self.inventory.registered(db, project)
            hosts = [r['hostname'] for r in data['rows']]
            for kind in KINDS:
                name = {'transceiver_catalog': 'transceiver-catalog', 'cable_colors': 'CableColor', 'location_rules': 'location-rules', 'device_groups': 'device-groups', 'health_observation': 'health-observation', 'config_storage': 'config-storage'}.get(kind, kind)
                add(kind, service.path(f'settings/{name}.yaml'), 'Project', hosts)
            for f in data['fabrics']:
                add('device_groups', service.path(f"fabrics/{f['id']}/device-groups.yaml"), f"Fabric: {f['name']}", [r['hostname'] for r in data['rows'] if f['id'] in r['fabric_ids']])
        # Same physical file has one identity even if registered in two contexts.
        return list({s['id']: s for s in sources}.values())

    def source(self, token, ident, project=None):
        item = next((s for s in self.sources(token, project) if s['id'] == ident), None)
        if item is None:
            fail('定義ファイルが見つかりません。', 'WEBUI_SCOPE_NOT_FOUND', 404)
        return item

    @contextmanager
    def locked(self, source):
        with source_lock(self.store, source['path']):
            yield

    def folder(self, source):
        root = self.store.state / 'definitions'
        private_directory(root)
        folder = root / source['id']
        private_directory(folder)
        return folder

    def recover(self, source):
        folder = self.folder(source)
        pending = folder / 'pending.json'
        if not pending.exists():
            return
        record = json.loads(pending.read_text())
        path = Path(source['path'])
        current = regular(path)
        if digest(current) not in {record['before'], record['after']}:
            fail('定義保存の復旧中に外部変更を検出しました。管理者が履歴と保存先を確認してください。', 'WEBUI_DEFINITION_RECOVERY', 409)
        with self.store.transaction() as db:
            committed = db.execute('SELECT value FROM metadata WHERE key=?', ('definition:' + source['id'],)).fetchone()
        if not committed or committed[0] != record['update_id']:
            if digest(current) == record['after']:
                if record['before'] == 'missing':
                    path.unlink()
                else:
                    previous = regular(folder / (record['before'] + '.yaml'))
                    if digest(previous) != record['before']:
                        fail('復旧用履歴の hash が一致しません。', 'WEBUI_DEFINITION_RECOVERY', 409)
                    atomic_private(path, previous)
            record['outcome'] = 'rolled-back'
        else:
            if digest(current) != record['after']:
                fail('保存済み定義と commit 記録が一致しません。', 'WEBUI_DEFINITION_RECOVERY', 409)
            record['outcome'] = 'saved'
        atomic_private(folder / (record['update_id'] + '.json'), json.dumps(record).encode())
        pending.unlink()

    def read(self, token, ident, project=None):
        source = self.source(token, ident, project)
        with self.locked(source):
            self.recover(source)
            raw = regular(Path(source['path']))
            text = raw if raw is not None else yml(DEFAULTS[source['kind']]).encode()
            error = ''
            try:
                value = parse(text)
                # A new group file starts empty; only saved candidates must resolve nonempty.
                if raw is not None:
                    validate(source['kind'], value, source['hosts'])
            except WebUIError as exc:
                value, error = None, str(exc)
            records = sorted(self.folder(source).glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True)[:50]
            history = [json.loads(p.read_text()) for p in records if p.name != 'pending.json']
            csv_text, csv_error = None, None
            if value and source['kind'] in {'transceiver_catalog', 'cable_colors'}:
                try:
                    csv_text = export_csv(value).decode()
                except CatalogError as exc:
                    csv_error = str(exc)
            return {**source, 'csv': csv_text, 'csv_error': csv_error, 'revision': digest(raw), 'document': value, 'yaml': text.decode('utf-8', errors='replace'), 'error': error, 'history': history}

    def candidate(self, source, raw, body):
        if body.upload is not None:
            new = body.upload.encode()
            if getattr(body, 'upload_format', 'yaml') == 'csv':
                if source['kind'] not in {'transceiver_catalog', 'cable_colors'}:
                    fail('CSV はケーブル対応表・色ルールだけで使用できます。')
                try:
                    value = import_csv(new, parse(raw) if raw is not None else DEFAULTS[source['kind']])
                except CatalogError as exc:
                    fail(str(exc))
                new = yml(value).encode()
            else:
                value = parse(new)
            if body.document:
                value = parse(yml(body.document).encode())
                new = rendered(new, value)
        else:
            value = parse(yml(body.document).encode())
            new = rendered(raw, value)
        expanded = validate(source['kind'], value, source['hosts'])
        return new, value, expanded

    def impact(self, source, body):
        if not body.project or source['kind'] not in {'roles', 'sites', 'fabrics'}:
            return {'revision': None, 'changes': []}
        with self.store.transaction() as db:
            _, service = self.inventory.registered(db, body.project)
        state = service.inspect()
        if not state['plan']:
            return {'revision': None, 'changes': []}
        value = parse(body.upload.encode()) if body.upload is not None and not body.document else body.document
        definitions = normalize_definitions({source['kind']: yml(value)}, state['plan']['definitions'])
        from ..project import classify
        try:
            rows, _ = classify(state['plan']['hosts'], definitions, allow_empty=True)
        except ProjectError:
            fail('公開台帳への分類で競合・参照不整合があります。条件を確認してください。')
        old = {r['hostname']: r for r in state['rows']}
        changes = []
        for row in rows:
            before = {k: old.get(row['hostname'], {}).get(k) for k in ('role', 'site', 'infrastructure', 'fabric_type', 'fabric_ids')}
            after = {k: row.get(k) for k in before}
            if before != after:
                changes.append(dict(hostname=row['hostname'], before=before, after=after))
        return {'revision': state['current'], 'changes': changes}

    def preview(self, token, ident, body):
        source = self.source(token, ident, body.project)
        with self.locked(source):
            self.recover(source)
            raw = regular(Path(source['path']))
            if digest(raw) != body.revision:
                fail('定義が変更されています。再読込して差分を確認してください。', 'WEBUI_CONFLICT', 409)
            new, value, expanded = self.candidate(source, raw, body)
            impact = self.impact(source, body)
            confirmation = digest(json.dumps([source, body.revision, digest(new), impact], sort_keys=True).encode())
            return dict(confirmation=confirmation, document=value, yaml=new.decode(), expanded=expanded,
                        diff=''.join(difflib.unified_diff((raw or b'').decode().splitlines(True), new.decode().splitlines(True), fromfile='保存前', tofile='保存後')),
                        revision=body.revision, new_revision=digest(new), source=source, impact=impact)

    def save(self, token, ident, body, ip):
        source = self.source(token, ident, body.project)
        with self.locked(source):
            self.recover(source)
            raw = regular(Path(source['path']))
            if digest(raw) != body.revision:
                fail('定義が変更されています。再読込してください。', 'WEBUI_CONFLICT', 409)
            new, value, expanded = self.candidate(source, raw, body)
            impact = self.impact(source, body)
            confirmation = digest(json.dumps([source, body.revision, digest(new), impact], sort_keys=True).encode())
            if body.confirmation != confirmation:
                fail('差分を再確認してください。', 'WEBUI_CONFLICT', 409)
            path, folder = Path(source['path']), self.folder(source)
            if path.is_relative_to(Path(__file__).resolve().parents[1]):
                fail('同梱リソースは上書きできません。外部ファイルを起動時に指定してください。')
            if not path.parent.is_dir() or not os.access(path.parent, os.W_OK) or (path.exists() and not os.access(path, os.W_OK)):
                fail('保存先のディレクトリと書込権限を確認してください。')
            record = dict(update_id=secrets.token_hex(16), before=digest(raw), after=digest(new), at=self.store.clock())
            def operation(db, actor):
                require_capacity(self.store, path.parent, additional_bytes=len(new) * 4 + len(raw or b''))
                if regular(path) != raw:
                    fail('保存直前に外部変更を検出しました。', 'WEBUI_CONFLICT', 409)
                for data in (raw, new):
                    if data is not None:
                        target = folder / (digest(data) + '.yaml')
                        if target.exists() and digest(regular(target)) != digest(data):
                            fail('保存履歴の hash が一致しません。', 'WEBUI_DEFINITION_RECOVERY', 409)
                        if not target.exists():
                            atomic_private(target, data)
                record['actor'] = actor['username']
                atomic_private(folder / 'pending.json', json.dumps(record).encode())
                atomic_private(path, new)
                db.execute('INSERT OR REPLACE INTO metadata(key,value) VALUES (?,?)', ('definition:' + ident, record['update_id']))
                return dict(revision=digest(new), update_id=record['update_id']), dict(source_id=ident, before=record['before'], after=record['after'], update_id=record['update_id'])
            project_lock = nullcontext(None)
            if body.project and source['scope'] != 'サーバー共通':
                with self.store.transaction() as db:
                    _, project_service = self.inventory.registered(db, body.project)
                project_lock = project_service.locked()
            with project_lock as project_db:
                if project_db is not None and impact['revision'] is not None:
                    current = project_db.execute('SELECT current FROM state WHERE id=1').fetchone()[0]
                    if current != impact['revision']:
                        fail('確認後に台帳が更新されています。', 'WEBUI_CONFLICT', 409)
                try:
                    result = self.store._admin_mutation(token, body.current_password, body.reason, ip, 'definition.save', operation)
                except BaseException as exc:
                    self.recover(source)
                    if isinstance(exc, OSError):
                        fail('定義を書き込めません。保存先の容量・権限を確認してください。', 'WEBUI_DEFINITION_WRITE', 503)
                    raise
                self.recover(source)
                return result

    def history(self, token, ident, revision, project=None):
        source = self.source(token, ident, project)
        if not re.fullmatch('[a-f0-9]{64}', revision):
            fail('履歴の版が不正です。')
        path = self.folder(source) / (revision + '.yaml')
        if not path.is_file():
            fail('履歴が見つかりません。', 'WEBUI_SCOPE_NOT_FOUND', 404)
        raw = regular(path)
        if digest(raw) != revision:
            fail('履歴の hash が一致しません。', 'WEBUI_DEFINITION_RECOVERY', 409)
        return dict(yaml=raw.decode(), document=parse(raw))


def probe_main():
    from ..parsing import parse_remote_candidates_from_description
    body = json.loads(sys.stdin.buffer.read(100000))
    print(json.dumps(parse_remote_candidates_from_description(body['text'], body['rules']), ensure_ascii=False))
    return 0


def probe(value, text):
    validate('description_rules', value)
    if len(text) > 4096:
        fail('試験文字列は 4,096 文字以下にしてください。')
    command = [sys.executable, '__webui-definition-probe'] if getattr(sys, 'frozen', False) else [sys.executable, '-m', 'alred.webui.definition_editor']
    try:
        result = subprocess.run(command, input=json.dumps(dict(text=text, rules=value['description_rules'])), text=True, capture_output=True, timeout=3, cwd=str(Path(__file__).resolve().parents[2]))
        if result.returncode != 0 or len(result.stdout) > LIMIT:
            fail('正規表現の試験に失敗しました。')
        return json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        fail('正規表現の処理が 3 秒を超えました。規則を見直してください。', 'WEBUI_DEFINITION_TIMEOUT')


if __name__ == '__main__':
    raise SystemExit(probe_main())
