"""Resolve the fixed network-only basis of an endpoint replacement, never live state."""
import hashlib
import json

from .lab_project_diff import read_generation
from .project import encoded, fail


def resolve(project, lab_id, generation_id, selected=None):
    selected = selected or read_generation(project, lab_id, generation_id)
    intent = selected['state'].get('endpoint_intent')
    if not intent:
        return generation_id, selected
    path = project.path(f'labs/{lab_id}/generations/{generation_id}/inputs/endpoint-intent.json')
    try:
        if json.loads(path.read_text()) != intent:
            raise ValueError()
        ident = intent.get('base_generation_id', intent['parent_generation_id'])
        expected = intent.get('base_sha256', intent['parent_sha256'])
        if ident == generation_id:
            raise ValueError()
        baseline = read_generation(project, lab_id, ident)
        if (baseline['state'].get('endpoint_intent')
                or hashlib.sha256(encoded(baseline['state']).encode()).hexdigest() != expected
                or baseline['hosts'] != selected['hosts']
                or {k: v['sha256'] for k, v in baseline['configs'].items()} != intent['config_hashes']
                or {k: v['sha256'] for k, v in selected['configs'].items()} != intent['config_hashes']):
            raise ValueError()
    except (OSError, ValueError, KeyError, TypeError):
        fail('追加定義の基準世代・Config・固定 hash が一致しません。', 'PROJECT_LAB_GENERATION')
    return ident, baseline
