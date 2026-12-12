"""Read one already-rendered OverlayState, never evaluate Config or Health."""
import json
from pathlib import Path
from threading import BoundedSemaphore

import yaml

from ..evidence_yaml import load_manifest
from ..schema import validate_document, DocumentValidationError
from .artifact_views import verified, invalid, ROW_CHARS, compact_row

MAX_CANONICAL_BYTES = 16 * 1024**2
MAX_ITEMS = 100
_PARSE_SLOT = BoundedSemaphore(1)


def _clip(value):
    return compact_row([json.dumps(value, ensure_ascii=False, sort_keys=True)])[0][0]


def _detail(reader, token, ident, manifest, csv_entry, view, key, status, hosts, page_hosts):
    """Only exact sibling source and raw provenance from the selected phase."""
    phase_root = Path(csv_entry['path']).parent
    state_path = (phase_root / 'overlay-state.yaml').as_posix()
    entries = [item for item in manifest['files'] if item['path'] == state_path]
    if not entries:
        return dict(available=False, unavailable='この phase の overlay-state.yaml は未生成・未公開です。CSV の詳細を利用できます。')
    if len(entries) != 1:
        invalid('同じ phase の Canonical 成果物が重複しています。原本を確認してください。')
    source = entries[0]
    if source['size'] > MAX_CANONICAL_BYTES:
        return dict(available=False, unavailable='Canonical YAML の構造表示上限 16 MiB を超えています。CSV の詳細または権限に応じた原本ダウンロードを利用してください。', source=source)
    from .artifact_views import resolve
    _, _, current_manifest, current_entry, path = resolve(reader, token, ident, source['id'])
    if current_manifest != manifest or current_entry != source:
        invalid('成果物集合が変更されました。固定結果を再確認してください。')
    try:
        with verified(reader, token, ident, path, source) as stream:
            state = load_manifest(stream.read(MAX_CANONICAL_BYTES + 1))
            validate_document(state, kind='OverlayState')
    except (ValueError, UnicodeError, yaml.YAMLError, DocumentValidationError):
        invalid('Canonical OverlayState の schema・YAML を確認してください。')
    if state['metadata']['phase'] != view['phase']:
        invalid('Canonical OverlayState の phase が選択結果と一致しません。')
    typ, vni, vrf = key
    resources = state['spec']['l2vnis' if typ == 'L2VNI' else 'l3vnis']
    matches = [value for value in resources if value['vni'] == vni and (value['vrf'] or '') == vrf]
    if len(matches) != 1 or matches[0]['status'] != status or set(matches[0]['devices']) != hosts:
        invalid('Canonical OverlayState と VNI CSV の resource・Status・機器集合が一致しません。再生成した固定結果を確認してください。')
    resource = matches[0]
    def relevant(value):
        return value.get('resource_type') == typ and value.get('vni') == vni and ('vrf' not in value or (value['vrf'] or '') == vrf)
    conflicts = [value for value in state['spec']['conflicts'] if relevant(value)]
    unknowns = [value for value in state['spec']['unknowns'] if relevant(value)]
    def findings(values):
        return [dict(reason=str(v.get('reason', '未記録'))[:4096], details=_clip(v)) for v in values[:MAX_ITEMS]]
    raw_prefix = (phase_root / 'raw').as_posix() + '/'
    raw_entries = [item for item in manifest['files'] if item['path'].startswith(raw_prefix) or (Path(item['path']).parent == Path('inputs') and item['path'].endswith('.log'))]
    evidence, evidence_count = [], 0
    for host in page_hosts:
        refs = state['spec']['evidence'].get(host, [])
        if not isinstance(refs, list) or any(not isinstance(ref, dict) for ref in refs):
            invalid('Canonical evidence の機器別取得元を確認してください。')
        for ref in refs:
            evidence_count += 1
            if len(evidence) >= MAX_ITEMS:
                continue
            filename = Path(str(ref.get('file') or '')).name
            candidates = [f for f in raw_entries if filename and Path(f['path']).name == filename and f['sha256'] == ref.get('sha256')]
            evidence.append(dict(host=host, command=str(ref.get('command') or 'コマンド未記録')[:4096],
                                 parse_status=str(ref['parse_status'])[:4096] if ref.get('parse_status') is not None else None,
                                 artifact=dict(candidates[0], category='入力原本（複数コマンドを含む場合があります）' if Path(candidates[0]['path']).parent == Path('inputs') else 'コマンド別 raw') if len(candidates) == 1 else None,
                                 unavailable=None if len(candidates) == 1 else '同じ phase の raw または今回の入力原本が未生成・未公開、hash 不一致、または取得元が一意ではありません。'))
    fields = []
    clipped = False
    for host in page_hosts:
        raw = json.dumps(resource['devices'][host], ensure_ascii=False, sort_keys=True, indent=2)
        fields.append(dict(host=host, fields=raw[:ROW_CHARS] + ('…（表示省略）' if len(raw) > ROW_CHARS else '')))
        clipped |= len(raw) > ROW_CHARS
    return dict(available=True, source=source, phase=state['metadata']['phase'],
                generated_at=state['metadata']['generated_at'], change_id=state['metadata']['change_id'],
                devices=fields, conflicts=findings(conflicts), unknowns=findings(unknowns), evidence=evidence,
                truncated=clipped or len(conflicts)>MAX_ITEMS or len(unknowns)>MAX_ITEMS or evidence_count>MAX_ITEMS)



def detail(reader, token, ident, manifest, csv_entry, view, key, status, hosts, page_hosts):
    # Retain the slot until the whole model is discarded, not just while parsing.
    if not _PARSE_SLOT.acquire(blocking=False):
        from .config import WebUIError
        raise WebUIError('WEBUI_ARTIFACT_BUSY', '別の Canonical 詳細を処理中です。完了後に再度表示してください。', 429)
    try:
        return _detail(reader, token, ident, manifest, csv_entry, view, key, status, hosts, page_hosts)
    finally:
        _PARSE_SLOT.release()
