"""Request-local authorization evidence; expensive DCI checks never hold a writer."""
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from .config import WebUIError
from .iam import roles_for, ancestors

CURRENT = ContextVar('webui_reference_authorization', default=None)


def controls(db, actor):
    """Copy only authorization inputs, excluding activity, audit and preview receipts."""
    return tuple(tuple(map(tuple, db.execute(sql, args))) for sql, args in (
        ('SELECT * FROM scopes ORDER BY id', ()),
        ('SELECT * FROM grants WHERE user_id=? ORDER BY scope_id,role', (actor,)),
        ('SELECT * FROM project_registry ORDER BY scope_id', ()),
        ('SELECT * FROM project_identities ORDER BY scope_id', ()),
        ('SELECT * FROM inventory_scopes ORDER BY project_id,kind,external_key', ()),
        ('SELECT * FROM dci_members ORDER BY dci_id,member_id', ()),
        ("SELECT key,value FROM metadata WHERE key LIKE 'role_policy:%' OR key LIKE 'work_policy:%' ORDER BY key", ()),
    ))


class Authorization:
    def __init__(self, jobs, token):
        self.jobs, self.store, self.token = jobs, jobs.store, token
        self.states = {}
        self.jobs_fixed = {}
        self.projects_fixed = {}
        self.inventory_states = {}

    def check(self, db):
        actor = self.jobs.access(db, self.token)
        if actor['user_id'] != self.actor or controls(db, self.actor) != self.fixed:
            raise WebUIError('WEBUI_CONFLICT', '権限・台帳登録が変更されました。再取得して確認してください。', 409)
        for ident, old in self.jobs_fixed.items():
            row = db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone()
            if row is None or dict(row) != old:
                raise WebUIError('WEBUI_CONFLICT', '参照結果が変更・削除されました。再取得して確認してください。', 409)
        return actor

    def project_state(self, project, state):
        fixed = (state["current"], state["pending"], state["project"])
        previous = self.projects_fixed.setdefault(str(project.root), fixed)
        if previous != fixed:
            raise WebUIError("WEBUI_CONFLICT", "公開台帳が変更されています。再取得してください。", 409)

    def verify_projects(self):
        from ..project import Project
        for root, expected in self.projects_fixed.items():
            project = Project(root)
            with project.locked(readonly=True) as db:
                state = db.execute("SELECT current,pending FROM state WHERE id=1").fetchone()
                meta = project.meta(db)
            if (state[0], state[1], meta) != expected:
                raise WebUIError("WEBUI_CONFLICT", "公開台帳が変更されています。再取得してください。", 409)

    def remember(self, row):
        value = dict(row)
        old = self.jobs_fixed.setdefault(value['id'], value)
        if old != value:
            raise WebUIError('WEBUI_CONFLICT', '参照結果が変更されました。再取得してください。', 409)
        return value

    def __enter__(self):
        with self.store.transaction() as db:
            actor = self.jobs.access(db, self.token)
            self.actor = actor['user_id']
            self.fixed = controls(db, self.actor)
            scopes, grants = self.jobs.iam._graph(db, self.actor)
            projects = [dict(row) for row in db.execute(
                "SELECT DISTINCT p.* FROM project_registry p JOIN inventory_scopes i ON i.project_id=p.scope_id WHERE i.kind='dci'")
                if any(roles_for(scopes, grants, s) for s in scopes
                       if s == row['scope_id'] or row['scope_id'] in ancestors(scopes, s))]
            self.identities = dict(db.execute('SELECT scope_id,metadata_id FROM project_identities'))
            self.bindings = {p['scope_id']: {(r['kind'], r['external_key']): r['scope_id']
                for r in db.execute('SELECT * FROM inventory_scopes WHERE project_id=?', (p['scope_id'],))} for p in projects}
        # No account DB connection survives this boundary.
        from ..project import Project, ProjectError
        for registry in projects:
            root = Path(registry['root'])
            state = None
            if root.is_absolute() and not any(p.is_symlink() for p in [root, *root.parents]):
                try:
                    state = Project(root).inspect()
                except (ProjectError, OSError):
                    pass
            project = registry['scope_id']
            if state and not state['pending'] and state['project']['id'] == self.identities.get(project, project):
                self.states[project] = (state, self.bindings[project])
                self.project_state(Project(root), state)
                self.inventory_states[str(root)] = state
        self.marker = CURRENT.set(self)
        return self

    def __exit__(self, kind, error, traceback):
        try:
            if kind is None:
                self.verify_projects()
                with self.store.transaction() as db:
                    self.check(db)
        finally:
            CURRENT.reset(self.marker)


@contextmanager
def authorized(jobs, token):
    current = CURRENT.get()
    if current is not None and current.store is jobs.store and current.token == token:
        yield current
    else:
        with Authorization(jobs, token) as value:
            yield value


@contextmanager
def job_reference(service, token, access):
    """A: authorize/copy; B: caller's files; C: reauthorize and compare exact row."""
    with authorized(service.jobs, token) as auth:
        with service.store.transaction() as db:
            auth.check(db)
            _, row = access(db)
            row = auth.remember(row)
            from .temporary_analysis import require_data
            require_data(service.store, row)
        yield row
        auth.verify_projects()
        with service.store.transaction("reference") as db:
            auth.check(db)
            _, current = access(db)
            require_data(service.store, current)


def reference_request(method):
    from functools import wraps
    @wraps(method)
    def call(service, token, *args, **kwargs):
        with authorized(service.jobs, token):
            return method(service, token, *args, **kwargs)
    return call
