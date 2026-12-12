"""Pinned managed-operation route using the existing SSH channel adapter."""
from contextlib import AbstractContextManager
from copy import deepcopy

from .ssh_bastion import device_connection, load_session, fail, require_direct_operation_context
from .health.execution_context import load_health_execution_context


class RouteConnections(AbstractContextManager):
    """Own per-device channels while the caller owns the authenticated session."""

    def __init__(self, session, record, hosts, connect, ssh_options):
        self.session, self.record = session, deepcopy(record)
        self.hosts, self.connector, self.ssh_options = hosts, connect, ssh_options
        self.active = {}
        for host in hosts.values():
            options = host.get('_ssh_options') or ssh_options()
            if options.get('sock') is not None or options.get('ssh_config_file'):
                fail('SSH route は既存 socket／SSH config と併用できません。')
            session.authorize(host['ip'], int(options.get('port', 22)))

    def verify(self, workspace):
        context = load_health_execution_context(workspace.operation_root)
        fixed = ((context or {}).get('spec', {}).get('collection') or {}).get('ssh_bastion')
        if not fixed or fixed != self.record:
            fail('変更処理の SSH 踏み台経路が before と一致しません。', 'SSH_ROUTE_CHANGED')
        if self.session.credentials is None:
            fail('踏み台の認証が終了しています。新しい操作で再入力してください。', 'SSH_ROUTE_CHANGED')
        current, _ = load_session(self.record['source_path'], self.record['route_id'], self.session.credentials,
            expected=self.record, project=self.record['project'], origin=self.record['origin'])
        try:
            if current.description() != self.session.description():
                fail('実行中の踏み台が固定経路と一致しません。', 'SSH_ROUTE_CHANGED')
        finally:
            current.close()

    def connect(self, hostname):
        context = device_connection(self.hosts[hostname], self.session, self.connector, self.ssh_options)
        connection = context.__enter__()
        self.active[id(connection)] = context
        return connection

    def disconnect(self, connection):
        context = self.active.pop(id(connection))
        context.__exit__(None, None, None)

    def __exit__(self, *exc):
        # Continue closing every channel even if one device disconnect fails.
        first = None
        for key in list(self.active):
            context = self.active.pop(key)
            try:
                context.__exit__(*exc)
            except Exception as error:
                first = first or error
        if first is not None:
            raise first


class CheckedConnection:
    """Recheck before each preflight read; preserve the existing connection."""

    def __init__(self, connection, host, checkpoint, on_event):
        self.connection, self.host = connection, host
        self.checkpoint, self.on_event = checkpoint, on_event

    def __getattr__(self, name):
        return getattr(self.connection, name)

    def send_command(self, command, **kwargs):
        self.checkpoint()
        reading = str(command).lstrip().lower().startswith("show ")
        if reading:
            self.on_event(
                self.host, "command_started", dict(command=command, status="RUNNING")
            )
        response = self.connection.send_command(command, **kwargs)
        if reading:
            self.on_event(
                self.host,
                "command_completed",
                dict(command=command, response=str(response), status="SUCCESS"),
            )
        return response


def connections(workspace, route, inventory, connect, disconnect, *, checkpoint=None, on_event=None):
    if route is None:
        require_direct_operation_context(workspace)
        return connect, disconnect
    if not isinstance(route, RouteConnections) or route.hosts != inventory:
        fail('変更処理の踏み台対象が固定した台帳と一致しません。', 'SSH_ROUTE_CHANGED')
    route.verify(workspace)
    if checkpoint is None and on_event is None:
        return route.connect, route.disconnect
    def checked_connect(host):
        if checkpoint:
            checkpoint()
        return CheckedConnection(route.connect(host), host, checkpoint or (lambda: None), on_event or (lambda *args: None))
    def checked_disconnect(connection):
        route.disconnect(connection.connection)
    return checked_connect, checked_disconnect
