"""Archive metadata and binary transport have different public contracts."""
from typing import Literal

from pydantic import ConfigDict, Field, JsonValue

from .generation_preview_models import Reply


class ArchiveDownloadReply(Reply):
    # Job-specific metadata is validated by its canonical producer and retained.
    # This common envelope does not redefine those artifact schemas.
    model_config = ConfigDict(extra='allow')
    __pydantic_extra__: dict[str, JsonValue] = Field(init=False)
    filename: str
    size: int = Field(ge=0)
    sha256: str
    content_base64: str


class ReportDownloadInfo(Reply):
    filename: str
    size: int = Field(ge=0)
    size_estimated: Literal[True]
    cli: str
    size_warning: bool


BINARY_RESPONSES = {200: {'content': {'application/octet-stream': {'schema': {'type': 'string', 'format': 'binary'}}}}}
REPORT_RESPONSES = {200: {'content': {media: {'schema': {'type': 'string', 'format': 'binary'}} for media in ('text/csv', 'text/markdown')}}}
ZIP_RESPONSES = {200: {'content': {'application/zip': {'schema': {'type': 'string', 'format': 'binary'}}}}}
