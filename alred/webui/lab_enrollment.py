"""Detect historical acceptance profiles before creating a normal plan."""
from ..acceptance_extension import load_private

if not load_private(__name__):
    def eligible(fabric):
        return True

    def validate(content, project, fabric, candidate, change_id):
        from .collection_exports import failure
        failure("この工程定義を検証するラボ受入拡張が必要です。", 409)
