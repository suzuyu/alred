"""Pinned subset of a verified Evidence Package for all topology consumers."""
from copy import deepcopy
import hashlib
import os
from pathlib import Path
import secrets
import shutil
import stat

import yaml

from .collection_catalog import CatalogError, encoded
from .inventory_export import select_rows
from .portable_evidence import (
    EvidenceCollectionSource, resolve_imported_collection_source,
    resolve_imported_evidence_links, resolve_imported_dci_boundaries,
)
from .runtime_capacity import inspect_capacity
from .schema import validate_document


def fail(message):
    raise CatalogError('TOPOLOGY_CATALOG_INPUT', message)


def copy_command(path, target, expected, check):
    """Bounded copy with before/after signature and hash; never trust a raw path."""
    if any(p.is_symlink() for p in (path, *path.parents)):
        fail('Package の command path に symlink は使用できません。')
    digest = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode): fail('Package の command は通常 file にしてください。')
        target.parent.mkdir(parents=True,mode=0o700,exist_ok=True)
        count = 0
        with os.fdopen(os.open(target,os.O_WRONLY | os.O_CREAT | os.O_EXCL,0o600),'wb') as output:
            while chunk := source.read(1024**2):
                check();count += len(chunk)
                if count > before.st_size: fail('Package の command が複製中に変更されました。')
                digest.update(chunk);output.write(chunk)
        after = os.fstat(source.fileno())
        signature = lambda s: (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
        if count != before.st_size or signature(before) != signature(after) or digest.hexdigest() != expected:
            fail('Package の command hash が変更されています。再確認してください。')
    return count


def initialize(args,check=lambda: None):
    """Pin selected Package commands and optional fixed older supplements."""
    supplement=bool(getattr(args,"supplement_missing",False))
    if (not supplement and getattr(args,"project_dir",None)) or any(getattr(args,k,None) for k in ('at_or_before','source_snapshot','latest_per_device',
                                         'input','input_candidates','hosts','link_diagnostics','running_config_import',
                                         'latest_operation','change_id','mappings','description_rules','roles','sites')):
        fail('Package の対象指定は他の入力・分類定義・catalog 指定と併用できません。')
    acknowledged = getattr(args,'acknowledge_sensitive_config',False)
    source,identities = resolve_imported_collection_source(args.evidence_package,acknowledge_sensitive_config=acknowledged)
    collection = yaml.safe_load(source.collection_manifest.read_text())
    links = resolve_imported_evidence_links(args.evidence_package,acknowledge_sensitive_config=acknowledged)
    root = source.raw_root
    inventory = yaml.safe_load(links[0].read_text())
    if supplement:
        from .project_collections import ProjectCollections
        from . import topology_package_supplement as supplemental
        service=ProjectCollections(args.project_dir)
        selection_state=service.state
    else:
        rows = [{'hostname':h} for h in sorted(identities)]
        selection_state=dict(rows=rows,current='verified',pending=None,fabrics=[])
    selected = [r['hostname'] for r in select_rows(selection_state,
                targets=(sorted(identities) if supplement and args.target_hosts is None and args.target_hosts_match is None else args.target_hosts),match_mode=args.target_hosts_match)]
    # Preserve the original consumer for a full selection.
    if not supplement and set(selected) == set(identities): return
    supplemental_plan=supplemental.prepare(service,collection,[service.rows[h] for h in selected],getattr(args,'supplement_source_snapshot',None)) if supplement else None
    output = Path(args.output_dir).absolute()
    if any(p.is_symlink() for p in (output,*output.parents)):
        fail('出力先に symlink は使用できません。')
    expected_size = sum((root/c['file']).stat().st_size for h in selected
                        for c in collection['spec']['hosts'].get(h,{}).get('commands',{}).values() if c.get('status')=='success')
    if supplement: expected_size+=supplemental.source_bytes(service,supplemental_plan)
    parent=output
    while not parent.exists(): parent=parent.parent
    def capacity():
        check()
        if supplement: supplemental.ensure_current(service)
        if inspect_capacity(parent,expected_size*3+64*1024**2)['status'] not in {'ok','warning'}:
            raise CatalogError('TOPOLOGY_CATALOG_CAPACITY','Package 部分入力の作業容量を確保できません。')
    capacity()
    folder=output/'sources'/secrets.token_hex(16)
    folder.mkdir(mode=0o700,parents=True)
    document=deepcopy(collection)
    document['spec']['hosts']={h:document['spec']['hosts'][h] for h in selected if h in document['spec']['hosts']}
    package_hash=hashlib.sha256((root/'package-manifest.yaml').read_bytes()).hexdigest()
    fixed=dict(schema_version=1,kind='ImportedEvidenceSelection',package_manifest=str(root/'package-manifest.yaml'),
               package_sha256=package_hash,hostnames=selected,commands=[])
    try:
        for host,value in document['spec']['hosts'].items():
            for command,record in value['commands'].items():
                if record.get('status')!='success': continue
                relative=Path(record['file'])
                if relative.is_absolute() or '..' in relative.parts: fail('Package の command path を確認してください。')
                target=folder/relative
                expected=str(record['sha256']).removeprefix('sha256:')
                size=copy_command(root/relative,target,expected,capacity)
                fixed['commands'].append(dict(hostname=host,command=command,path=relative.as_posix(),sha256=expected,size=size,
                                             collected_at=record.get('collected_at')))
        if supplement:
            document,provenance=supplemental.merge(service,supplemental_plan,document,folder,capacity)
            fixed['supplement']=dict(snapshot=supplemental_plan,commands=provenance,reference_time=supplemental_plan['snapshot']['at_or_before'])
            fixed['commands'].extend(provenance)
        validate_document(document,kind='CollectionManifest')
        manifest=folder/'collection-manifest.json';manifest.write_bytes(encoded(document));manifest.chmod(0o600)
        inventory={'all':{'hosts':{h:inventory['all']['hosts'].get(h,dict(ansible_host=service.rows[h]['ip'],device_type=service.rows[h]['device_type'],group=service.rows[h]['role'],site=service.rows[h]['site'])) if supplement else inventory['all']['hosts'][h] for h in selected}}}
        hosts=folder/'hosts.yaml';hosts.write_text(yaml.safe_dump(inventory));hosts.chmod(0o600)
        if getattr(args,'include_dci_boundaries',False):
            boundary=resolve_imported_dci_boundaries(root,acknowledge_sensitive_config=acknowledged,required=True)
            from .dci_portable import build
            projected=build(boundary[0]['domains'],selected,boundary[0]['inventory_revision'])
            args._dci_boundary_domains=projected['domains'];args._dci_boundary_selected_hosts=selected
            boundary_path=folder/'dci-boundaries.json';boundary_path.write_bytes(encoded(projected));boundary_path.chmod(0o600)
            args._dci_boundary_source=str(boundary_path);args._dci_observations=[]
        fixed['package_id']=yaml.safe_load((root/'package-manifest.yaml').read_text())['metadata']['package_id']
        if hashlib.sha256((root/'package-manifest.yaml').read_bytes()).hexdigest()!=package_hash:
            fail('Package manifest が複製中に変更されました。')
        snapshot=folder/'package-selection.json';snapshot.write_bytes(encoded(fixed));snapshot.chmod(0o600)
        # Everything downstream now uses this source; none reopens the full Package.
        resources={r['resource_id']:r for r in links[7]['spec']['resources']}
        for kind,path,resource_id in [('mappings',links[3],'resolved_mappings'),('description_rules',links[4],'resolved_description_rules'),('roles',root/'policy/roles.resolved.yaml','resolved_roles'),('sites',root/'policy/sites.resolved.yaml','resolved_sites')]:
            target=folder/(kind+'.yaml')
            copy_command(path,target,resources[resource_id]['sha256'],capacity)
            setattr(args,kind,str(target))
        args._catalog_source=EvidenceCollectionSource(manifest,folder,'evidence-package-selection')
        args._catalog_inventory=str(hosts);args._catalog_snapshot=str(snapshot)
        args._selected_package_source=str(snapshot)
        args._selected_package_identities={h:identities[h] if h in identities else service.device(h) for h in selected}
        args.evidence_package=None
        capacity()
        if supplement:
            def fixed_check():
                check()
                supplemental.ensure_current(service)
            args._topology_checkpoint=fixed_check
    except BaseException:
        shutil.rmtree(folder)
        raise
