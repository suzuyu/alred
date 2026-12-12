"""Site-specific policy predicates never grant exceptions in the public build."""
from .acceptance_extension import load_private

if not load_private(__name__):
    def measured_interface(check):
        return False

    def fixture_operation(change_id):
        return False

    def permits_fixture_rollback(change_id, hashes, commands):
        return False

    def extend_collection(collect_args, workspace, resolved_profiles, phase):
        return None

    def validate_plan_pins(workspace, paths, artifacts):
        from .acceptance_extension import private_pins, stage_present
        from .approval import ApprovalError

        if private_pins(paths) or (workspace is not None and stage_present(workspace.operation_root)):
            raise ApprovalError("この計画の固定証跡には非公開のラボ受入拡張が必要です。")

    def review_restoration(workspace, load, data, *, blocking, unresolved, saved, lab_evidence, scoped_evidence, scoped_health_hash):
        from .acceptance_extension import require_ordinary, unavailable

        require_ordinary(workspace.operation_root, data["plan"])
        if lab_evidence is not None or scoped_evidence is not None:
            unavailable()
