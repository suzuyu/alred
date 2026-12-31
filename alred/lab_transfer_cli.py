"""Place a verified generated Lab on a registered local or SSH execution server."""
import json
import sqlite3
import sys
import time
from . import clab_servers
from .project import ProjectError
from .lab_transfer_service import registration, transfer  # noqa: F401
from .webui.config import WebUIError
from .backup_crypto import BackupCryptoError
from .backup_snapshot import BackupSnapshotError
from .runtime_locks import LockError
from .ssh_bastion import BastionError
from .clab_environment import ProbeError
import paramiko



def run(args):
    try:
        from .ssh_bastion_cli import configured
        from .ssh_bastion import load, trust_digest, fail as route_fail
        from .project import Project
        project=Project(args.directory)
        initial=project.inspect()
        identity=initial['project']['id']
        from .lab_lifecycle import validate_request
        validate_request(args)
        if getattr(args,'bind_runtime',False):
            from .lab_transfer_service import registration_metadata
            server,_=registration_metadata(args.store,args.server_id,project,identity)
            if server['transport']=='local' and any(getattr(args,k,None) for k in (
                    'ssh_bastion_profiles','ssh_bastion_route','bastion_auth','bastion_username',
                    'ask_bastion_user','ask_bastion_pass','ask_bastion_key_passphrase')):
                raise ProjectError('CLAB_TRANSFER_INVALID','local 稼働先の公開に SSH 認証は指定できません。')
        with configured(args,purpose='server',project_identity=identity) as session:
            last=0.0
            def check():
                nonlocal last
                if session is None: return
                now=time.monotonic()
                if now<last: return
                last=now+0.25
                record=args._ssh_bastion_record
                from pathlib import Path
                path=Path(record['source_path'])
                document,digest=load(path)
                profile=document['ssh_profiles'].get(record['profile_id'])
                if (digest!=record['source_sha256'] or not profile
                        or trust_digest(document,profile,path.parent)!=record['known_hosts_sha256']):
                    route_fail('転送中に SSH 経路・ホスト鍵が変更されています。','SSH_ROUTE_CHANGED')
            if getattr(args,'bind_runtime',False):
                result=bind_runtime(args,check=check,session=session,
                    session_record=getattr(args,'_ssh_bastion_record',None))
            else:
                if getattr(args,'runtime_identity_sha256',None) or getattr(args,'confirm_runtime_binding',False):
                    raise clab_servers.ServerError('稼働 identity と確認は --bind-runtime と合わせて指定してください。','CLAB_TRANSFER_INVALID')
                result=transfer(args,session=session,check=check)
        if getattr(args, 'inspect_start', False):
            from .lab_start_resources import guidance
            command = guidance(result, project, expected_revision=initial['current'])
            if command:
                result['external_cli'] = command
            else:
                result['start_blocked'] = '台帳の公開世代、登録先、資源、競合、確認時刻を再確認してください。'
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (BastionError, ProbeError, ProjectError, clab_servers.ServerError, WebUIError, LockError, BackupCryptoError, BackupSnapshotError) as exc:
        print(json.dumps(dict(code=exc.code, message=str(exc)), ensure_ascii=False), file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error, EOFError, paramiko.SSHException):
        print(json.dumps(dict(code='CLAB_TRANSFER_STORAGE', message='登録 store・配置 root の存在、権限、容量、同時更新を確認してください。'), ensure_ascii=False), file=sys.stderr)
        return 2


def bind_runtime(args, *, check=lambda: None, actor='cli', session=None, session_record=None):
    from pathlib import Path
    import re
    from .project import Project, fail
    from .lab_runtime_bindings import prepare, publish, REQUEST_FIELDS
    if (any(getattr(args,k,False) for k in ('inspect_runtime','inspect_start','inspect_incomplete','unlock_incomplete','reconcile_completed'))
            or not getattr(args,'transfer_id',None) or getattr(args,'confirm_runtime_binding',False) is not True
            or not isinstance(getattr(args,'runtime_identity_sha256',None),str)
            or not re.fullmatch('[a-f0-9]{64}', args.runtime_identity_sha256)):
        fail('稼働 binding は元の transfer ID、照会済み identity hash、明示確認を指定し、転送・照会・復旧とは別に実施してください。', 'CLAB_TRANSFER_INVALID')
    value={k:getattr(args,k) for k in REQUEST_FIELDS}
    value['store']=str(Path(value['store']).absolute())
    project=Project(args.directory)
    draft=prepare(project,value,check=check,session=session,session_record=session_record)
    expected=getattr(args,'_expected_inventory_revision',None)
    if expected is not None and draft['record']['inventory_revision']!=expected:
        fail('受付後に公開台帳が変更されています。稼働先を再確認してください。','PROJECT_LAB_RUNTIME_UNCONFIRMED')
    if draft['record']['runtime_identity_sha256'] != args.runtime_identity_sha256:
        fail('確認した稼働 identity が変わりました。再照会し、実行先を確認してください。','PROJECT_LAB_RUNTIME_UNCONFIRMED')
    result=publish(project,draft,acknowledge=True,actor=actor,check=check,session=session,session_record=session_record)
    return dict(result,phase='RUNTIME_BOUND',context=draft['record']['observation']['context'],
                device_endpoints=draft['record']['device_endpoints'],runtime_identity_sha256=args.runtime_identity_sha256)


def add_parser(commands):
    p = commands.add_parser('transfer', help='Generate and place a verified Lab bundle on a registered local or SSH server; lifecycle requires explicit confirmation')
    p.add_argument('--directory', required=True, help='Source Lab Project directory')
    p.add_argument('--store', default='.alred/clab-servers.sqlite3')
    p.add_argument('--server-id', required=True)
    p.add_argument('--server-revision', required=True, type=int)
    p.add_argument('--workspace-id', default='main')
    p.add_argument('--lab-id', required=True)
    p.add_argument('--generation-id', required=True)
    p.add_argument('--instance-id', default='default')
    p.add_argument('--prepare-execution',action='store_true',help='Also prepare an independent execution copy; does not deploy or overwrite changed runs')
    p.add_argument('--reconcile-completed',action='store_true',help='Verify an existing completed transfer and release only its remaining lock; never upload or retry')
    p.add_argument('--runtime-action',choices=['start','stop','destroy'],help='Explicitly operate a checked execution copy with --runtime-confirmation and --reason')
    from .lab_start_resources import CPU_RATIOS
    p.add_argument('--cpu-overcommit', choices=CPU_RATIOS, help='Allow this CPU ratio for one managed start only, with the matching cpu_overcommit.startup_hash from --inspect-start')
    p.add_argument('--runtime-confirmation',help='startup_hash for start or action_hash for the observed next_action')
    p.add_argument('--inspect-start',action='store_true',help='Read a completed execution copy, fresh environment, fixed Image IDs and existing runtime before approved start (managed kind requires a dedicated server and verified Node Image); never deploy, load, pull or bind')
    p.add_argument('--inspect-runtime',action='store_true',help='Verify a completed execution copy and read fixed Docker runtime identities; never deploy, bind or change device access')
    p.add_argument('--bind-runtime',action='store_true',help='Explicitly publish verified local or SSH runtime binding evidence; never deploy or authenticate devices')
    p.add_argument('--runtime-identity-sha256',help='Exact identity hash from the preceding runtime inspection; required for binding')
    p.add_argument('--confirm-runtime-binding',action='store_true',help='Confirm server, generation, instance and node endpoints for binding publication')
    p.add_argument('--inspect-incomplete',action='store_true',help='Read the incomplete SSH journal, owner and placement hashes; never unlock or upload')
    p.add_argument('--unlock-incomplete',action='store_true',help='Explicitly release only the inspected incomplete SSH transfer lock; preserves partial files')
    p.add_argument('--recovery-snapshot',help='SHA-256 returned by incomplete inspection; changed state refuses unlock')
    p.add_argument('--recovery-id',help='32 hex recovery attempt ID; reuse explicitly to reconcile an interrupted unlock')
    p.add_argument('--confirm-sender-stopped',action='store_true',help='Confirm that every original sender was stopped; no PID/TTL inference')
    p.add_argument('--reason',help='Reason for lifecycle (1-500 characters, destroy also releases the matching binding) or incomplete unlock (1-1000)')
    p.add_argument('--transfer-id', help='32 hex attempt ID; omitted: create a new attempt')
    from .ssh_bastion_cli import add_arguments
    add_arguments(p)
    p.set_defaults(func=run)
