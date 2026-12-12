"""Optional site acceptance adapter."""
from .acceptance_extension import load_private, unavailable

if not load_private(__name__):

    RECORD = "lab-stage/rollback-clock-observations.json"
