"""Bounded private SFTP operations on an explicitly authorized server session."""
import errno
import hashlib
from pathlib import PurePosixPath
import stat
import time

import paramiko

from .clab_servers import _path
from .clab_environment import ProbeError
from .clab_ssh_probe import SSHProbeRunner
from .runtime_capacity import DEFAULT
from .ssh_bastion import Session


class RemoteFiles:
    def __init__(self,session,root,*,check=lambda:None,policy=DEFAULT,factory=paramiko.SFTPClient.from_transport):
        if not isinstance(session,Session) or session.purpose!='server' or not _path(root):
            raise ProbeError('明示した server 用途の SSH session と登録 root が必要です。')
        self.session,self.root,self.check,self.policy=session,PurePosixPath(root),check,policy
        self.probe=SSHProbeRunner(session,check=check)
        self.sample=self.probe.filesystem(root)
        self.sample_at=time.monotonic()
        self.uid=self.sample['uid']
        self.client=factory(session.connect())
        self.client.get_channel().settimeout(session.timeout)
        self.closed=False
        try:
            # Inspect every ancestor without following an alias to another root.
            path=PurePosixPath('/')
            for part in self.root.parts[1:]:
                path/=part
                info=self.client.lstat(str(path))
                if not stat.S_ISDIR(info.st_mode): raise ProbeError('remote root の親に symlink／非 directory があります。')
            self.directory(self.root)
        except BaseException:
            self.close();raise

    def checkpoint(self):
        self.check();self.session.check()

    def path(self,value):
        path=PurePosixPath(value)
        if (not _path(str(path)) or str(path)!=str(value) or not path.is_relative_to(self.root)
                or len(path.parts)-len(self.root.parts)>64):
            raise ProbeError('remote path は登録 root 内の正規化済み絶対 path にしてください。')
        return path

    def _private(self,info,directory):
        predicate=stat.S_ISDIR if directory else stat.S_ISREG
        if (not predicate(info.st_mode) or info.st_uid!=self.uid or info.st_mode & 0o077):
            raise ProbeError('remote file の所有者・私有 mode・種別を確認してください。')

    def directory(self,value,*,create=False):
        path=self.path(value)
        current=self.root
        for part in (None,*path.relative_to(self.root).parts):
            self.checkpoint()
            if part is not None: current/=part
            try: info=self.client.lstat(str(current))
            except OSError as exc:
                if exc.errno!=errno.ENOENT or not create or part is None: raise
                self.ensure_capacity(65536)
                self.client.mkdir(str(current),mode=0o700)
                info=self.client.lstat(str(current))
            self._private(info,True)
        return path

    def ensure_capacity(self,additional):
        self.checkpoint()
        if time.monotonic()-self.sample_at>=1:
            self.sample=self.probe.filesystem(str(self.root));self.sample_at=time.monotonic()
            if self.sample['uid']!=self.uid: raise ProbeError('remote 実行 user が変更されています。')
        reserve=max(self.policy.hold_bytes,int(self.sample['total_bytes']*self.policy.hold_percent/100))
        inode=self.sample['inode_available_percent']
        if self.sample['available_bytes']-additional<=reserve or inode is not None and inode<=self.policy.hold_inode_percent:
            raise ProbeError('remote root の保護空き容量／inode を確保できません。')

    def exists(self,value):
        path=self.path(value);self.checkpoint()
        try: self.client.lstat(str(path));return True
        except OSError as exc:
            if exc.errno==errno.ENOENT: return False
            raise

    def mkdir_new(self,value):
        path=self.path(value);self.directory(path.parent,create=True);self.ensure_capacity(65536)
        self.client.mkdir(str(path),mode=0o700)
        self._private(self.client.lstat(str(path)),True)

    def file_paths(self,value):
        root=self.directory(value);pending=[root];found=[];count=0
        while pending:
            directory=pending.pop();self.checkpoint()
            for info in self.client.listdir_attr(str(directory)):
                self.checkpoint();count+=1
                if count>30000: raise ProbeError('remote file／directory 件数が上限を超えています。')
                if not isinstance(info.filename,str) or '/' in info.filename or info.filename in {'.','..',''}:
                    raise ProbeError('remote directory の entry 名が不正です。')
                path=self.path(directory/info.filename)
                if stat.S_ISDIR(info.st_mode):
                    self._private(info,True);pending.append(path)
                else:
                    self._private(info,False);found.append(path.relative_to(root).as_posix())
                    if len(found)>10001: raise ProbeError('remote file 件数が上限を超えています。')
        return set(found)

    def remove_owned_lock(self,directory,owner):
        directory=self.path(directory)
        if self.read(directory/'owner',1024)!=owner:
            raise ProbeError('remote 転送 lock の所有情報が一致しません。')
        self.checkpoint()
        self.client.remove(str(directory/'owner'))
        self.client.rmdir(str(directory))

    def fingerprint_tree(self,value,maximum):
        """Stream hashes of private files without trusting a transfer manifest."""
        root=self.directory(value);pending=[root];entries=[];total=0;count=0
        while pending:
            directory=self.directory(pending.pop());self.checkpoint()
            for info in sorted(self.client.listdir_attr(str(directory)),key=lambda v:v.filename):
                self.checkpoint();count+=1
                if count>30000: raise ProbeError('復旧照会の entry 上限を超えています。')
                if not isinstance(info.filename,str) or '/' in info.filename or info.filename in {'','.','..'}:
                    raise ProbeError('復旧照会の entry 名が不正です。')
                path=self.path(directory/info.filename)
                name=path.relative_to(root).as_posix()
                if stat.S_ISDIR(info.st_mode):
                    self._private(info,True);pending.append(path)
                    entries.append(dict(path=name,type='directory',mode=stat.S_IMODE(info.st_mode)))
                    continue
                self._private(info,False)
                if info.st_size<0 or total+info.st_size>maximum:
                    raise ProbeError('復旧照会の容量上限を超えています。')
                digest=hashlib.sha256();size=0
                self.directory(path.parent)
                with self.client.open(str(path),'rb') as incoming:
                    while True:
                        self.checkpoint()
                        block=incoming.read(min(1024**2,info.st_size-size+1))
                        if not block: break
                        size+=len(block);digest.update(block)
                        if size>info.st_size: raise ProbeError('復旧照会中に file が増加しました。')
                after=self.client.lstat(str(path));self._private(after,False)
                if (size,after.st_size,after.st_mtime,after.st_mode)!=(info.st_size,info.st_size,info.st_mtime,info.st_mode):
                    raise ProbeError('復旧照会中に file が変更されました。')
                total+=size
                entries.append(dict(path=name,type='file',size=size,sha256=digest.hexdigest(),mode=stat.S_IMODE(info.st_mode)))
        if sum(e['type']=='file' for e in entries)>10001: raise ProbeError('復旧照会の file 上限を超えています。')
        return dict(entries=sorted(entries,key=lambda e:e['path']),bytes=total)

    def read(self,value,maximum):
        path=self.path(value);self.directory(path.parent);self.checkpoint()
        info=self.client.lstat(str(path));self._private(info,False)
        if info.st_size>maximum: raise ProbeError('remote file の読取上限を超えています。')
        data=bytearray()
        with self.client.open(str(path),'rb') as incoming:
            while True:
                self.checkpoint()
                block=incoming.read(min(1024**2,maximum-len(data)+1))
                if not block: break
                data.extend(block)
                if len(data)>maximum: raise ProbeError('remote file が読取中に増加しました。')
        after=self.client.lstat(str(path));self._private(after,False)
        if (info.st_size,info.st_mtime)!=(after.st_size,after.st_mtime) or len(data)!=info.st_size:
            raise ProbeError('remote file が読取中に変更されています。')
        return bytes(data)

    def write_new(self,value,incoming,size,sha256,mode=0o600):
        path=self.path(value)
        if mode not in {0o600,0o700} or type(size) is not int or size<0:
            raise ProbeError('remote file の size／mode が不正です。')
        self.directory(path.parent,create=True);self.ensure_capacity(size)
        digest=hashlib.sha256();count=0
        # Standard SFTP CREATE|EXCL: a previous file must never be truncated.
        with self.client.open(str(path),'wx') as outgoing:
            outgoing.chmod(mode)
            if size >= 16*1024**2 and isinstance(outgoing,paramiko.SFTPFile):
                outgoing.set_pipelined(True)
            while True:
                self.checkpoint();self.ensure_capacity(2*1024**2)
                block=incoming.read(min(1024**2,size-count+1))
                if not block: break
                count+=len(block)
                if count>size: raise ProbeError('送信元が固定サイズを超えました。')
                outgoing.write(block);digest.update(block)
                self.sample['available_bytes']-=len(block)
            outgoing.flush()
        if count!=size or digest.hexdigest()!=sha256:
            raise ProbeError('送信元の hash／サイズが固定要求と一致しません。')
        self.verify(path,size,sha256,mode)

    def verify(self,value,size,sha256,mode):
        path=self.path(value);self.directory(path.parent);self.checkpoint()
        info=self.client.lstat(str(path));self._private(info,False)
        if info.st_size!=size or stat.S_IMODE(info.st_mode)!=mode: raise ProbeError('remote file の size／mode が一致しません。')
        digest=hashlib.sha256();count=0
        if size >= 16*1024**2 and isinstance(self.client,paramiko.SFTPClient):
            # Hash on the authenticated server without refetching a multi-GiB file.
            result = self.probe._execute(("sha256sum","--",str(path)))
            if result["returncode"] or result["stdout"] != f"{sha256}  {path}\n":
                raise ProbeError("remote file の hash が一致しません。")
            after=self.client.lstat(str(path))
            self._private(after,False)
            if after.st_size!=size or stat.S_IMODE(after.st_mode)!=mode:
                raise ProbeError("remote file の検証中に size／mode が変化しました。")
            return
        with self.client.open(str(path),'rb') as incoming:
            while True:
                self.checkpoint()
                block=incoming.read(min(1024**2,size-count+1))
                if not block: break
                count+=len(block);digest.update(block)
                if count>size: raise ProbeError('remote file の検証上限を超えました。')
        if count!=size or digest.hexdigest()!=sha256: raise ProbeError('remote file の hash が一致しません。')
        self._private(self.client.lstat(str(path)),False)

    def rename_new(self,source,target):
        source,target=self.path(source),self.path(target)
        self.directory(source.parent);self.directory(target.parent,create=True);self.checkpoint()
        # Deliberately NOT posix_rename, which replaces existing destinations.
        self.client.rename(str(source),str(target))

    def close(self):
        if not self.closed:
            self.closed=True;self.client.close()

    def __enter__(self): return self
    def __exit__(self,*error): self.close()
