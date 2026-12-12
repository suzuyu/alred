"""Optional site acceptance adapter."""
from .acceptance_extension import load_private, unavailable

if not load_private(__name__):
    from .acceptance_extension import require_ordinary
    class RtTrialCandidate(dict):
        def __init__(self, *args, **kwargs):
            unavailable()
    class A10WithdrawalCandidate(RtTrialCandidate): pass
    class A10TeardownCandidate(A10WithdrawalCandidate): pass
    ORIGINS = {}
    def has_handoff(root):
        require_ordinary(root)
        return False
    def phase_candidate(work, candidate):
        require_ordinary(work.operation_root)
        return candidate
    handoff_path = observed_candidate = validate_scope = unavailable
