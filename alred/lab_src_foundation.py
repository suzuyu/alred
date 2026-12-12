"""Optional site acceptance adapter."""
from .acceptance_extension import load_private, unavailable

if not load_private(__name__):
    from .acceptance_extension import require_ordinary
    PIN = "lab-stage/ds07-src-before.json"
    ARTIFACT = "ds07_src_foundation"
    def requires_stage_assessment(workspace):
        require_ordinary(workspace.operation_root)
        return False
    def assess_attempt(work, plan, attempt, *, verify, lock):
        require_ordinary(work.operation_root)
        if ARTIFACT in plan.get("artifacts", {}).get("approval_artifacts", {}):
            unavailable()
        return None
    def current_proof(work):
        require_ordinary(work.operation_root)
        return None

    RULES = frozenset()
    publish_observation = seal_enrollment = unavailable
