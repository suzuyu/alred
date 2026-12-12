"""Private, independently copied execution tree; never starts Containerlab."""
import json
import os
from pathlib import Path
import shlex
import tempfile

from .atomic_directory import publish
from .backup_crypto import capacity, source
from .backup_snapshot import private_parents
from .runtime_capacity import DEFAULT
from .webui.config import atomic_private


def prepare(immutable, destination, manifest, *, revalidate, check, policy=DEFAULT):
    from .lab_bundle_transfer import _verify, invalid
    immutable, destination = Path(immutable), Path(destination)
    _verify(immutable, manifest, check)
    revalidate(); check()
    if destination.exists() or destination.is_symlink():
        _verify(destination, manifest, check)
        return dict(execution_directory=str(destination), execution_prepared=True, execution_reused=True,
                    runtime_ready=False, external_cli='cd '+shlex.quote(str(destination))+' && containerlab deploy -t topology.clab.yaml')
    # The caller has established private parent directories inside its fixed root.
    if destination.parent.resolve() != destination.parent or not destination.parent.is_dir():
        invalid('実行用コピーの親 directory を確認してください。')
    capacity(destination.parent, sum(v['size'] for v in manifest['files'])+16*1024**2, policy)
    with tempfile.TemporaryDirectory(prefix='.prepare-', dir=destination.parent) as tmp:
        stage=Path(tmp)/'run';stage.mkdir(mode=0o700)
        for entry in manifest['files']:
            check()
            target=stage/entry['path']
            private_parents(stage, target.parent)
            with source(immutable/entry['path']) as (incoming, info):
                if info.st_size!=entry['size']: invalid('実行用コピー中に source size が変わりました。')
                fd=os.open(target,os.O_CREAT|os.O_EXCL|os.O_WRONLY,entry['mode'])
                with os.fdopen(fd,'wb') as outgoing:
                    count=0
                    while True:
                        check();capacity(stage,2*1024**2,policy)
                        block=incoming.read(min(1024**2,entry['size']-count+1))
                        if not block: break
                        count+=len(block)
                        if count>entry['size']: invalid('実行用コピーの source が増加しました。')
                        outgoing.write(block)
                    outgoing.flush();os.fsync(outgoing.fileno())
                    os.fchmod(outgoing.fileno(),entry['mode'])
        atomic_private(stage/'transfer-manifest.json',(json.dumps(manifest,sort_keys=True)+'\n').encode())
        _verify(stage,manifest,check)
        _verify(immutable,manifest,check)
        revalidate();check()
        publish(stage,destination)
    return dict(execution_directory=str(destination),execution_prepared=True,execution_reused=False,
                runtime_ready=False,external_cli='cd '+shlex.quote(str(destination))+' && containerlab deploy -t topology.clab.yaml')
