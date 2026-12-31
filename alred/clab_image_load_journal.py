"""Durable image-load intent and observations; contains no load executor."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat

from .clab_image_archive import matches_id
from .clab_servers import ServerError
from .clab_image_load_plan import encoded, stamp, capacity_record
from .clab_environment import repository, ProbeError, TAG
from .runtime_locks import LockRoot, Lease
from .webui.config import read_private, WebUIError

ATTEMPT = re.compile('[a-f0-9]{32}')
OBSERVATION = re.compile(r'observation-([0-9]{6})\.json')
MAX_RECORD = 64*1024


def fail(message,code='CLAB_IMAGE_LOAD_JOURNAL'):
    raise ServerError(message,code)


def private(path):
    if path.resolve()!=path:
        fail('Image journal に symlink を使用できません。')
    info=path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_mode&0o077 or hasattr(os,'getuid') and info.st_uid!=os.getuid():
        fail('Image journal は所有者限定 directory にしてください。')


def digest(value): return hashlib.sha256(encoded(value)).hexdigest()


def daemon_resource(daemon):
    if not isinstance(daemon,str) or not 1<=len(daemon)<=512 or any(ord(c)<33 for c in daemon):
        fail('固定された Docker daemon ID が必要です。')
    return 'docker:'+hashlib.sha256(daemon.encode()).hexdigest()


def read(path):
    def unique(pairs):
        result={}
        for key,value in pairs:
            if key in result: fail('Image journal の JSON key が重複しています。')
            result[key]=value
        return result
    try: return json.loads(read_private(path,maximum=MAX_RECORD,single_link=True),object_pairs_hook=unique)
    except (OSError,ValueError,UnicodeError,RecursionError,WebUIError) as exc:
        raise ServerError('Image journal の形式を確認できません。','CLAB_IMAGE_LOAD_JOURNAL') from exc


def text(value,maximum):
    return isinstance(value,str) and 1<=len(value.strip())<=maximum and not any(ord(c)<32 for c in value)


def ssh_descriptor(value):
    fields = {'schema_version','route_id','route_revision','profile_id','profile_revision',
              'definition_sha256','known_hosts_sha256','project','origin','purpose'}
    if (not isinstance(value,dict) or set(value) not in (fields,fields|{'source_path','source_sha256'})
            or type(value.get('schema_version')) is not int or value['schema_version']!=1
            or value.get('purpose')!='server' or value.get('origin') not in {'cli','web'}
            or any(not isinstance(value.get(k),str) or not re.fullmatch('[a-f0-9]{64}',value[k])
                   for k in ('definition_sha256','known_hosts_sha256'))
            or not isinstance(value.get('project'),str) or not re.fullmatch('[a-f0-9]{32}',value['project'])
            or any(not text(value.get(k),128) or not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]{0,127}',value[k])
                   for k in ('route_id','profile_id'))
            or any(type(value.get(k)) is not int or value[k]<1 for k in ('route_revision','profile_revision'))):
        fail('固定した server 用途の SSH descriptor が不正です。')
    if 'source_path' in value:
        from .clab_servers import _path
        if not _path(value['source_path']) or not isinstance(value['source_sha256'],str) or not re.fullmatch('[a-f0-9]{64}',value['source_sha256']):
            fail('SSH 定義の固定 path／全 hash が不正です。')
    return deepcopy(value)


def validated_plan(plan,confirmation):
    """Validate all untrusted plan pins before adapters create storage or connect."""
    if (not isinstance(plan,dict) or set(plan)!={'schema_version','phase','state','runtime_ready',
            'execution_authorized','load_required','blockers','server','artifact','existing_image_id','estimate','confirmation'}
            or type(plan.get('schema_version')) is not int or plan['schema_version']!=1 or plan.get('phase')!='IMAGE_LOAD_PLAN'
            or plan.get('state') not in {'READY','ALREADY_PRESENT'} or plan.get('runtime_ready') is not False
            or plan.get('execution_authorized') is not False or type(plan.get('load_required')) is not bool
            or plan['load_required']!=(plan['state']=='READY') or plan.get('blockers')!=[]
            or not isinstance(confirmation,str) or not isinstance(plan.get('confirmation'),str)):
        fail('固定された導入計画と確認 hash が必要です。')
    fixed_plan=deepcopy(plan)
    signed={k:v for k,v in fixed_plan.items() if k!='confirmation'}
    if not hmac.compare_digest(digest(signed),confirmation) or not hmac.compare_digest(plan['confirmation'],confirmation):
        fail('Image 導入計画の確認 hash が一致しません。','CLAB_IMAGE_LOAD_CHANGED')
    # Validate the exact pins before any filesystem write.
    server=plan['server'];artifact=plan['artifact']
    if (not isinstance(server,dict) or set(server)!={'id','revision','daemon_id','docker_endpoint','probe_completed_at','probe_sha256'}
            or not isinstance(artifact,dict) or ('manifest_digest' in artifact and (not isinstance(artifact['manifest_digest'], str)
                or not re.fullmatch('sha256:[a-f0-9]{64}', artifact['manifest_digest'])))
            or set(artifact) - {'manifest_digest'} !={'archive_sha256','archive_bytes','reference','canonical_reference','image_id','platform'}
            or not isinstance(artifact.get('archive_sha256'),str) or not re.fullmatch('[a-f0-9]{64}',artifact['archive_sha256'])
            or not isinstance(artifact.get('image_id'),str) or not re.fullmatch('sha256:[a-f0-9]{64}',artifact['image_id'])):
        fail('導入計画の server／archive／Image ID を確認してください。')
    daemon_resource(server['daemon_id'])
    if (not text(server['id'],64) or not re.fullmatch('[a-z0-9][a-z0-9_-]{0,63}',server['id'])
            or type(server['revision']) is not int or server['revision']<1
            or not text(server['docker_endpoint'],4096) or not re.fullmatch(r'unix:///[A-Za-z0-9_./-]+',server['docker_endpoint'])
            or '..' in server['docker_endpoint'].removeprefix('unix://').split('/')
            or not text(server['probe_sha256'],64) or not re.fullmatch('[a-f0-9]{64}',server['probe_sha256'])
            or type(artifact['archive_bytes']) is not int or not 0<artifact['archive_bytes']<=1024**4
            or not text(artifact['reference'],1024) or not text(artifact['canonical_reference'],1024)
            or not text(artifact['platform'],128) or not re.fullmatch('linux/[a-z0-9_]{1,32}(/[A-Za-z0-9_.-]{1,32})?',artifact['platform'])):
        fail('導入計画の固定 server／revision／容量／platform が不正です。')
    stamp(server['probe_completed_at'])
    try:
        source_repo,tag=artifact['reference'].rsplit(':',1)
        if not TAG.fullmatch(tag) or artifact['canonical_reference']!=repository(source_repo)+':'+tag:
            fail('導入計画の正規化 TAG が一致しません。')
    except (ValueError,ProbeError) as exc:
        raise ServerError('導入計画の TAG が不正です。','CLAB_IMAGE_LOAD_JOURNAL') from exc
    if plan['state']=='ALREADY_PRESENT':
        if not matches_id(artifact, plan['existing_image_id']) or plan['estimate'] is not None:
            fail('導入不要の計画と現在の Image ID が一致しません。')
    else:
        estimate=plan['estimate']
        if (plan['existing_image_id'] is not None or not isinstance(estimate,dict)
                or set(estimate)!={'staging_bytes','docker_bytes','content_multiplier','filesystem_relation','upper_bound_guaranteed','capacity'}
                or estimate['staging_bytes']!=artifact['archive_bytes'] or type(estimate['staging_bytes']) is not int
                or type(estimate['docker_bytes']) is not int or estimate['docker_bytes']<=0
                or type(estimate['content_multiplier']) is not int or not 1<=estimate['content_multiplier']<=10
                or estimate['filesystem_relation'] not in {'same','different','unknown'} or estimate['upper_bound_guaranteed'] is not False
                or not isinstance(estimate['capacity'],dict) or set(estimate['capacity'])!={'staging','docker'}):
            fail('導入計画の容量見積りを確認できません。')
        for role in ('staging','docker'):
            additional=estimate[role+'_bytes'] if estimate['filesystem_relation']=='different' else estimate['staging_bytes']+estimate['docker_bytes']
            if capacity_record(estimate['capacity'][role],additional)['status'] not in {'ok','warning'}:
                fail('導入計画の保護容量を確保できません。','CLAB_IMAGE_LOAD_CAPACITY')
    return fixed_plan


class ImageLoadJournal:
    """All storage is private and immutable. Every observer is caller authorized."""
    def __init__(self,folder,request):
        self.folder=folder
        self.request=request
        self.request_sha256=digest(request)
        self.resource=daemon_resource(request['plan']['server']['daemon_id'])

    @classmethod
    def begin(cls,root,attempt,plan,*,confirmation,actor,reason,acknowledge,
              revalidate,check=lambda:None,now=lambda:datetime.now(timezone.utc),context=None):
        if (not isinstance(attempt,str) or not ATTEMPT.fullmatch(attempt) or acknowledge is not True
                or not text(actor,256) or not text(reason,1000) or not callable(revalidate)
                or not isinstance(plan,dict) or set(plan)!={'schema_version','phase','state','runtime_ready',
                    'execution_authorized','load_required','blockers','server','artifact','existing_image_id','estimate','confirmation'}
                or type(plan.get('schema_version')) is not int or plan['schema_version']!=1 or plan.get('phase')!='IMAGE_LOAD_PLAN'
                or plan.get('state') not in {'READY','ALREADY_PRESENT'}
                or plan.get('runtime_ready') is not False or plan.get('execution_authorized') is not False
                or type(plan.get('load_required')) is not bool
                or plan['load_required']!=(plan['state']=='READY') or plan.get('blockers')!=[]
                or not isinstance(confirmation,str) or not isinstance(plan.get('confirmation'),str)):
            fail('固定された導入計画・確認 hash・実施者・理由・明示確認が必要です。')
        if context is not None:
            from .clab_servers import _path
            if (not isinstance(context,dict) or set(context) not in ({'project_id','artifact_id','artifact_revision','source_sha256','destinations'}, {'project_id','artifact_id','artifact_revision','source_sha256','destinations','ssh_server'})
                    or any(not isinstance(context.get(k),str) or not re.fullmatch('[a-f0-9]{'+str(n)+'}',context[k])
                        for k,n in [('project_id',32),('artifact_id',64),('source_sha256',64)])
                    or type(context.get('artifact_revision')) is not int or context['artifact_revision']<1
                    or not isinstance(context.get('destinations'),dict) or set(context['destinations'])!={'staging','docker'}
                    or any(not _path(v) for v in context['destinations'].values())):
                fail('Image 導入の Project／archive／登録 hash／配置先 context が不正です。')
            if "ssh_server" in context:
                ssh_descriptor(context["ssh_server"])
            context=deepcopy(context)
        fixed_plan=validated_plan(plan,confirmation)
        root=Path(root).absolute();private(root)
        check();revalidate();check()
        if plan!=fixed_plan: fail('確認中に Image 導入計画が変更されています。','CLAB_IMAGE_LOAD_CHANGED')
        timestamp=now()
        if not isinstance(timestamp,datetime) or timestamp.tzinfo is None: fail('journal の時刻には timezone が必要です。')
        proposed=dict(schema_version=1,attempt_id=attempt,actor=actor,reason=reason,plan=fixed_plan,accepted_at=timestamp.isoformat())
        if context is not None: proposed['context']=context
        if len(encoded(proposed))>MAX_RECORD: fail('Image 導入計画の journal 上限は 64 KiB です。')
        folder=root/attempt
        with LockRoot(root).guard():
            if folder.exists() or folder.is_symlink():
                private(folder)
                if not (folder/'request.json').is_file(): fail('未完了の journal 作成があります。自動再作成しません。')
                existing=read(folder/'request.json')
                # A repeated reception preserves its original time and all pins.
                if not isinstance(existing,dict) or {k:v for k,v in existing.items() if k!='accepted_at'}!={k:v for k,v in proposed.items() if k!='accepted_at'}:
                    fail('同じ Image attempt の要求が変更されています。','CLAB_IMAGE_LOAD_CHANGED')
                return cls(folder,existing)
            os.mkdir(folder,0o700)
            result=cls(folder,proposed)
            result._write('request.json',proposed)
            fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try: os.fsync(fd)
            finally: os.close(fd)
            return result

    def _write(self,name,value):
        raw=encoded(value)
        if len(raw)>MAX_RECORD: fail('Image journal の記録上限です。')
        fd=os.open(self.folder/name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        try:
            with os.fdopen(fd,'wb',closefd=False) as output:
                output.write(raw);output.flush();os.fsync(fd)
        finally: os.close(fd)
        fd=os.open(self.folder,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try: os.fsync(fd)
        finally: os.close(fd)

    def _records(self):
        private(self.folder)
        if digest(self.request)!=self.request_sha256: fail('固定 request が変更されています。','CLAB_IMAGE_LOAD_CHANGED')
        if read(self.folder/'request.json')!=self.request: fail('Image journal の固定 request が変更されています。','CLAB_IMAGE_LOAD_CHANGED')
        names={p.name for p in self.folder.iterdir()}
        allowed={'request.json','intent.json','reply.json','guard'}
        if any(n not in allowed and not OBSERVATION.fullmatch(n) for n in names):
            fail('Image journal に未知の記録があります。')
        values={name:read(self.folder/name) for name in sorted(names) if name!='guard'}
        for name,value in values.items():
            if name=='request.json': continue
            if not isinstance(value,dict) or value.get('request_sha256')!=self.request_sha256 or type(value.get('schema_version')) is not int or value['schema_version']!=1:
                fail('Image journal の記録が別 request に属しています。')
            if name=='intent.json':
                if set(value)!={'schema_version','request_sha256','phase','daemon_resource'} or value['phase']!='LOAD_INTENT' or value['daemon_resource']!=self.resource:
                    fail('Image journal の load intent が不正です。')
            elif name=='reply.json':
                if (set(value)!={'schema_version','request_sha256','phase','returncode'} or value['phase']!='LOAD_REPLY'
                        or value['returncode'] is not None and (type(value['returncode']) is not int or not -255<=value['returncode']<=255)):
                    fail('Image journal の load 応答が不正です。')
            else:
                match=OBSERVATION.fullmatch(name)
                if (not match or set(value)!={'schema_version','request_sha256','phase','sequence','observed_at','daemon_id','reference','image_id','platform','matches'}
                        or value['phase']!='IMAGE_OBSERVATION' or type(value['sequence']) is not int or value['sequence']!=int(match[1])
                        or type(value['matches']) is not bool or not text(value['observed_at'],128)
                        or not text(value['daemon_id'],512) or not text(value['reference'],1024) or not text(value['platform'],128)
                        or value['image_id'] is not None and (not isinstance(value['image_id'],str) or not re.fullmatch('sha256:[a-f0-9]{64}',value['image_id']))):
                    fail('Image journal の観測記録が不正です。')
                stamp(value['observed_at'])
                expected=self.request['plan']
                actual=(value['daemon_id']==expected['server']['daemon_id'] and value['reference']==expected['artifact']['canonical_reference']
                        and matches_id(expected['artifact'], value['image_id']) and value['platform']==expected['artifact']['platform'])
                if value['matches']!=actual: fail('Image journal の観測判定が固定内容と一致しません。')
        if 'reply.json' in values and 'intent.json' not in values: fail('load intent がない応答記録です。')
        observations=[n for n in values if OBSERVATION.fullmatch(n)]
        if observations!=[f'observation-{i:06d}.json' for i in range(1,len(observations)+1)] or len(observations)>1000:
            fail('Image journal の観測系列が欠損または上限超過です。')
        return values

    def snapshot(self):
        with LockRoot(self.folder).guard():
            records=self._records()
            state='STATE_UNKNOWN' if 'intent.json' in records else 'ACCEPTED'
            if 'reply.json' in records:
                code=records['reply.json']['returncode']
                state='AWAITING_VERIFICATION' if code==0 else 'STATE_UNKNOWN' if code is None else 'LOAD_FAILED'
            observations=[v for n,v in records.items() if OBSERVATION.fullmatch(n)]
            if observations: state='IMAGE_PRESENT_VERIFIED' if observations[-1]['matches'] else 'VERIFICATION_MISMATCH'
            return dict(schema_version=1,attempt_id=self.request['attempt_id'],request_sha256=self.request_sha256,
                        state=state,runtime_ready=False,execution_authorized=False,request=deepcopy(self.request),
                        intent=records.get('intent.json'),reply=records.get('reply.json'),observations=observations)

    def record_intent(self,lease,*,revalidate,check=lambda:None):
        if not callable(revalidate): fail('導入直前の再認可処理が必要です。')
        check();revalidate();check()
        if not isinstance(lease,Lease) or self.resource not in lease.held:
            fail('同一 Docker daemon の image-load 排他が必要です。')
        with lease.root.guard():
            held=lease.held[self.resource]
            if held['document'].get('operation')!='image-load' or lease.root.read(lease.root.path(self.resource))!=held:
                fail('daemon の image-load lock が失効・置換されています。')
            with LockRoot(self.folder).guard():
                records=self._records()
                if 'intent.json' in records or any(OBSERVATION.fullmatch(n) for n in records):
                    fail('この Image attempt は実行・照会済みです。load を再送しません。','CLAB_IMAGE_LOAD_REPLAY')
                if self.request['plan']['load_required'] is not True: fail('導入不要の計画で load を実行できません。')
                value=dict(schema_version=1,request_sha256=self.request_sha256,phase='LOAD_INTENT',daemon_resource=self.resource)
                self._write('intent.json',value)
                return deepcopy(value)

    def record_reply(self,returncode,*,check=lambda:None):
        if returncode is not None and (type(returncode) is not int or not -255<=returncode<=255):
            fail('load 応答は整数の exit code または不明だけを保存してください。')
        check()
        with LockRoot(self.folder).guard():
            records=self._records()
            if 'intent.json' not in records: fail('送信前 intent がない load 応答は保存できません。')
            value=dict(schema_version=1,request_sha256=self.request_sha256,phase='LOAD_REPLY',returncode=returncode)
            if 'reply.json' in records:
                if records['reply.json']!=value: fail('以前の load 応答を変更できません。','CLAB_IMAGE_LOAD_CHANGED')
                return deepcopy(value)
            self._write('reply.json',value)
            return deepcopy(value)

    def record_observation(self,*,daemon_id,reference,image_id,platform,revalidate,check=lambda:None,
                           now=lambda:datetime.now(timezone.utc)):
        if (not callable(revalidate) or not text(reference,1024) or not text(platform,128)
                or image_id is not None and (not isinstance(image_id,str) or not re.fullmatch('sha256:[a-f0-9]{64}',image_id))):
            fail('固定 TAG の read-only 観測と再認可処理が必要です。')
        daemon_resource(daemon_id)
        check();revalidate();check()
        timestamp=now()
        if not isinstance(timestamp,datetime) or timestamp.tzinfo is None: fail('観測時刻には timezone が必要です。')
        with LockRoot(self.folder).guard():
            records=self._records()
            if self.request['plan']['load_required'] and 'intent.json' not in records:
                fail('load intent がない導入 attempt の検証はできません。')
            count=sum(bool(OBSERVATION.fullmatch(n)) for n in records)
            if count>=1000: fail('Image attempt の観測上限です。新しい管理照会として確認してください。')
            artifact=self.request['plan']['artifact'];server=self.request['plan']['server']
            matches=(daemon_id==server['daemon_id'] and reference==artifact['canonical_reference']
                     and matches_id(artifact, image_id) and platform==artifact['platform'])
            value=dict(schema_version=1,request_sha256=self.request_sha256,phase='IMAGE_OBSERVATION',
                       sequence=count+1,observed_at=timestamp.isoformat(),daemon_id=daemon_id,
                       reference=reference,image_id=image_id,platform=platform,matches=matches)
            self._write(f'observation-{count+1:06d}.json',value)
            return deepcopy(value)
