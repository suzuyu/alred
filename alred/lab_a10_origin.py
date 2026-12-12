"""Optional site acceptance adapter."""
from .acceptance_extension import load_private, unavailable

if not load_private(__name__):
    def enabled(work, resolved):
        return False
    def evidence(candidate, snapshot, path, bundles):
        return {}
