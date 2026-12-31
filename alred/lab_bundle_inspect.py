"""Reverify a fixed generated bundle in a private temporary extraction, never deploy."""
from contextlib import contextmanager
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import tarfile
import tempfile
import zlib

from .archive_headers import bounded_headers
from .backup_crypto import source, capacity
from .backup_snapshot import private_parents
from .lab_bundle_endpoints import SCRIPT, execution_path
from .project import fail
from .runtime_capacity import DEFAULT

MAX_MANIFEST = 16 * 1024**2
FIXED = {'topology.clab.yaml','hosts.lab.yaml','lab-transform-manifest.yaml','lab-transform-parameters.yaml'}
HASH = re.compile(r'[a-f0-9]{64}')


def unique(pairs):
    result={}
    for key,value in pairs:
        if key in result: invalid('bundle manifest の JSON key が重複しています。')
        result[key]=value
    return result


def invalid(message):
    fail(message,'PROJECT_LAB_BUNDLE_INVALID')


def member_path(name):
    if re.fullmatch(r"\.alred/registry-(?:[0-9]|1[0-5])\.toml",name): return name
    if name in FIXED or name == SCRIPT: return name
    if re.fullmatch(r'startup-config/[A-Za-z0-9][A-Za-z0-9_.-]{0,252}_run\.txt',name): return name
    match = re.fullmatch(r'\.alred/([a-z][a-z0-9-]{0,62})/([a-z][a-z0-9-]{0,62})\.kind\.yaml',name)
    if match and match[1] == match[2]: return name
    invalid('bundle に許可されていない file path があります。')


def manifest(value, project_id, lab_id, generation_id, execution_directory, runtime_name=None):
    fields={'schema_version','project_id','lab_id','generation_id','runtime_ready','files'}
    if (not isinstance(value,dict) or set(value)-fields-{'execution_directory','runtime_name'} or not fields <= value.keys()
            or type(value['schema_version']) is not int or value['schema_version'] != 1
            or value['runtime_ready'] is not False or value['project_id'] != project_id
            or value['lab_id'] != lab_id or value['generation_id'] != generation_id
            or not isinstance(value['files'],list) or not 1 <= len(value['files']) <= 10000):
        invalid('bundle の identity／manifest schema が固定要求と一致しません。')
    if value.get('runtime_name') != runtime_name:
        invalid('bundle の runtime 名が固定要求と一致しません。')
    if runtime_name is not None and (not isinstance(runtime_name,str) or not re.fullmatch(r'alred-[a-f0-9]{24}',runtime_name)):
        invalid('bundle の runtime 名が不正です。')
    bound=value.get('execution_directory')
    if bound is not None:
        execution_path(bound)
        if bound != execution_directory: invalid('bundle の実行 directory と配置予定先が一致しません。')
    entries={}
    for entry in value['files']:
        if not isinstance(entry,dict) or set(entry)-{'path','mode','size','sha256','purpose','source_sha256'} or not {'path','mode','size','sha256','purpose'} <= entry.keys():
            invalid('bundle file manifest の形式が不正です。')
        name=member_path(entry['path']) if isinstance(entry['path'],str) else invalid('bundle path の型が不正です。')
        if (name in entries or type(entry['size']) is not int or entry['size'] < 0
                or type(entry['mode']) is not int or entry['mode'] != (0o700 if name==SCRIPT else 0o600)
                or not isinstance(entry['sha256'],str) or not HASH.fullmatch(entry['sha256'])
                or entry['purpose'] not in {'topology','startup-config','metadata'}):
            invalid('bundle file の重複・mode・hash が不正です。')
        if name.endswith(('.kind.yaml','.toml')) and bound is None:
            invalid('kind の bundle に実行 directory の固定がありません。')
        if 'source_sha256' in entry and (not (name.endswith('.kind.yaml') or name=='topology.clab.yaml' and runtime_name is not None) or not isinstance(entry['source_sha256'],str) or not HASH.fullmatch(entry['source_sha256'])):
            invalid('bundle の再固定元 hash が不正です。')
        entries[name]=entry
    if not FIXED <= entries.keys(): invalid('bundle の必須 file が不足しています。')
    return entries


@contextmanager
def inspected(archive, staging_parent, *, sha256, project_id, lab_id, generation_id,
              execution_directory=None, runtime_name=None, maximum_bytes=16*1024**3, policy=DEFAULT, check=lambda:None):
    if (not isinstance(sha256,str) or not HASH.fullmatch(sha256) or type(maximum_bytes) is not int
            or not 1 <= maximum_bytes <= 1024**4):
        invalid('bundle の期待 hash と展開容量上限を指定してください。')
    if (any(not isinstance(value,str) or not re.fullmatch(r'[a-f0-9]{32}',value) for value in (project_id,generation_id))
            or not isinstance(lab_id,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}',lab_id)):
        invalid('固定した Project／Lab／生成世代 ID を指定してください。')
    execution_path(execution_directory)
    parent=Path(staging_parent).absolute()
    if parent.resolve()!=parent or not parent.is_dir(): invalid('検査 staging は実 directory 配下を指定してください。')
    with tempfile.TemporaryDirectory(prefix='.alred-bundle-check-',dir=parent) as temporary:
        folder=Path(temporary)
        try:
            with source(archive) as (incoming,before):
                digest=hashlib.sha256()
                class Raw:
                    def read(self,count=-1):
                        check()
                        data=incoming.read(count);digest.update(data);return data
                with gzip.GzipFile(fileobj=Raw(),mode='rb') as compressed:
                    class Reader:
                        total=0
                        def read(self,count):
                            check()
                            limit=maximum_bytes+MAX_MANIFEST+10001*2048+65536
                            data=compressed.read(min(count,limit-self.total+1));self.total+=len(data)
                            if self.total>limit: invalid('bundle の展開上限を超えています。')
                            return data
                    reader=Reader();found={};document=None;total=0
                    with tarfile.open(fileobj=reader,mode='r|',tarinfo=bounded_headers(invalid)) as tar:
                        for entry in tar:
                            check()
                            if not entry.isfile(): invalid('bundle に link／特殊 file は使用できません。')
                            if entry.name=='transfer-manifest.json':
                                if document is not None or not 1 <= entry.size <= MAX_MANIFEST or entry.mode!=0o600: invalid('transfer manifest が重複または上限／mode が不正です。')
                                document=json.load(tar.extractfile(entry),object_pairs_hook=unique);continue
                            name=member_path(entry.name)
                            if name in found or len(found)>=10000: invalid('bundle の member が重複または件数上限外です。')
                            total+=entry.size
                            if total>maximum_bytes: invalid('bundle の file 総量が上限を超えています。')
                            capacity(parent,entry.size+2*1024**2,policy)
                            target=folder/name;private_parents(folder,target.parent)
                            descriptor=os.open(target,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
                            content=hashlib.sha256();size=0
                            with os.fdopen(descriptor,'wb') as out,tar.extractfile(entry) as stream:
                                while True:
                                    check();capacity(parent,2*1024**2,policy)
                                    block=stream.read(1024**2)
                                    if not block: break
                                    out.write(block);content.update(block);size+=len(block)
                                out.flush();os.fsync(out.fileno())
                            found[name]=dict(size=size,sha256=content.hexdigest(),mode=entry.mode)
                        if tar.fileobj.buf.strip(b'\0'): invalid('bundle の tar 終端に余分なデータがあります。')
                    while True:
                        tail=reader.read(1024**2)
                        if not tail: break
                        if tail.strip(b'\0'): invalid('bundle の tar 終端に余分なデータがあります。')
                after=os.fstat(incoming.fileno())
                if ((before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(after.st_size,after.st_mtime_ns,after.st_ctime_ns)
                        or digest.hexdigest()!=sha256): invalid('bundle の archive hash／file が固定要求から変更されています。')
                entries=manifest(document,project_id,lab_id,generation_id,execution_directory,runtime_name)
                if entries.keys()!=found.keys(): invalid('bundle の file 集合が manifest と一致しません。')
                for name,entry in entries.items():
                    if any(found[name][key]!=entry[key] for key in ('size','sha256','mode')):
                        invalid('bundle の size／hash／mode が manifest と一致しません。')
                    (folder/name).chmod(entry['mode'])
                if runtime_name is not None:
                    from .project import load_text
                    if load_text((folder/'topology.clab.yaml').read_text()).get('name') != runtime_name:
                        invalid('topology と runtime 名が一致しません。')
                (folder/'transfer-manifest.json').write_text(json.dumps(document,sort_keys=True)+'\n')
                (folder/'transfer-manifest.json').chmod(0o600)
                check()
        except (tarfile.TarError,gzip.BadGzipFile,zlib.error,EOFError,json.JSONDecodeError,UnicodeError,RecursionError) as exc:
            from .project import ProjectError
            raise ProjectError('PROJECT_LAB_BUNDLE_INVALID','bundle が破損または未対応の形式です。') from exc
        yield dict(folder=folder,manifest=document,archive_sha256=sha256,verified_files=True,runtime_ready=False)
