"""Deterministic runtime namespace for registered Project/workspace instances."""
import hashlib
import json


def runtime_name(project_id, workspace_id, lab_id, instance_id):
    values=[project_id,workspace_id,lab_id,instance_id]
    return 'alred-'+hashlib.sha256(json.dumps(values,separators=(',',':')).encode()).hexdigest()[:24]
