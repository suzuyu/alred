"""Optional site acceptance adapter."""
from .acceptance_extension import load_private, unavailable

if not load_private(__name__):
    from .health.convergence import Policy
    from .acceptance_extension import require_ordinary
    APPROVAL = "lab-stage/route-restoration-window.json"
    def window(workspace, condition, profiles, *, started_at=None):
        require_ordinary(workspace.operation_root)
        return condition, Policy(**profiles["effective"]["spec"]["convergence"])
