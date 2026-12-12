"""Private worker-only secret handling. The collector itself remains shared."""
from contextlib import contextmanager
import logging
import os
import resource


@contextmanager
def secret_execution(credentials):
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    previous_umask = os.umask(0o077)
    values = [v for k, v in (credentials or {}).items() if k != 'username' and v]
    previous = logging.getLogRecordFactory()
    def redact(text):
        for value in values:
            text = text.replace(value, '[REDACTED]')
        return text
    def factory(*args, **kwargs):
        record = previous(*args, **kwargs)
        record.msg, record.args = redact(record.getMessage()), ()
        if record.exc_info:
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
        return record
    logging.setLogRecordFactory(factory)
    try:
        yield
    finally:
        logging.setLogRecordFactory(previous)
        os.umask(previous_umask)
        values.clear()
        if credentials:
            credentials.clear()
