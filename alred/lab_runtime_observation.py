"""Verify transferred inputs before and after a bounded runtime observation."""
from .lab_bundle_transfer import invalid
from .project import load_text
from .lab_runtime_probe import inspect,LocalRuntimeRunner,SSHRuntimeRunner


def context(server,request,document,directory):
    entry=next(v for v in document['files'] if v['path']=='topology.clab.yaml')
    return dict(project_id=request['project_id'],workspace_id=request['workspace_id'],lab_id=request['lab_id'],
                instance_id=request['instance_id'],generation_id=request['generation_id'],transfer_id=request['transfer_id'],
                server_id=server['id'],server_revision=server['revision'],execution_directory=str(directory),
                topology_sha256=entry['sha256'],bundle_sha256=request['sha256'],docker_endpoint=server['docker_endpoint'])


def observe(server,request,bundle,directory,*,verify,revalidate,check,session=None,runner=None):
    verify();revalidate();check()
    document=bundle['manifest']
    if document.get('execution_directory')!=str(directory) or not document.get('runtime_name'):
        invalid('元の実行用コピーに固定 runtime 名・配置先がありません。')
    topology=load_text((bundle['folder']/'topology.clab.yaml').read_text())
    run=runner or (SSHRuntimeRunner(session,runtime_name=document['runtime_name'],endpoint=server['docker_endpoint'],check=check)
                  if session else LocalRuntimeRunner(runtime_name=document['runtime_name'],endpoint=server['docker_endpoint'],check=check))
    result=inspect(run,topology,context=context(server,request,document,directory),check=check)
    verify();revalidate();check()
    return result
