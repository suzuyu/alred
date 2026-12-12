"""Explicit stopped-sender recovery of an incomplete private SSH transfer."""
import hashlib
import json
import re

from .lab_bundle_remote import encoded, _json, _read_json
from .lab_bundle_transfer import invalid

MAXIMUM=48*1024**3


def identity(owner,transfer_id):
    try: value=json.loads(owner)
    except (ValueError,UnicodeError): invalid('残留 lock の所有記録が不正です。')
    if (not isinstance(value,dict) or set(value)!={'transfer_id','token'}
            or value['transfer_id']!=transfer_id or not isinstance(value['token'],str)
            or not re.fullmatch(r'[a-f0-9]{64}',value['token'])):
        invalid('残留 lock は指定した未完了転送の所有ではありません。')


def snapshot(files,base,requested,document,*,saved_owner=None):
    journal=base/'jobs'/requested['transfer_id'];lock=base/'.transfer-lock'
    files.directory(journal)
    if _read_json(files,journal/'request.json',16384)!=requested:
        invalid('元の転送と固定要求が一致しません。復旧では変更できません。')
    if files.exists(journal/'completed.json'):
        invalid('完了記録があります。未完了解錠ではなく完了記録の照合を使用してください。')
    started=_read_json(files,journal/'started.json',16384)
    target=base/'generations'/requested['generation_id']/'bundles'/requested['sha256']
    execution=base/'instances'/requested['instance_id']/'runs'/requested['generation_id']
    expected=dict(schema_version=1,request=requested,phase='STARTED',directory=str(target),runtime_ready=False,execution_prepared=False)
    if started!=expected: invalid('元の開始記録が固定要求と一致しません。')
    if files.exists(lock/'owner'):
        owner=files.read(lock/'owner',4096)
        if saved_owner is not None and owner!=saved_owner:
            invalid('復旧中に lock の所有者が変更されました。')
    elif saved_owner is not None:
        owner=saved_owner
        if files.exists(lock) and files.file_paths(lock):
            invalid('所有記録のない lock に未知の file があります。')
    else:
        invalid('指定した転送の残留 lock 所有記録がありません。')
    identity(owner,requested['transfer_id'])
    if files.exists(lock) and files.file_paths(lock)-{'owner'}:
        invalid('残留 lock に未知の file があります。')
    allowed={e['path'] for e in document['files']}|{'transfer-manifest.json'}
    remaining=MAXIMUM;trees=[]
    for path in (base/'staging'/requested['transfer_id'],base/'staging'/(requested['transfer_id']+'-execution'),target,execution):
        tree=files.fingerprint_tree(path,remaining) if files.exists(path) else None
        if tree:
            if any(e['type']=='file' and e['path'] not in allowed for e in tree['entries']):
                invalid('残留配置に未知の file があります。稼働状態・所有者を調査してください。')
            remaining-=tree['bytes']
        trees.append(dict(path=str(path),tree=tree))
    value=dict(schema_version=1,request=requested,started=started,owner_sha256=hashlib.sha256(owner).hexdigest(),trees=trees)
    digest=hashlib.sha256(encoded(value)).hexdigest()
    report=dict(schema_version=1,phase='INCOMPLETE_INSPECTED',runtime_ready=False,
                transfer_id=requested['transfer_id'],snapshot_sha256=digest,
                placement_bytes=MAXIMUM-remaining,
                placements=[dict(directory=t['path'],exists=t['tree'] is not None,
                                 files=sum(e['type']=='file' for e in t['tree']['entries']) if t['tree'] else 0,
                                 bytes=t['tree']['bytes'] if t['tree'] else 0) for t in trees],
                source_stopped_verified=False,files_removed=False,transfer_replayed=False)
    return report,owner


def recover(files,base,requested,document,options,*,revalidate,check):
    """No write for inspection; explicit release has a durable recovery barrier."""
    guard=base/'.transfer-recovery-lock'
    if options['mode']=='inspect':
        if files.exists(guard): invalid('復旧処理の記録が残っています。同じ recovery ID で再照合してください。')
        report,_=snapshot(files,base,requested,document)
        revalidate();check()
        return report
    digest=options.get('snapshot');reason=options.get('reason');ident=options.get('id')
    if (options.get('sender_stopped') is not True or not isinstance(reason,str) or not 1<=len(reason.strip())<=1000
            or any(ord(c)<32 for c in reason) or not isinstance(digest,str) or not re.fullmatch(r'[a-f0-9]{64}',digest)
            or not isinstance(ident,str) or not re.fullmatch(r'[a-f0-9]{32}',ident)):
        invalid('解錠には送信停止の明示確認・理由・照会 hash・recovery ID が必要です。')
    journal=base/'jobs'/requested['transfer_id']
    intent_path=journal/('recovery-'+ident+'-intent.json')
    released_path=journal/('recovery-'+ident+'-released.json')
    guard_owner=encoded(dict(recovery_id=ident,transfer_id=requested['transfer_id'],snapshot_sha256=digest))
    resumed=files.exists(guard)
    if not resumed and files.exists(released_path):
        prior=_read_json(files,released_path,32768)
        if (not isinstance(prior,dict) or prior.get('phase')!='INCOMPLETE_UNLOCKED'
                or prior.get('transfer_id')!=requested['transfer_id'] or prior.get('recovery_id')!=ident
                or prior.get('snapshot_sha256')!=digest or prior.get('reason')!=reason.strip()
                or prior.get('lock_released') is not True or prior.get('runtime_ready') is not False):
            invalid('以前の解錠結果と明示要求が一致しません。')
        intent=_read_json(files,intent_path,32768)
        if not isinstance(intent,dict) or intent.get('request')!=requested:
            invalid('以前の復旧記録の固定要求が異なります。')
        revalidate();check()
        return prior
    if resumed:
        if files.exists(guard/'owner'):
            if files.read(guard/'owner',4096)!=guard_owner or files.file_paths(guard)!={'owner'}:
                invalid('別の復旧処理が残っています。同じ recovery ID を確認してください。')
        elif not files.exists(released_path) or files.file_paths(guard):
            invalid('復旧 lock の所有者を確認できません。解錠結果と同じ recovery ID を確認してください。')
        intent=_read_json(files,intent_path,32768)
        if (not isinstance(intent,dict) or intent.get('request')!=requested or intent.get('snapshot_sha256')!=digest
                or intent.get('reason')!=reason.strip() or intent.get('recovery_id')!=ident
                or intent.get('sender_stopped') is not True or not isinstance(intent.get('owner'),str)):
            invalid('復旧意図記録と明示要求が一致しません。')
        owner=intent['owner'].encode()
    else:
        report,owner=snapshot(files,base,requested,document)
        if report['snapshot_sha256']!=digest: invalid('照会後に残留データが変更されました。再照会してください。')
        intent=dict(schema_version=1,phase='UNLOCK_INTENT',request=requested,recovery_id=ident,
                    snapshot_sha256=digest,reason=reason.strip(),sender_stopped=True,owner=owner.decode())
        if files.exists(intent_path):
            if _read_json(files,intent_path,32768)!=intent:
                invalid('同じ recovery ID の復旧意図記録が異なります。')
        else: _json(files,intent_path,intent)
        revalidate();check()
        # Publish a fully owned barrier atomically. A crash before publication
        # leaves an inspectable private directory, never an ownerless barrier.
        prepared=journal/('recovery-'+ident+'-lock')
        if files.exists(prepared):
            if files.read(prepared/'owner',4096)!=guard_owner or files.file_paths(prepared)!={'owner'}:
                invalid('復旧 lock の準備記録が異なります。')
        else:
            files.mkdir_new(prepared);_json(files,prepared/'owner',json.loads(guard_owner))
        files.rename_new(prepared,guard)
    # Once the intent exists, an interruption retains the recovery barrier.
    report,checked_owner=snapshot(files,base,requested,document,saved_owner=owner)
    if report['snapshot_sha256']!=digest or checked_owner!=owner:
        invalid('復旧中に残留データが変更されました。解錠しません。')
    revalidate();check()
    lock=base/'.transfer-lock'
    if files.exists(lock/'owner'):
        files.remove_owned_lock(lock,owner)
    elif files.exists(lock):
        # A prior acknowledged intent may have removed the owner before rmdir.
        if files.file_paths(lock): invalid('残留 lock の内容が変更されています。')
        files.checkpoint();files.client.rmdir(str(lock))
    result=dict(report,phase='INCOMPLETE_UNLOCKED',recovery_id=ident,reason=reason.strip(),
                sender_stopped_confirmed=True,source_stopped_verified=False,lock_released=True)
    if files.exists(released_path):
        if _read_json(files,released_path,32768)!=result: invalid('解錠結果の記録が一致しません。')
    else:
        _json(files,released_path,result)
    revalidate();check()
    if files.exists(guard/'owner'):
        files.remove_owned_lock(guard,guard_owner)
    else:
        # Only the identical intent and release receipt verified above permit
        # resuming rmdir after an acknowledged owner removal. Other transfers
        # remain blocked until the guard directory itself has been removed.
        if files.file_paths(guard): invalid('復旧 lock の内容が変更されています。')
        files.checkpoint();files.client.rmdir(str(guard))
    return result
