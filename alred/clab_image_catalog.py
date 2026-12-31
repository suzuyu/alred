"""Private immutable image objects and caller-owned registry transactions.

Registration never loads an image or contacts Docker. Files may precede a failed
registry transaction, but only committed registry rows are publicly selectable.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile

from .clab_image_archive import inspect_archive
from .clab_servers import ServerError, _id
from .runtime_capacity import DEFAULT, inspect_capacity
from .webui.config import private_directory


def fail(message, code='CLAB_IMAGE_CATALOG'):
    raise ServerError(message, code)


def root_directory(value):
    root = Path(value).absolute()
    if root.resolve() != root:
        fail('Image 保管先に symlink は使用できません。')
    private_directory(root)
    return root


def require_space(root, additional, policy):
    if inspect_capacity(root, additional, policy)['status'] not in {'ok','warning'}:
        fail('Image 保管の追加容量と保護空きを確保できません。', 'CLAB_IMAGE_CAPACITY')


def prepare(root, source, *, maximum_archive_bytes=64*1024**3,
            maximum_content_bytes=128*1024**3, check=lambda: None, policy=DEFAULT):
    """Freeze and inspect a private copy before making an immutable object available."""
    if any(type(v) is not int or not 1024 <= v <= 1024**4 for v in (maximum_archive_bytes, maximum_content_bytes)):
        fail("Image 検査の容量上限は 1 KiB～1 TiB の byte 数で指定してください。")
    root = root_directory(root)
    path = Path(source).absolute()
    if path.resolve() != path:
        fail('Image 入力は symlink のない通常 file を指定してください。')
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os,'O_NOFOLLOW',0))
    temporary = None
    try:
        with os.fdopen(descriptor,'rb') as incoming:
            before = os.fstat(incoming.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > maximum_archive_bytes:
                fail('Image 入力の file 種別・容量上限を確認してください。')
            require_space(root,before.st_size+16*1024**2,policy)
            temporary = Path(tempfile.mkdtemp(prefix='.image-',dir=root))
            copy = temporary/'image.tar'
            fd = os.open(copy,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'wb') as out:
                count=0
                while True:
                    check(); require_space(root,2*1024**2,policy)
                    block=incoming.read(min(1024**2,before.st_size-count+1))
                    if not block: break
                    count += len(block)
                    if count>before.st_size: fail('コピー中に Image 入力が変更されました。')
                    out.write(block)
                out.flush(); os.fsync(out.fileno())
            after=os.fstat(incoming.fileno())
            if count != before.st_size or (before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(after.st_size,after.st_mtime_ns,after.st_ctime_ns):
                fail('コピー中に Image 入力が変更されました。')
        return _publish_staged(root,temporary,maximum_archive_bytes,maximum_content_bytes,check,policy)
    finally:
        if temporary is not None and temporary.exists(): shutil.rmtree(temporary)


def _publish_staged(root,temporary,maximum_archive_bytes,maximum_content_bytes,check,policy,progress=None,*,validate=None):
    """Only a caller-owned private directory, never a supplied input directory."""
    copy = temporary / 'image.tar'
    if temporary.parent != root or temporary.resolve() != temporary or set(temporary.iterdir()) != {copy}:
        fail('Image の一時保管先を確認してください。')
    observed=inspect_archive(copy,maximum_archive_bytes=maximum_archive_bytes,
                             maximum_content_bytes=maximum_content_bytes,check=check,progress=progress)
    if validate is not None:
        validate(observed)
    ident=observed['archive_sha256']
    payload=(json.dumps(observed,ensure_ascii=False,sort_keys=True)+'\n').encode()
    fd=os.open(temporary/'inspection.json',os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'wb') as out:
        out.write(payload); out.flush(); os.fsync(out.fileno())
    objects=root/'sha256'; private_directory(objects)
    target=objects/ident
    check(); require_space(root,65536,policy)
    # A per-root file guard makes publication exclusive and never replaces objects.
    from .runtime_locks import LockRoot
    with LockRoot(root/'.locks').guard():
        if target.exists() or target.is_symlink():
            stored = load(root,ident,check=check)
            if 'manifest_digest' not in stored:
                observed.pop('manifest_digest', None)
            if stored != observed:
                fail('同じ archive hash の保管情報が一致しません。')
        else:
            os.rename(temporary,target)
            fd=os.open(objects,os.O_RDONLY|os.O_DIRECTORY)
            try: os.fsync(fd)
            finally: os.close(fd)
    return dict(id=ident,inspection=observed)


def load(root, ident, *, check=lambda: None):
    import re
    if not isinstance(ident,str) or not re.fullmatch(r'[a-f0-9]{64}',ident): fail('Image artifact ID が不正です。')
    root=root_directory(root); folder=root/'sha256'/ident
    if folder.resolve()!=folder: fail('Image object の path が不正です。')
    from .webui.config import read_private
    try: observed=json.loads(read_private(folder/'inspection.json',maximum=65536))
    except (ValueError,UnicodeError) as exc: raise ServerError('Image 保管情報が不正です。','CLAB_IMAGE_CATALOG') from exc
    if not isinstance(observed,dict) or observed.get('archive_sha256')!=ident:
        fail('Image object の識別子が一致しません。')
    fd=os.open(folder/'image.tar',os.O_RDONLY|os.O_NONBLOCK|getattr(os,'O_NOFOLLOW',0))
    with os.fdopen(fd,'rb') as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_mode&0o077 or info.st_size!=observed.get('archive_bytes'):
            fail('Image object の種別・権限・容量が一致しません。')
        digest=hashlib.sha256(); count=0
        while True:
            check(); block=stream.read(min(1024**2, info.st_size-count+1))
            if not block: break
            count += len(block)
            if count>info.st_size: fail('Image object が読込中に変更されました。')
            digest.update(block)
        after=os.fstat(stream.fileno())
        if (info.st_mtime_ns,info.st_ctime_ns)!=(after.st_mtime_ns,after.st_ctime_ns): fail('Image object が読込中に変更されました。')
        if digest.hexdigest()!=ident: fail('Image object の hash が一致しません。')
    return observed


def initialize(db):
    db.execute('CREATE TABLE IF NOT EXISTS clab_image_artifacts(id TEXT PRIMARY KEY, revision INTEGER NOT NULL, inspection TEXT NOT NULL, projects TEXT NOT NULL, source_note TEXT NOT NULL, actor TEXT NOT NULL, registered_at TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS clab_image_events(id INTEGER PRIMARY KEY AUTOINCREMENT, artifact_id TEXT NOT NULL, revision INTEGER NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL)')


def register(db, prepared, *, projects, source_note, actor, expected_revision=0):
    if not db.in_transaction: fail('Image 登録には呼出元 transaction が必要です。')
    if (not isinstance(projects,list) or not projects or len(projects)>1000 or len(set(projects))!=len(projects)
            or any(v!='*' and not _id(v) for v in projects) or '*' in projects and projects!=['*']):
        fail('Image の利用可能 Project を指定してください。')
    for value in (source_note,actor):
        if not isinstance(value,str) or not 1<=len(value.strip())<=1024 or any(ord(c)<32 for c in value):
            fail('Image の由来・利用確認と登録者を記載してください。')
    ident=prepared['id']; observed=prepared['inspection']
    if observed.get('archive_sha256')!=ident or observed.get('verified') is not True: fail('検証済みの Image object を指定してください。')
    row=db.execute('SELECT revision FROM clab_image_artifacts WHERE id=?',(ident,)).fetchone()
    if type(expected_revision) is not int or expected_revision<0 or (row[0] if row else 0)!=expected_revision:
        fail('Image 登録が更新されています。再確認してください。','CLAB_IMAGE_CONFLICT')
    if not row and db.execute('SELECT count(*) FROM clab_image_artifacts').fetchone()[0]>=1000:
        fail('Image 登録の上限（1,000 件）です。')
    revision=expected_revision+1; now=datetime.now(timezone.utc).isoformat()
    db.execute('INSERT INTO clab_image_artifacts VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET revision=excluded.revision,inspection=excluded.inspection,projects=excluded.projects,source_note=excluded.source_note,actor=excluded.actor,registered_at=excluded.registered_at',
        (ident,revision,json.dumps(observed,sort_keys=True),json.dumps(projects),source_note,actor,now))
    db.execute('INSERT INTO clab_image_events(artifact_id,revision,actor,at) VALUES(?,?,?,?)',(ident,revision,actor,now))
    if row:
        from .clab_image_defaults import restrict_defaults
        restrict_defaults(db, ident, projects)
    return dict(id=ident,revision=revision,inspection=observed,allowed_projects=projects,source_note=source_note,actor=actor,registered_at=now)


def listing(db):
    return [dict(id=r[0],revision=r[1],inspection=json.loads(r[2]),allowed_projects=json.loads(r[3]),source_note=r[4],actor=r[5],registered_at=r[6])
            for r in db.execute('SELECT * FROM clab_image_artifacts ORDER BY registered_at,id')]
