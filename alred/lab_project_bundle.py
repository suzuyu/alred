"""Portable generated Lab bundle; no source Evidence, credentials or deployment."""
import gzip
import hashlib
import io
import json
import os
import re
from pathlib import Path
import shutil
import stat
import tarfile
import tempfile

from .lab_project_diff import read_generation
from .project import fail, load_text


def _capacity(parent, additional):
    usage = shutil.disk_usage(parent)
    if usage.free - additional <= max(1024**3, int(usage.total * .02)):
        fail('bundle の追加容量と保護空きを確保できません。', 'PROJECT_CAPACITY')
    if hasattr(os, 'statvfs'):
        info = os.statvfs(parent)
        if info.f_files and info.f_favail / info.f_files <= .01:
            fail('bundle 保存先の空き inode が保護閾値以下です。', 'PROJECT_CAPACITY')


def validate_kinds(kinds, *, generated=False):
    from .lab_delivery import FIELD, TEMPLATE
    from .lab_images import image
    for kind, defaults in kinds.items():
        if kind in {'linux', 'k8s-kind'}:
            if not isinstance(defaults, dict) or set(defaults) != {'image'}:
                raise ValueError()
            image(defaults['image'])
            continue
        if generated and defaults.get(FIELD) == TEMPLATE:
            defaults = {k:v for k,v in defaults.items() if k != FIELD}
        if kind != 'cisco_n9kv' or set(defaults) - {'image', 'env'}:
            raise ValueError()
        image(defaults['image'])
        env = defaults.get('env', {})
        if not isinstance(env, dict) or set(env) - {'QEMU_MEMORY', 'QEMU_SMP', 'CLAB_MGMT_PASSTHROUGH'}:
            raise ValueError()
        for option, value in env.items():
            if option == 'CLAB_MGMT_PASSTHROUGH':
                if str(value).lower() not in {'true', 'false'}:
                    raise ValueError()
            elif not str(value).isdigit() or not 0 < int(value) <= 2**31 - 1:
                raise ValueError()


def verified_links(layout):
    """Validate both ends before rendering or packaging the topology."""
    from .lab_composition_platforms import EOS, eos_port

    used = set()
    for link in layout.get('links', []):
        if not isinstance(link, dict) or set(link) != {'endpoints'} or not isinstance(link['endpoints'], list) or len(link['endpoints']) != 2:
            raise ValueError()
        for endpoint in link['endpoints']:
            if not isinstance(endpoint, str) or ':' not in endpoint:
                raise ValueError()
            host, port = endpoint.split(':', 1)
            if host not in layout['nodes'] or not re.fullmatch(r'[a-zA-Z][a-zA-Z0-9/_.-]{0,127}', port) or endpoint in used:
                raise ValueError()
            if layout["nodes"][host].get("kind")==EOS and eos_port(port)!=port:
                raise ValueError()
            used.add(endpoint)
    return [tuple(link["endpoints"]) for link in layout.get("links", [])]


def create_bundle(project, lab_id, generation_id, output, *, execution_directory=None, runtime_name=None, check=lambda: None, sizing=None, kind_profile=None):
    from .lab_bundle_endpoints import execution_path
    execution_directory = execution_path(execution_directory)
    state = read_generation(project, lab_id, generation_id)
    root = project.path(f'labs/{lab_id}/generations/{generation_id}')
    generated = root / 'generated'
    topology = load_text((generated / 'topology.clab.yaml').read_text())
    from .lab_bundle_endpoints import linux
    from .lab_images import image
    endpoint_nodes, dependencies = linux(project, lab_id, generation_id, state, topology, execution_directory=execution_directory,kind_profile=kind_profile)
    try:
        layout = topology['topology']
        if set(topology) - {'name', 'mgmt', 'topology'} or set(layout) - {'kinds', 'nodes', 'links'}:
            raise ValueError()
        if set(layout['nodes']) != set(state['hosts']) | set(endpoint_nodes):
            raise ValueError()
        from .lab_delivery import fixed_policy, verify
        validate_kinds(layout.get('kinds', {}), generated=True)
        verify(layout, fixed_policy(root, state["source"]))
        from .lab_startup import verify as verify_startup
        verify_startup(root, state["source"], layout)
        from .lab_composition_platforms import EOS, verify_network
        if "composition.json" in state["source"]["files"]:
            verify_network(root,state,layout)
        verified_links(layout)
        for name, node in layout['nodes'].items():
            if 'image' in node:
                image(node['image'])
            if name in endpoint_nodes:
                continue
            if node.get("kind")==EOS and "composition.json" in state["source"]["files"]:
                continue  # Exact attributes, path and image already checked against the immutable composition.
            env = node.get('env', {})
            if (not isinstance(env, dict) or set(env) - {'QEMU_SMP', 'QEMU_MEMORY'}
                    or any(type(v) is not int or not 1 <= v <= 2**31-1 for v in env.values())):
                raise ValueError()
            # The link renderer adds a role label. Group inheritance remains forbidden above.
            if 'group' in node and (not isinstance(node['group'], str)
                    or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', node['group'])):
                raise ValueError()
            if (set(node) - {'kind', 'mgmt-ipv4', 'image', 'startup-config', 'env', 'group', 'startup-delay'}
                    or node.get('kind') != 'cisco_n9kv'):
                raise ValueError()
    except (TypeError, KeyError, ValueError):
        fail('bundle は固定 N9Kv、模擬用 cEOS と標準 Linux／kind 追加定義のみ対応します。任意 bind／exec／外部依存を含む profile は未対応です。', 'PROJECT_LAB_BUNDLE_UNSUPPORTED')
    review = {}
    if any(n.get('kind') == 'k8s-kind' for n in endpoint_nodes.values()):
        from .lab_build import summary
        from .clab_environment import ProbeError
        try:
            settings = sizing() if sizing else {}
            report = summary(topology, config=settings.get("resources"))["kind_review"]
            review["kind_review"] = dict(report, resource_revision=settings.get("revision"))
        except (KeyError, TypeError, ValueError, ProbeError):
            fail("kind の構築条件を確認できません。", "PROJECT_LAB_BUNDLE_UNSUPPORTED")
    selected = {name: generated / name for name in ('topology.clab.yaml', 'hosts.lab.yaml', 'lab-transform-manifest.yaml')}
    selected.update(dependencies)
    if runtime_name is not None:
        if not isinstance(runtime_name,str) or not re.fullmatch(r'alred-[a-f0-9]{24}',runtime_name):
            fail('登録 runtime 名の形式が不正です。','PROJECT_LAB_BUNDLE_UNSUPPORTED')
        from .cli import dump_endpoint_topology
        topology['name']=runtime_name
        selected['topology.clab.yaml']=dump_endpoint_topology(topology).encode()
    selected['lab-transform-parameters.yaml'] = root / 'inputs/lab-parameters.yaml'
    for name in state['hosts']:
        selected[f'startup-config/{name}_run.txt'] = generated / f'startup-config/{name}_run.txt'
    entries = []
    for name, path in sorted(selected.items()):
        entry = state['source']['files'].get('lab-parameters.yaml') if name == 'lab-transform-parameters.yaml' else state['state']['files'].get(name)
        if name.endswith(".toml") and name in dependencies and isinstance(path,bytes):
            entries.append(dict(mode=0o600,path=name,size=len(path),sha256=hashlib.sha256(path).hexdigest(),purpose="metadata"))
            continue
        if entry is None:
            fail('bundle に必要な固定成果物がありません。', 'PROJECT_LAB_GENERATION')
        record = dict(mode=0o700 if name.endswith('/init-bond-singlevlan-route.sh') else 0o600, path=name, size=entry['size'], sha256=entry['sha256'], purpose='topology' if name.endswith('clab.yaml') else 'startup-config' if name.startswith('startup-config/') else 'metadata')
        if isinstance(path, bytes):
            record.update(source_sha256=entry['sha256'], size=len(path), sha256=hashlib.sha256(path).hexdigest())
        entries.append(record)
    manifest = dict(schema_version=1, project_id=state['source']['project_id'], lab_id=lab_id,
                    generation_id=generation_id, runtime_ready=False, files=entries)
    if runtime_name is not None:
        manifest['runtime_name']=runtime_name
    if execution_directory is not None:
        manifest['execution_directory'] = execution_directory
    manifest_raw = (json.dumps(manifest, sort_keys=True, ensure_ascii=False) + '\n').encode()
    output = Path(output).absolute()
    if output.exists() or output.is_symlink() or not output.parent.is_dir() or output.parent.resolve() != output.parent:
        fail('bundle 保存先は実ディレクトリ配下の新しい file を指定してください。', 'PROJECT_PATH')
    total = sum(entry['size'] for entry in entries) + len(manifest_raw)
    _capacity(output.parent, total * 2 + 16 * 1024**2)
    fd, temporary = tempfile.mkstemp(prefix='.lab-bundle-', suffix='.part', dir=output.parent)
    try:
        with os.fdopen(fd, 'wb') as archive:
            with gzip.GzipFile(fileobj=archive, mode='wb', mtime=0, filename='') as compressed:
                with tarfile.open(fileobj=compressed, mode='w|', format=tarfile.PAX_FORMAT, copybufsize=1024**2) as tar:
                    for entry in entries:
                        check()
                        path = selected[entry['path']]
                        if isinstance(path, bytes):
                            _capacity(output.parent, len(path) + 2 * 1024**2)
                            header = tarfile.TarInfo(entry['path'])
                            header.size, header.mode = entry['size'], entry['mode']
                            tar.addfile(header, io.BytesIO(path))
                            continue
                        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0))
                        with os.fdopen(descriptor, 'rb') as stream:
                            info = os.fstat(stream.fileno())
                            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != entry['size']:
                                fail('bundle 対象が通常の単独 file ではありません。', 'PROJECT_LAB_GENERATION')
                            digest = hashlib.sha256()
                            class Reader:
                                def read(self, count):
                                    check()
                                    _capacity(output.parent, 2 * 1024**2)
                                    data = stream.read(count)
                                    digest.update(data)
                                    return data
                            header = tarfile.TarInfo(entry['path'])
                            header.size, header.mode = entry['size'], entry['mode']
                            tar.addfile(header, Reader())
                            if stream.read(1) or digest.hexdigest() != entry['sha256']:
                                fail('bundle 作成中に成果物が変更されました。', 'PROJECT_LAB_GENERATION')
                    header = tarfile.TarInfo('transfer-manifest.json')
                    header.size, header.mode = len(manifest_raw), 0o600
                    tar.addfile(header, io.BytesIO(manifest_raw))
            archive.flush()
            os.fsync(archive.fileno())
        check()
        read_generation(project, lab_id, generation_id)
        with open(temporary, 'rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        os.link(temporary, output)  # Atomic, never overwrite an existing archive.
        if os.name == 'posix':
            directory = os.open(output.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        return dict(**review, path=str(output), sha256=digest, size=output.stat().st_size,
                    uncompressed_bytes=total, generation_id=generation_id, runtime_ready=False)
    finally:
        Path(temporary).unlink(missing_ok=True)
