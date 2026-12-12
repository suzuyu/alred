"""Project-wide collection boundaries shared by CLI and Web (no Web database)."""
import hashlib

from .project import ProjectError, load_text, yml

POLICY_PATH = 'settings/execution-policy.yaml'


def policy(project):
    path = project.path(POLICY_PATH)
    if path.exists() and path.stat().st_size > 16384:
        raise ProjectError('PROJECT_EXECUTION_POLICY', '実行ポリシーは 16 KiB 以下にしてください。')
    raw = path.read_bytes() if path.exists() else None
    value = load_text(raw.decode()) if raw is not None else {'schema_version': 1, 'allow_multi_fabric_collection': False}
    if set(value) != {'schema_version', 'allow_multi_fabric_collection'} or type(value['schema_version']) is not int or value['schema_version'] != 1 or type(value['allow_multi_fabric_collection']) is not bool:
        raise ProjectError('PROJECT_EXECUTION_POLICY', 'execution-policy.yaml の schema_version と allow_multi_fabric_collection を確認してください。')
    return dict(**value, revision=hashlib.sha256(raw or b'').hexdigest())


def set_policy(project, allow, expected):
    with project.locked() as db:
        project.meta(db)
        old = policy(project)
        if old['revision'] != expected:
            raise ProjectError('PROJECT_EXECUTION_POLICY_CHANGED', '実行ポリシーが変更されています。再確認してください。')
        project.write(POLICY_PATH, yml(dict(schema_version=1, allow_multi_fabric_collection=allow)))
        return policy(project)


def partition(rows, fabrics):
    """Reject unassigned/shared identities until Project supports a shared owner."""
    known = {f['id']: f for f in fabrics}
    groups, seen = {}, set()
    for row in rows:
        ids = row['fabric_ids']
        if len(ids) != 1 or ids[0] not in known or row['hostname'] in seen:
            raise ProjectError('PROJECT_COLLECTION_SCOPE', '単一の所有 Fabric に属する機器を指定してください。DCI・未所属・重複機器は今回の一括収集対象外です。')
        seen.add(row['hostname'])
        fid = ids[0]
        groups.setdefault(fid, dict(id=fid, name=known[fid]['name'], rows=[]))['rows'].append(row)
    return [groups[key] for key in sorted(groups)]


def sequential(groups, runner, check):
    """At most one Fabric collector runs; its workers are the global ceiling."""
    results = []
    for group in groups:
        check()
        results.append(runner(group))
    return results
