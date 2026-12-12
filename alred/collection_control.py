"""Optional cooperative controls around the existing device collector."""

from dataclasses import replace, fields


def redact_failure(result, secrets):
    if result.ok:
        return result
    changes = {}
    for field in fields(result):
        value = getattr(result, field.name)
        if isinstance(value, str):
            for secret in secrets:
                if secret:
                    value = value.replace(secret, "[REDACTED]")
            changes[field.name] = value
    return replace(result, **changes)


class CollectionStopped(BaseException):
    """Do not let per-host Exception handlers turn cancellation into success."""


class ReservationCollectionStopped(CollectionStopped):
    """Stop all collectors before surfacing the original reservation error."""

    def __init__(self, error):
        super().__init__(str(error))
        self.error = error
        self.code = error.code


class ReservationCheckpoint:
    """Count actual command progress, never polling, as reservation activity."""

    def __init__(self, reservations, capability, delegate=None):
        self.reservations = reservations
        self.capability = capability
        self.delegate = delegate

    def _check(self, *, activity=False):
        from .runtime_locks import LockError
        try:
            self.reservations.check(self.capability, activity=activity)
        except LockError as exc:
            raise ReservationCollectionStopped(exc) from exc

    @property
    def read_timeout_limit(self):
        # Standalone reserved CLI may explicitly wait longer for slow lab shows.
        # A Web/job cancellation delegate retains its existing shorter bound.
        return 300 if self.delegate is None else 120

    def __call__(self):
        if self.delegate:
            self.delegate()
        self._check()

    def event(self, **event):
        self._check(activity=event.get("completed") is True)
        emit(self.delegate, **event)

    def __getattr__(self, name):
        return getattr(self.delegate, name)


class ControlledCollector:
    def __init__(self, collector, checkpoint, secrets=(), host=None):
        self.collector, self.checkpoint = collector, checkpoint
        self.secrets = secrets
        self.host = host

    def run_command(self, command, read_timeout):
        self.checkpoint()
        if read_timeout <= 0:
            raise CollectionStopped("read_timeout_invalid")
        if not command.strip().lower().startswith("show "):
            raise CollectionStopped("read_only_command_rejected")
        console = getattr(self.checkpoint, "console", None)
        if console:
            console(self.host, "command_started", command=command)
        emit(self.checkpoint, host=self.host, state="collecting", command=command)
        result = self.collector.run_command(
            command, min(read_timeout, getattr(self.checkpoint, "read_timeout_limit", 120))
        )
        if console:
            console(self.host, "command_completed", command=command, response=result.output,
                    status="SUCCESS" if result.ok else "FAILED", transport=result.transport)
        emit(self.checkpoint, host=self.host, state="collecting", completed=True)
        self.checkpoint()
        return redact_failure(result, self.secrets)

    def close(self):
        return self.collector.close()

    def __getattr__(self, name):
        return getattr(self.collector, name)


def emit(checkpoint, **event):
    callback = getattr(checkpoint, "event", None)
    if callback:
        callback(**event)
