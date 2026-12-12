"""Bounded process-local normalized-resource cache, never raw Config storage."""

from collections import OrderedDict
from copy import deepcopy
import hashlib
import json
from threading import Lock

MAX_ENTRIES = 2048
MAX_BYTES = 16 * 1024**2
_entries = OrderedDict()
_bytes = 0
_lock = Lock()


def parse(text, platform, version, parser):
    global _bytes
    key = (version, platform, hashlib.sha256(text.encode()).hexdigest())
    with _lock:
        found = _entries.get(key)
        if found is not None:
            _entries.move_to_end(key)
    if found is not None:
        return deepcopy(found[0])
    value = parser(text, platform)
    size = len(json.dumps(value, ensure_ascii=False).encode())
    if size <= MAX_BYTES:
        with _lock:
            previous = _entries.pop(key, None)
            if previous:
                _bytes -= previous[1]
            _entries[key] = (deepcopy(value), size)
            _bytes += size
            while len(_entries) > MAX_ENTRIES or _bytes > MAX_BYTES:
                _, (_, removed) = _entries.popitem(last=False)
                _bytes -= removed
    return value
