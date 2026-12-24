"""Finite-wait writer barrier shared by backup adapters; no job executor."""
from contextlib import ExitStack, contextmanager
from pathlib import Path
import sqlite3

from .backup_crypto import source
from .backup_snapshot import BackupSnapshotError, fail


def runtime_blocker(roots):
    kinds = set()
    for root in roots:
        path = Path(root)
        if path.exists():
            kinds.update(p.suffix for p in path.iterdir() if p.suffix in {'.lock', '.hold'})
    return {1: 'lock' if '.lock' in kinds else 'hold', 2: 'both'}.get(len(kinds))


class RuntimeBlocked(BackupSnapshotError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__('機器実行 lock または要確認 hold が残っています。実行状態を確認してから backup を再確認してください。')


@contextmanager
def maintenance(state):
    from .preview_barrier import barrier
    from .webui.config import private_directory
    plans = state / 'backup-plans'
    private_directory(plans)
    with barrier(plans, exclusive=True):
        yield


@contextmanager
def freeze(*, projects, catalog_locks, git_locks, runtime_roots,
           web_database=None, backup_job_id=None, check):
    """Caller must enumerate every root; compression happens after this context.

    Lock ordering matches Config Git -> catalog publication. Runtime guards are
    acquired only long enough to reject all extant leases before snapshotting.
    Any failure unwinds the entire stack, without removing recovery holds.
    """
    projects, catalog_locks, git_locks, runtime_roots = map(tuple, (projects, catalog_locks, git_locks, runtime_roots))
    with ExitStack() as stack:
        check()
        if web_database is not None:
            path = Path(web_database).absolute()
            from .preview_barrier import barrier
            try:
                stack.enter_context(barrier(path.parent, exclusive=True))
            except BlockingIOError:
                fail('確認データを作成中です。完了後に backup を再確認してください。')
            stack.enter_context(source(path))
            db = sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=1)
            stack.callback(db.close)
            try:
                db.execute('BEGIN IMMEDIATE')
            except sqlite3.OperationalError as exc:
                if 'locked' not in str(exc).lower() and 'busy' not in str(exc).lower():
                    raise
                fail('Web 管理データが更新中です。完了後に backup を再確認してください。')
            stack.callback(db.rollback)
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone():
                active = db.execute("SELECT id FROM jobs WHERE state IN ('queued','running','cancel_requested')").fetchall()
                if any(row[0] != backup_job_id for row in active):
                    fail('実行待ち・実行中の job があります。完了または中断確認後に backup を再確認してください。')
        for project in sorted(projects, key=lambda p: str(p.root)):
            check()
            # No writes use this connection. Do not inject snapshot cancellation
            # into Project.locked(), whose OSError handler translates it to a
            # Project storage error. Release normally and preserve caller errors.
            context = project.locked()
            context.__enter__()
            stack.callback(context.__exit__, None, None, None)
            allocation_path = project.path('.alred/resource-allocation.sqlite3')
            if allocation_path.exists():
                stack.enter_context(source(allocation_path))
                allocation = sqlite3.connect(allocation_path.as_uri() + '?mode=rw', uri=True, timeout=1)
                stack.callback(allocation.close)
                try:
                    allocation.execute('BEGIN IMMEDIATE')
                except sqlite3.OperationalError as exc:
                    if 'locked' not in str(exc).lower() and 'busy' not in str(exc).lower():
                        raise
                    fail('割当台帳が更新中です。完了後に backup を再確認してください。')
                stack.callback(allocation.rollback)
        # De-duplicate aliases across adapter lists; never recursively acquire a guard.
        seen = set()
        for locks in (git_locks, catalog_locks, runtime_roots):
            for lock in sorted(locks, key=lambda item: str(item.root)):
                check()
                key = str(lock.root.resolve())
                if key not in seen:
                    stack.enter_context(lock.guard())
                    seen.add(key)
        blocker = runtime_blocker(root.root for root in runtime_roots)
        if blocker:
            raise RuntimeBlocked(blocker)
        check()
        yield
        check()
