"""Optional site acceptance adapter."""
from .acceptance_extension import load_private, unavailable

if not load_private(__name__):
    RESIDUAL_WORKS = ()
    def enabled(change_id, resolved, phase):
        return False
