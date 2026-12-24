"""Bounded, credential-free collection status sourced from actual collector events."""
import json
from pathlib import Path
import threading
import time

from .config import atomic_private, private_directory, read_private, WebUIError
from ..collection_control import CollectionStopped


class CollectionProgress:
    def __init__(self, state, ident, rows):
        root = state / 'job-progress'
        private_directory(root)
        self.path = root / (ident + '.json')
        self.mutex = threading.Lock()
        self.last_write = 0.0
        self.dirty = False
        self.failure = None
        self.stopping = threading.Event()
        self.value = dict(phase='connecting', updated_at=time.time(), hosts={r['hostname']: dict(state='pending', command=None, commands_completed=0, commands_total=None, fabric_ids=r.get('fabric_ids', [])) for r in rows})
        self.event(phase='connecting')
        self.thread = threading.Thread(target=self.pump, name='collection-progress', daemon=True)
        self.thread.start()

    def event(self, *, host=None, state=None, command=None, completed=False, phase=None, commands_total=None, commands_total_delta=0, archive=None):
        with self.mutex:
            if self.failure:
                raise self.failure
            phase_changed = bool(phase and phase != self.value['phase'])
            if phase:
                self.value['phase'] = phase
                if phase != 'archiving':
                    self.value.pop('archive', None)
            if archive is not None:
                phase_changed |= archive['stage'] != self.value.get('archive', {}).get('stage')
                self.value['archive'] = archive
            if host in self.value['hosts']:
                item = self.value['hosts'][host]
                if state:
                    item['state'] = state
                item['command'] = command[:256] if command else None
                if commands_total is not None:
                    item['commands_total'] = commands_total
                if commands_total_delta and item['commands_total'] is not None:
                    item['commands_total'] += commands_total_delta
                if completed:
                    item['commands_completed'] += 1
            self.value['updated_at'] = time.time()
            self.dirty = True
            if phase_changed or time.monotonic() - self.last_write >= 0.5:
                self.flush()

    def flush(self):
        try:
            atomic_private(self.path, json.dumps(self.value).encode())
        except (OSError, WebUIError) as exc:
            raise CollectionStopped('WEBUI_PROGRESS_STORAGE') from exc
        self.last_write = time.monotonic()
        self.dirty = False

    def pump(self):
        # Publish a long-running command even when no subsequent event occurs.
        while not self.stopping.wait(0.5):
            with self.mutex:
                if self.dirty:
                    try:
                        self.flush()
                    except CollectionStopped as exc:
                        self.failure = exc
                        return

    def close(self):
        self.stopping.set()
        self.thread.join()
        with self.mutex:
            if self.failure:
                raise self.failure
            self.flush()


def read(store, ident):
    path = Path(store.state) / 'job-progress' / (ident + '.json')
    try:
        return json.loads(read_private(path, maximum=2 * 1024**2))
    except FileNotFoundError:
        return None
