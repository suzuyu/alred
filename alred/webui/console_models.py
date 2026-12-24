"""Read-only console events preserve command identity and byte replay cursors."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Reply(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


JobState = Literal['queued', 'running', 'cancel_requested', 'succeeded', 'failed', 'cancelled', 'unknown']


class HostCollectionProgress(Reply):
    fabric_ids: list[str] = Field(default_factory=list)
    state: Literal['pending', 'connecting', 'ready', 'collecting', 'succeeded', 'failed']
    command: str | None = Field(default=None, max_length=256)
    commands_completed: int = Field(ge=0)
    commands_total: int | None = Field(default=None, ge=0)


class ArchiveProgress(Reply):
    stage: Literal['packing', 'verifying']
    files_done: int = Field(ge=0)
    files_total: int = Field(ge=0)
    bytes_done: int = Field(ge=0)
    bytes_total: int = Field(ge=0)


class CollectionProgressReply(Reply):
    phase: Literal['connecting', 'collecting', 'analyzing', 'archiving', 'publishing']
    updated_at: float
    hosts: dict[str, HostCollectionProgress]
    archive: ArchiveProgress | None = None


class ConsoleEvent(Reply):
    # Version 1 records created before prompt projection omit these fields.
    prompt: str | None = None
    prompt_after: str | None = None
    synthetic_prompt: Literal[True] | None = None
    version: Literal[1]
    job_id: str
    sequence: int = Field(ge=1)
    recorded_at: float
    host: str
    type: Literal['command_started', 'command_completed', 'save_started', 'save_completed']
    command: str
    response: str
    status: str | None
    command_index: int | None
    command_total: int | None
    transport: str | None
    truncated: bool


class ConsolePageReply(Reply):
    items: list[ConsoleEvent]
    next_offset: int = Field(ge=0)
    available: bool
    caught_up: bool
    state: JobState
    progress: CollectionProgressReply | None


class JobCancelReply(Reply):
    id: str
    state: JobState


class TemporaryPurgeReply(Reply):
    id: str
    deleted: bool


class ViewerAccessReply(Reply):
    can_download: bool


SSE_RESPONSES = {
    200: {
        'description': '認可を再検証する SSE。接続更新は機器操作を再実行しません。',
        'content': {'text/event-stream': {'schema': {'type': 'string'}}},
    },
}


def event_contract(event, response_model, *, pattern, description):
    """Describe frames without substituting a JSON response for the SSE transport."""
    events = {
        event: {'$ref': '#/components/schemas/' + response_model},
        'stream-error': {
            'type': 'object',
            'properties': {'code': {'type': 'string'}, 'message': {'type': 'string'}},
            'required': ['code', 'message'],
            'additionalProperties': False,
        },
    }
    events.update({
            'complete': {
                'type': 'object',
                'properties': {'state': {'type': 'string', 'enum': ['succeeded', 'failed', 'cancelled', 'unknown']}},
                'required': ['state'],
                'additionalProperties': False,
            },
    })
    if event == 'console':
        events.update({'renew': {
                'type': 'object',
                'properties': {'reason': {'const': 'transport_rotation'}},
                'required': ['reason'],
                'additionalProperties': False,
            }})
    return {
        'x-alred-events': events,
        'parameters': [{
            'name': 'Last-Event-ID', 'in': 'header', 'required': False,
            'schema': {'type': 'string', 'pattern': pattern},
            'description': description,
        }],
    }


JOB_EVENT_OPENAPI = event_contract(
    'job', 'JobReply', pattern=r'^(?:[a-f0-9]{64})?$',
    description='再接続カーソル。状態 snapshot の SHA-256。',
)
CONSOLE_EVENT_OPENAPI = event_contract(
    'console', 'ConsolePageReply', pattern=r'^[0-9]{1,12}$',
    description='再接続カーソル。記録済み journal の byte offset。query offset より優先し、行境界を検証。',
)
