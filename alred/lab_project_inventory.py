"""Offline classification of generated Lab hosts, before publication/binding."""
import hashlib
import json
from .lab_project_diff import read_generation
from .lab_project_sources import verify_source, _files
from .project import classify, encoded, fail, normalize_definitions, parse_inventory, yml


def preview(project, lab_id, generation_id):
    generation = read_generation(project, lab_id, generation_id)
    root, source = verify_source(project, lab_id, generation_id)
    fabric = root / 'inputs/fabrics.yaml'
    if not fabric.is_file():
        fail('Lab 用 fabrics.yaml を指定して生成入力を固定してください。Package だけでは Fabric 所属を確定できません。', 'PROJECT_LAB_CLASSIFICATION')
    imported = root / 'inputs/evidence' / source['package_id']
    texts = {axis: (imported / 'policy' / f'{axis}.resolved.yaml').read_text() for axis in ('roles', 'sites')}
    texts['fabrics'] = fabric.read_text()
    from .lab_composition_render import management
    if "composition.json" in source["files"]:
        from .lab_composition_platforms import verify_network
        from .project import load_text
        verify_network(root,generation,load_text((root/"generated/topology.clab.yaml").read_text())["topology"])
    hosts, composition_definitions = management(root, generation)
    definitions = composition_definitions or normalize_definitions(texts, None)
    for attrs in hosts.values():
        attrs.setdefault('metadata', {})['environment'] = 'lab'
    parse_inventory(yml({'all': {'hosts': hosts}}), 'hosts-yaml')
    rows, fabrics = classify(hosts, definitions)
    unresolved = [row['hostname'] for row in rows if len(row['fabric_ids']) != 1]
    if unresolved:
        fail('Lab の Fabric 所属を一意に指定してください。未所属・共有機器: ' + ', '.join(unresolved[:20]), 'PROJECT_LAB_CLASSIFICATION')
    # Observe the immutable source a second time: no editable definition is read
    # from cwd or from the original import directory after the generation exists.
    _, checked = verify_source(project, lab_id, generation_id)
    if checked != source:
        fail('分類中に Lab の固定入力が変更されました。', 'PROJECT_LAB_SOURCE_CHANGED')
    if read_generation(project, lab_id, generation_id)['state'] != generation['state']:
        fail('分類中に Lab の生成物が変更されました。', 'PROJECT_LAB_GENERATION')
    result = dict(schema_version=1, project_id=source['project_id'], lab_id=lab_id,
        generation_id=generation_id, source_sha256=hashlib.sha256(encoded(source).encode()).hexdigest(),
        generation_sha256=hashlib.sha256(encoded(generation['state']).encode()).hexdigest(),
        hosts=hosts, rows=rows, fabrics=fabrics, definitions=definitions,
        published=False, runtime_ready=False)
    if 'lab-design.json' in source['files']:
        from .parsing import read_links_csv
        edges = read_links_csv(str(imported / 'canonical/links_confirmed.csv'))
        crossing = sum((r['src_node'] in hosts) != (r['dst_node'] in hosts) for r in edges)
        if crossing:
            result['scope_warnings'] = [f'生成範囲をまたぐ {crossing} 結線を除外しました。対向機器に依存する設定を確認してください。']
    if "composition.json" in source["files"]:
        settings=json.loads((root/"generated/composition-result.json").read_text())
        if settings.get("assignments"):result["lab_assignments"]=settings["assignments"]
    if 'clone_origin' in source:
        result['clone_origin'] = source['clone_origin']
    result['sha256'] = hashlib.sha256(encoded(result).encode()).hexdigest()
    return result


def verify_fixed_plan(project, db, binding):
    """Caller holds Project lock; never acquire it recursively during publish."""
    from .project import key
    key(binding['lab_id'])
    key(binding['generation_id'])
    root = project.path(f"labs/{binding['lab_id']}/generations/{binding['generation_id']}")
    try:
        source = json.loads(project.path(root.relative_to(project.root) / 'source.json').read_text())
        state = json.loads(project.path(root.relative_to(project.root) / 'generation.json').read_text())
        valid = (source['status'] == 'READY' and state['status'] == 'TOPOLOGY_READY'
            and source['project_id'] == project.meta(db)['id']
            and source['files'] == _files(root / 'inputs') and state['files'] == _files(root / 'generated')
            and hashlib.sha256(encoded(source).encode()).hexdigest() == binding['source_sha256']
            and hashlib.sha256(encoded(state).encode()).hexdigest() == binding['generation_sha256']
            and all(db.execute('SELECT 1 FROM audit WHERE action=? AND plan_id=?', (action, binding['generation_id'])).fetchone()
                    for action in ('lab.source.freeze', 'lab.config.generate', 'lab.topology.generate')))
    except (OSError, KeyError, ValueError, TypeError):
        valid = False
    if not valid:
        fail('Lab 計画の生成世代が未完成または変更されています。再生成・再計画してください。', 'PROJECT_LAB_GENERATION')
