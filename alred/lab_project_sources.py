"""Immutable, offline Lab generation input snapshots; never publish inventory."""
from copy import deepcopy
import hashlib
import os
from pathlib import Path
import secrets
import stat
import time

import yaml

from . import __version__
from .lab_transform import load_lab_transform_parameters
from .portable_evidence import _inspect_imported_evidence_directory, resolve_imported_digital_twin
from .project import MAX_INPUT, ProjectError, encoded, fail, key, load_text
from .schema import API_VERSION


def _files(root):
    if root.is_symlink() or not root.is_dir():
        fail('Lab 入力の実ディレクトリを確認してください。', 'PROJECT_LAB_SOURCE')
    result = {}
    for path in sorted(root.rglob('*')):
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode):
            fail('Lab 入力には通常ファイルだけを使用してください。', 'PROJECT_LAB_SOURCE')
        with path.open('rb') as stream:
            sha = hashlib.file_digest(stream, 'sha256').hexdigest()
        result[path.relative_to(root).as_posix()] = dict(sha256=sha, size=info.st_size)
    return result


def _copy(project, source, target, expected_size, check):
    """Bound each copy by the inspected size; reject replaced symlinks/FIFOs."""
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(fd, 'rb') as incoming:
        info = os.fstat(incoming.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != expected_size:
            fail('固定中に入力が変更されました。再確認してください。', 'PROJECT_LAB_SOURCE_CHANGED')
        out_fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(out_fd, 'wb') as out:
            remaining = expected_size
            while remaining:
                check()
                project.capacity(min(remaining, 1024**2))
                data = incoming.read(min(remaining, 1024**2))
                if not data:
                    fail('固定中に入力が短縮されました。', 'PROJECT_LAB_SOURCE_CHANGED')
                out.write(data)
                remaining -= len(data)
            if incoming.read(1):
                fail('固定中に入力が増加しました。', 'PROJECT_LAB_SOURCE_CHANGED')
            out.flush()
            os.fsync(out.fileno())


def freeze_source(project, lab_id, evidence_import, *, lab_parameters=None, clab_lab_profile=None, fabric_definition=None,
                  acknowledge_sensitive_config=False, actor='cli', check=lambda: None, expected_files=None, template_origin=None):
    """Freeze one complete source, retaining failed attempts and old publication."""
    key(lab_id)
    if template_origin is not None:
        from .lab_templates import origin, TemplateError
        try:
            template_origin = origin(template_origin)
        except TemplateError as exc:
            fail(str(exc), exc.code)
    source = Path(evidence_import).absolute()
    # Do not accept mutable `latest` symlinks, including intermediate components.
    if source.resolve() != source or source.is_symlink():
        fail('固定する import ID の実ディレクトリを指定してください。', 'PROJECT_LAB_SOURCE')
    with project.locked() as db:
        meta = project.meta(db)
        if meta.get('backend') != 'containerlab' or meta['environment'].lower() != 'lab':
            fail('独立した Containerlab Project が必要です。', 'PROJECT_LAB_BACKEND')
        check()
        inspection = _inspect_imported_evidence_directory(source)
        _, _, package = resolve_imported_digital_twin(source,
            acknowledge_sensitive_config=acknowledge_sensitive_config)
        if lab_parameters is not None and Path(lab_parameters).stat().st_size > MAX_INPUT:
            fail('Lab 変換定義は 2 MiB 以下にしてください。')
        spec, _ = load_lab_transform_parameters(lab_parameters)
        parameter = yaml.safe_dump(dict(api_version=API_VERSION, kind='LabTransformParameters',
            metadata=dict(name='frozen-lab-parameters'), spec=deepcopy(spec)), sort_keys=True)
        profile = None
        if clab_lab_profile is not None:
            profile_path = Path(clab_lab_profile)
            if profile_path.is_symlink() or not profile_path.is_file() or profile_path.stat().st_size > MAX_INPUT:
                fail('Lab profile は 2 MiB 以下の通常ファイルにしてください。')
            profile = profile_path.read_text()
            load_text(profile)
        fabric = None
        if fabric_definition is not None:
            fabric_path = Path(fabric_definition)
            if fabric_path.is_symlink() or not fabric_path.is_file() or fabric_path.stat().st_size > MAX_INPUT:
                fail('Lab Fabric 定義は 2 MiB 以下の通常ファイルにしてください。')
            fabric = fabric_path.read_text()
            load_text(fabric)
        members = _files(source)
        if expected_files is not None and members != expected_files:
            fail('確認した Evidence の内容が変更されました。', 'PROJECT_LAB_SOURCE_CHANGED')
        project.capacity(sum(v['size'] for v in members.values()) + len(parameter.encode()) * 2 + len((profile or '').encode()) * 2 + len((fabric or '').encode()) * 2 + 65536)
        ident = secrets.token_hex(16)
        relative = f'labs/{lab_id}/generations/{ident}'
        root = project.path(relative)
        root.mkdir(mode=0o700, parents=True, exist_ok=False)
        record = dict(schema_version=1, tool_version=__version__, project_id=meta['id'], lab_id=lab_id, generation_id=ident,
            status='PREPARING', created_at=time.time(), package_id=inspection['package_id'],
            package_manifest_sha256=inspection['manifest_sha256'],
            config_content=package['spec']['config_content'], files={})
        project.write(relative + '/source.json', encoded(record))
        try:
            target = root / 'inputs/evidence' / inspection['package_id']
            for name, info in members.items():
                check()
                _copy(project, source / name, target / name, info['size'], check)
            if _files(target) != members or _files(source) != members:
                fail('固定中に Evidence の内容が変更されました。', 'PROJECT_LAB_SOURCE_CHANGED')
            _inspect_imported_evidence_directory(target)
            resolve_imported_digital_twin(target, acknowledge_sensitive_config=acknowledge_sensitive_config)
            project.write(relative + '/inputs/lab-parameters.yaml', parameter)
            if template_origin is not None:
                project.write(relative + '/inputs/lab-template-origin.json', encoded(template_origin))
            if profile is not None:
                project.write(relative + '/inputs/clab-lab-profile.yaml', profile)
            if fabric is not None:
                project.write(relative + '/inputs/fabrics.yaml', fabric)
            # Validate the resolved document, not only the original template.
            load_lab_transform_parameters(root / 'inputs/lab-parameters.yaml')
            check()
            record.update(status='READY', files=_files(root / 'inputs'))
            project.write(relative + '/source.json', encoded(record))
            db.execute('INSERT INTO audit VALUES(?,?,?,?)', (time.time(), actor, 'lab.source.freeze', ident))
            db.commit()
        except BaseException:
            # Record only a generic outcome, never exception text/source secrets.
            record.update(status='FAILED', files={})
            try:
                project.write(relative + '/source.json', encoded(record))
            except (OSError, ProjectError):
                # Disk failure can leave PREPARING. Neither state is usable.
                pass
            raise
        return record


def verify_source(project, lab_id, generation_id):
    """Resolve only a completed, unchanged generation owned by this Project."""
    import json
    key(lab_id)
    key(generation_id)
    with project.locked(readonly=True) as db:
        meta = project.meta(db)
        root = project.path(f'labs/{lab_id}/generations/{generation_id}')
        try:
            record_path = project.path(f'labs/{lab_id}/generations/{generation_id}/source.json')
            record = json.loads(record_path.read_text())
            valid = (record['schema_version'] == 1 and record['status'] == 'READY'
                and record.get('tool_version') == __version__
                and db.execute('SELECT 1 FROM audit WHERE action=? AND plan_id=?', ('lab.source.freeze', generation_id)).fetchone() is not None
                and record['project_id'] == meta['id'] and record['lab_id'] == lab_id
                and record['generation_id'] == generation_id and bool(record['files'])
                and record['files'] == _files(root / 'inputs'))
        except (OSError, ValueError, KeyError, TypeError):
            valid = False
        if not valid:
            fail('Lab 生成入力が未完成または変更されています。新しく入力を固定してください。', 'PROJECT_LAB_SOURCE_CHANGED')
        return root, record
