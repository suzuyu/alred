"""Remap known configuration references inside an isolated restore, never start it."""
import hashlib
import json
import os
from pathlib import Path

from .backup_archive import validate_manifest
from .backup_crypto import source, capacity
from .backup_snapshot import fail, relative
from .project import yml
from .runtime_config import read_document, load_runtime_config
from .runtime_capacity import DEFAULT
from .webui.config import atomic_private, private_directory

DEFINITIONS={'roles','sites','fabrics','mappings','description_rules','location_rules','transceiver_catalog','cable_colors'}


def prepare(folder, manifest, management, *, check=lambda:None):
    validate_manifest(manifest)
    folder=Path(folder).absolute()
    if folder.resolve()!=folder or not folder.is_dir(): fail('隔離復元 directory を指定してください。')
    metadata=manifest.get('metadata',{})
    references=metadata.get('references')
    if not isinstance(references,list) or len(references)>100000:
        fail('復元する設定参照の manifest がありません。')
    entries={v['path']:v for v in manifest['files']}
    def verified(name):
        name=relative(name)
        entry=entries.get(name)
        if not entry or entry['kind']!='file': fail('収録済み設定 file を指定してください。')
        check()
        path=folder/name
        with source(path) as (stream,info):
            if info.st_size!=entry['size'] or hashlib.file_digest(stream,'sha256').hexdigest()!=entry['sha256']:
                fail('隔離復元先の設定・鍵の hash が一致しません。')
        return path
    def absolute(value):
        if not isinstance(value,str) or not value or any(ord(c)<32 for c in value): fail('元の設定参照 path が不正です。')
        path=Path(value)
        if not path.is_absolute() or os.path.normpath(value)!=value: fail('元の参照は正規化された絶対 path が必要です。')
        return path
    mapped={};definitions={};tls={};runtimes={}
    for reference in references:
        if not isinstance(reference,dict) or type(reference.get('included')) is not bool: fail('設定参照の形式が不正です。')
        old=absolute(reference.get('source'))
        if not reference['included']:
            if reference.get('reason')!='not-configured': fail('未収録設定の理由を確認してください。')
            continue
        restored=verified(reference.get('path'))
        if str(old) in mapped and mapped[str(old)]!=str(restored): fail('同じ元設定の復元先が重複しています。')
        mapped[str(old)]=str(restored)
        purpose=reference.get('purpose')
        if purpose=='definition':
            key=reference.get('definition')
            if key not in DEFINITIONS or key in definitions: fail('定義設定名の重複・未知項目があります。')
            definitions[key]=str(restored)
        if purpose in {'tls-certificate','tls-private-key'}:
            if purpose in tls: fail('TLS pair が重複しています。')
            tls[purpose]=str(restored)
        if purpose=='runtime-definition': runtimes[str(old)]=restored
    if bool(tls.get('tls-certificate'))!=bool(tls.get('tls-private-key')): fail('TLS 証明書と鍵の収録 pair が不足しています。')
    recovery=folder/'recovery'
    if recovery.exists() or recovery.is_symlink(): fail('設定復元の試行があります。archive から新しい隔離先へ復元してください。')
    # Parse all old markers and runtime definitions before any mutation.
    runtime_data={}
    for old,path in runtimes.items():
        document,_=read_document(path)
        if set(document)!={'schema_version','locks','devices'} or not isinstance(document['locks'],dict) or set(document['locks'])!={'root'}:
            fail('runtime 定義の項目を確認してください。')
        old_root=document['locks']['root']
        if not isinstance(old_root,str) or not old_root: fail('runtime lock root が不正です。')
        old_root=os.path.abspath(Path(old).parent/old_root)
        new_root=folder/'runtime-locks'/hashlib.sha256(old_root.encode()).hexdigest()
        new_source=recovery/'runtime'/(hashlib.sha256(old.encode()).hexdigest()+'.yaml')
        runtime_data[old]=(new_source,dict(document,locks=dict(root=str(new_root))))
    markers=[]
    for row in management['projects']:
        old_root=absolute(row['original_root']);new_root=Path(row['root'])
        if new_root!=folder/'projects'/row['metadata_id']: fail('Project の隔離復元先が一致しません。')
        prefix=new_root.relative_to(folder).as_posix()+'/'
        for name in entries:
            if name.startswith(prefix) and Path(name).name=='.lock':
                marker=verified(name);value,_=read_document(marker)
                if set(value)!={'schema_version','runtime_config'} or not isinstance(value['runtime_config'],str):
                    fail('Project の .lock 形式が不正です。')
                old_parent=old_root/marker.relative_to(new_root).parent
                original=os.path.abspath(old_parent/value['runtime_config'])
                if original not in runtime_data: fail('.lock の参照先 runtime 定義が未収録です。')
                markers.append((marker,runtime_data[original][0]))
    web_runtime=metadata.get('web_runtime_source')
    if web_runtime is not None and web_runtime not in runtime_data: fail('Web の runtime 設定が未収録です。')
    ssh_document=None;ssh_original=None
    ssh_name='web/ssh-bastion-profiles.yaml'
    if ssh_name in entries:
        from .ssh_bastion import load
        ssh_path=verified(ssh_name)
        ssh_document,_=load(ssh_path)
        ssh_original=ssh_path.read_bytes()
        old_state=absolute(metadata.get('source_state'))
        for profile in ssh_document['ssh_profiles'].values():
            for key in ('host_key_ref','credential_ref'):
                if key in profile:
                    old=str(old_state/profile[key]);expected=folder/'web'/profile[key]
                    if mapped.get(old)!=str(expected): fail('SSH の鍵参照と隔離先の対応が一致しません。')
            profile['enabled']=False
            profile['revision']+=1
        for route in ssh_document['ssh_routes'].values():
            route['enabled']=False
            route['revision']+=1
    check();capacity(folder,1024**2,DEFAULT);private_directory(recovery);private_directory(recovery/'runtime')
    if ssh_document is not None:
        check();raw=yml(ssh_document).encode();capacity(folder,len(ssh_original)+2*len(raw)+1024**2,DEFAULT)
        atomic_private(recovery/'ssh-bastion-profiles.original.yaml',ssh_original)
        atomic_private(folder/ssh_name,raw)
    for path,document in runtime_data.values():
        check();raw=yml(document).encode();capacity(folder,len(raw)+1024**2,DEFAULT)
        atomic_private(path,raw);load_runtime_config(str(path))
    default_definitions={name:str(recovery/({"description_rules":"description-rules", "location_rules":"location-rules",
                                            "transceiver_catalog":"transceiver-catalog", "cable_colors":"CableColor"}.get(name,name)+'.yaml'))
                         for name in DEFINITIONS}
    config=dict(host='127.0.0.1',port=11080,mode='local',state_dir=str(folder/'web'),
                workspace=str(folder/'projects'),open_browser=False,**(default_definitions|definitions))
    # Even an empty Project set needs an explicit, isolated workspace.
    private_directory(folder/'projects')
    if tls: config.update(tls_mode='provided',tls_cert=tls['tls-certificate'],tls_key=tls['tls-private-key'])
    if web_runtime: config['runtime_config']=str(runtime_data[web_runtime][0])
    for marker,path in markers:
        check();atomic_private(marker,yml(dict(schema_version=1,runtime_config=str(path))).encode())
    atomic_private(recovery/'webui.yaml',yml(config).encode())
    report=dict(schema_version=1,config=str(recovery/'webui.yaml'),references=mapped,
                runtime_sources={old:str(v[0]) for old,v in runtime_data.items()},markers=len(markers),
                ssh_profiles_suspended=len(ssh_document['ssh_profiles']) if ssh_document is not None else 0,
                activated=False,ready_for_activation=False,
                pending_gates=['artifact-root-and-reference-validation','stopped-server-activation'])
    atomic_private(recovery/'settings-report.json',(json.dumps(report,sort_keys=True)+'\n').encode())
    return report
