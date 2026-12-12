"""Optional site acceptance adapter."""
from ..acceptance_extension import load_private, unavailable

if not load_private(__name__):
    from contextlib import contextmanager
    def selected(path, project, fabric, candidate):
        if path is not None:
            unavailable()
    def collection_reference(path, payload):
        if path is not None:
            unavailable()
    @contextmanager
    def runner(reference, *args, **kwargs):
        if reference is not None:
            unavailable()
        yield None
    @contextmanager
    def operation_runner(reference, *args, **kwargs):
        if reference is not None:
            unavailable()
        yield None

    observation_scope = unavailable
