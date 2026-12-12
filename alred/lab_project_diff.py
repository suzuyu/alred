"""Read-only, integrity-checked generated Lab comparison; no live observation."""
import difflib
import hashlib
import json
import os
import stat

MAX_CONFIG_VIEW = 2 * 1024**2
MAX_DIFF_VIEW = 16 * 1024**2

from .collection_export import sanitize_log
from .lab_project_sources import _files, verify_source
from .parsing import read_links_csv
from .project import encoded, fail, parse_inventory


def read_generation(project, lab_id, generation_id):
    root, source = verify_source(project, lab_id, generation_id)
    with project.locked(readonly=True) as db:
        path = project.path(root.relative_to(project.root) / 'generation.json')
        try:
            state = json.loads(path.read_text())
            valid = (state.get('schema_version') == 1 and state.get('generation_id') == generation_id
                and state.get('status') == 'TOPOLOGY_READY'
                and db.execute('SELECT 1 FROM audit WHERE action=? AND plan_id=?', ('lab.topology.generate', generation_id)).fetchone() is not None
                and state.get('source_sha256') == hashlib.sha256(encoded(source).encode()).hexdigest()
                and state.get('files') == _files(root / 'generated'))
        except (OSError, ValueError, TypeError, AttributeError):
            valid = False
        if not valid:
            fail('生成済み Lab の成果物が未完成または変更されています。', 'PROJECT_LAB_GENERATION')
        required = {'hosts.lab.yaml', 'links_confirmed.csv', 'topology.clab.yaml'}
        if not required <= state['files'].keys():
            fail('生成済み Lab の必須成果物がありません。', 'PROJECT_LAB_GENERATION')
        hosts = parse_inventory((root / 'generated/hosts.lab.yaml').read_text(), 'hosts-yaml')
        if any('startup-config/' + name + '_run.txt' not in state['files'] for name in hosts):
            fail('台帳に対応する startup Config がありません。', 'PROJECT_LAB_GENERATION')
        configs = {name: dict(path=root / 'generated/startup-config' / (name + '_run.txt'),
            **state['files']['startup-config/' + name + '_run.txt']) for name in hosts}
        links = read_links_csv(str(root / 'generated/links_confirmed.csv'))
        if state['files'] != _files(root / 'generated'):
            fail('読込中に生成物が変更されました。', 'PROJECT_LAB_GENERATION')
        return dict(source=source, state=state, hosts=hosts, configs=configs, links=links)


def link_pairs(links):
    return {tuple(sorted(((row['src_node'], row['src_if']), (row['dst_node'], row['dst_if'])))) for row in links}


def _config_bytes(entry):
    if entry is None:
        return b''
    fd = os.open(entry['path'], os.O_RDONLY | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            fail('Config が通常ファイルではありません。', 'PROJECT_LAB_GENERATION')
        raw = stream.read(MAX_CONFIG_VIEW + 1)
    if len(raw) != entry['size'] or hashlib.sha256(raw).hexdigest() != entry['sha256']:
        fail('比較中に Config が変更されました。', 'PROJECT_LAB_GENERATION')
    return raw


def compare(project, lab_id, before, after):
    prior = read_generation(project, lab_id, before) if before else dict(configs={}, links=[], state=dict(files={}))
    current = read_generation(project, lab_id, after)
    configs, remaining = [], MAX_DIFF_VIEW
    for name in sorted(set(prior['configs']) | set(current['configs'])):
        a, b = prior['configs'].get(name), current['configs'].get(name)
        changed = (a or {}).get('sha256') != (b or {}).get('sha256')
        status = 'ADDED' if a is None else 'REMOVED' if b is None else 'CHANGED' if changed else 'UNCHANGED'
        item = dict(hostname=name, status=status, raw_changed=changed, display_changed=None,
            disclosure='sanitized', diff='', truncated=False)
        if max((a or {}).get('size', 0), (b or {}).get('size', 0)) > MAX_CONFIG_VIEW or remaining <= 0:
            item.update(truncated=True, message='差分表示上限を超えています。原文の変更有無は hash で確認しています。')
        else:
            old = sanitize_log(_config_bytes(a), 'lab-before').decode() if a else ''
            new = sanitize_log(_config_bytes(b), 'lab-after').decode() if b else ''
            item['display_changed'] = old != new
            parts = []
            for line in difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                    fromfile=f'before/{name}', tofile=f'after/{name}'):
                size = len(line.encode())
                if size > remaining:
                    item['truncated'] = True
                    remaining = 0
                    break
                parts.append(line)
                remaining -= size
            item['diff'] = ''.join(parts)
        configs.append(item)
    old_links, new_links = link_pairs(prior['links']), link_pairs(current['links'])
    old_files, new_files = prior['state']['files'], current['state']['files']
    return dict(schema_version=1, comparison='generated', lab_id=lab_id, before=before, after=after,
        configs=configs, links=dict(added=sorted(new_links-old_links), removed=sorted(old_links-new_links), unchanged=len(old_links & new_links)),
        changed_files=[name for name in sorted(set(old_files) | set(new_files)) if old_files.get(name) != new_files.get(name)],
        live_state_verified=False, applies_changes=False)
