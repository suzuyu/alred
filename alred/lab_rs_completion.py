"""Optional site acceptance adapter."""
from .acceptance_extension import load_private, unavailable

if not load_private(__name__):
    PIN = "lab-stage/rs-before.json"
    RULE = None
    write_once = review = outage_records = validate_closure_proof = execution_approval = unavailable
    def require_closure_evidence(root, evidence):
        from .acceptance_extension import require_ordinary
        from .after_health_review import read
        require_ordinary(root, read(root, "plan/execution-plan.json"))
        if evidence is not None:
            unavailable()
    def observation_proof(work, plan, snapshot, path, health, *, retained=None):
        from .acceptance_extension import require_ordinary
        require_ordinary(work.operation_root, plan)
        if retained is not None or "ds05a_rs_before" in plan.get("artifacts", {}).get("approval_artifacts", {}):
            unavailable()
        return None

    def retained_after_proof(work, record):
        require_closure_evidence(work.operation_root, record.get("ds07_src_foundation") or record.get("ds05a_planned_rs"))
        return None
