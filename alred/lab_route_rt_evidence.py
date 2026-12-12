"""Optional site acceptance adapter."""
from .acceptance_extension import load_private, unavailable

if not load_private(__name__):
    HOSTS = IDS = ()
    def enabled(change_id, resolved):
        return False
    def artifact_id(path, cmd):
        return None

    RULE = None
    table_summary = missing_family = commands = unavailable
