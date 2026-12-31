"""Validate immutable completion claims before replay or explicit reconciliation."""
import shlex
from .lab_bundle_transfer import invalid


def completed(value, requested, target, execution, prepare, *, local=False):
    expected=dict(schema_version=1,request=requested,phase='COMPLETED',directory=str(target),
                  runtime_ready=False,execution_prepared=prepare)
    if prepare:
        expected.update(execution_directory=str(execution))
        # Old receipts must still match their original, exact command. Never replay it.
        if isinstance(value, dict) and 'external_cli' in value:
            expected['external_cli']='cd '+shlex.quote(str(execution))+' && containerlab deploy -t topology.clab.yaml'
    if local and prepare:
        if not isinstance(value,dict) or type(value.get('execution_reused')) is not bool:
            invalid('実行用コピーの再利用記録が不正です。')
        expected['execution_reused']=value['execution_reused']
    if (not isinstance(value,dict) or type(value.get('schema_version')) is not int
            or value.get('runtime_ready') is not False or value.get('execution_prepared') is not prepare
            or type(value.get('reused')) is not bool
            or {k:v for k,v in value.items() if k!='reused'}!=expected):
        invalid('転送完了記録と固定要求・配置先が一致しません。')
    expected.pop('external_cli', None)
    return dict(expected,reused=True)
