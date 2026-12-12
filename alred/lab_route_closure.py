"""Optional site acceptance adapter."""
from .acceptance_extension import load_private, unavailable

if not load_private(__name__):

    from .acceptance_extension import require_ordinary

    def after_proof(work):
        require_ordinary(work.operation_root)
        return None

    def web_trial(root, plan):
        require_ordinary(root, plan)
        return False
