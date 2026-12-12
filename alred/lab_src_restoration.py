"""Optional site acceptance adapter."""
from .acceptance_extension import load_private, unavailable

if not load_private(__name__):

    RECEIPT = "lab-stage/src-abort-restoration.json"
    RETURN_REVIEW = "lab-stage/src-abort-return-review.json"
    validate_return_review = unavailable
