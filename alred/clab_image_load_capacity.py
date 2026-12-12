"""Fixed read-only remote filesystem projection for an image installation preview."""
from dataclasses import asdict
import json
from pathlib import PurePosixPath
import re
import stat

from .clab_environment import ProbeError
from .clab_servers import _path
from .runtime_capacity import capacity_from_sample


def unknown(additional,policy):
    return dict(status='unknown',additional_bytes=additional,policy=asdict(policy),total_bytes=None,available_bytes=None,
        available_percent=None,inode_available_percent=None,hold_reserve_bytes=None,shortfall_bytes=None)


def sample(runner,path,*,private=False):
    if not _path(path): raise ProbeError('確認済みの Docker root・配置 root が必要です。')
    value=runner.filesystem(path)
    # Do not infer writable from free byte counts. This fixed projection reads
    # kernel mount options and the device identity; never executes a write test.
    if private:
        ownership=runner._execute(('stat','-c','%f %u','--',path))
        try:
            fields=ownership['stdout'].strip().split()
            if ownership['returncode']!=0 or len(fields)!=2 or not fields[1].isdigit(): raise ValueError()
            mode,owner=int(fields[0],16),int(fields[1])
            if not stat.S_ISDIR(mode) or mode&0o077 or owner!=value['uid']: raise ValueError()
        except (KeyError,ValueError,TypeError,AttributeError):
            raise ProbeError('remote 配置先の私有 directory・所有者を確認できません。') from None
    result=runner._execute(('findmnt','--json','--output','TARGET,OPTIONS,MAJ:MIN','--target',path))
    try:
        data=json.loads(result['stdout'])
        mounts=data['filesystems']
        if result['returncode']!=0 or not isinstance(mounts,list) or len(mounts)!=1: raise ValueError()
        item=mounts[0];options=item['options'].split(',');device=item['maj:min'];target=item['target']
        if (not _path(target) and target!='/' or not PurePosixPath(path).is_relative_to(PurePosixPath(target))
                or not isinstance(device,str) or not re.fullmatch('[0-9]{1,20}:[0-9]{1,20}',device)
                or ('ro' in options)==('rw' in options)): raise ValueError()
        return dict(value,readonly='ro' in options,filesystem=device)
    except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
        raise ProbeError('remote filesystem の readonly・識別情報を確認できません。') from None


def remote_capacity(paths,runner,policy,check):
    try:
        check();initial={role:sample(runner,path,private=role=='staging') for role,path in paths.items()};check()
    except (ProbeError,TimeoutError,OSError):
        return (lambda role,additional:unknown(additional,policy)),'unknown'
    relation='same' if initial['staging']['filesystem']==initial['docker']['filesystem'] else 'different'
    def capacity(role,additional):
        check()
        try: current=sample(runner,paths[role],private=role=='staging')
        except (ProbeError,TimeoutError,OSError): return unknown(additional,policy)
        if current['filesystem']!=initial[role]['filesystem'] or current['uid']!=initial[role]['uid']:
            return unknown(additional,policy)
        return capacity_from_sample(total_bytes=current['total_bytes'],available_bytes=current['available_bytes'],
            inode_available_percent=current['inode_available_percent'],readonly=current['readonly'],
            additional_bytes=additional,policy=policy)
    return capacity,relation
