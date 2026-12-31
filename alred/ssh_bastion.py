"""Explicit single-hop SSH routes. No shell, implicit trust, or direct fallback."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from functools import lru_cache
import io
import ipaddress
import os
from pathlib import Path
import re
import socket
import stat
import threading
import time

import paramiko
import yaml

from .project import load_text, ProjectError
from .collection_catalog import encoded, sha


class BastionError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def fail(message, code="SSH_ROUTE_INVALID"):
    raise BastionError(code, message)


def name(value):
    return (
        isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value) is not None
    )


def names(value, *, wildcard=False):
    return (
        isinstance(value, list)
        and bool(value)
        and len(value) <= 1000
        and all(name(v) or wildcard and v == "*" for v in value)
        and len(set(value)) == len(value)
    )


def relative(value):
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 512
        or "\\" in value
        or any(ord(c) < 32 for c in value)
    ):
        fail("鍵の参照は定義ディレクトリ内の相対 path を指定してください。")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or value in {".", ""}:
        fail("鍵の参照は定義ディレクトリ内の相対 path を指定してください。")
    return path


def valid_host(value):
    if not isinstance(value, str) or not value or len(value) > 253 or "%" in value:
        return False
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return all(
            re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", part)
            for part in value.rstrip(".").split(".")
        )


def validate(document):
    try:
        if (
            set(document) != {"schema_version", "ssh_profiles", "ssh_routes"}
            or type(document["schema_version"]) is not int
            or document["schema_version"] != 1
        ):
            raise ValueError()
        profiles, routes = document["ssh_profiles"], document["ssh_routes"]
        if (
            not isinstance(profiles, dict)
            or not isinstance(routes, dict)
            or len(profiles) > 1000
            or len(routes) > 1000
        ):
            raise ValueError()
        for ident, p in profiles.items():
            required = {
                "host",
                "port",
                "allowed_auth_methods",
                "default_auth_method",
                "host_key_ref",
                "purposes",
                "allowed_projects",
                "enabled",
                "revision",
            }
            if (
                not name(ident)
                or not required <= set(p)
                or set(p) - required - {"username", "credential_ref", "allowed_users", "server_via"}
            ):
                raise ValueError()
            host = p["host"]
            if not valid_host(host):
                raise ValueError()
            if (
                type(p["port"]) is not int
                or not 1 <= p["port"] <= 65535
                or type(p["revision"]) is not int
                or p["revision"] < 1
                or type(p["enabled"]) is not bool
            ):
                raise ValueError()
            methods = p["allowed_auth_methods"]
            if (
                not isinstance(methods, list)
                or not methods
                or len(set(methods)) != len(methods)
                or not set(methods) <= {"stored-key", "runtime-password"}
                or p["default_auth_method"] not in methods
            ):
                raise ValueError()
            if "stored-key" in methods:
                if not name(p.get("username")):
                    raise ValueError()
                relative(p.get("credential_ref"))
            if "username" in p and not name(p["username"]):
                raise ValueError()
            if "credential_ref" in p:
                relative(p["credential_ref"])
            if "allowed_users" in p and not names(p["allowed_users"]):
                raise ValueError()
            if (
                not names(p["allowed_projects"], wildcard=True)
                or not names(p["purposes"])
                or not set(p["purposes"]) <= {"bastion", "server"}
            ):
                raise ValueError()
            if "server_via" in p:
                via = p["server_via"]
                if not name(via) or via not in routes or p["purposes"] != ["server"]:
                    fail("実行サーバー専用の接続先と登録済みの踏み台経路を指定してください。")
                try:
                    ipaddress.ip_address(host)
                except ValueError:
                    fail("踏み台経由の実行サーバーには IP アドレスを指定してください。")
            relative(p["host_key_ref"])
        for ident, r in routes.items():
            required = {
                "hops",
                "allowed_origins",
                "allowed_projects",
                "allowed_destinations",
                "revision",
            }
            if (
                not name(ident)
                or ident == "direct"
                or not required <= set(r)
                or set(r) - required - {"max_connections", "enabled"}
            ):
                raise ValueError()
            if (
                not isinstance(r["hops"], list)
                or len(r["hops"]) != 1
                or r["hops"][0] not in profiles
            ):
                fail("初回の SSH 踏み台経路は登録済み profile 1 段だけを指定できます。")
            if not names(r["allowed_origins"], wildcard=True) or not names(
                r["allowed_projects"], wildcard=True
            ):
                raise ValueError()
            if (
                type(r["revision"]) is not int
                or r["revision"] < 1
                or type(r.get("enabled", True)) is not bool
            ):
                raise ValueError()
            if (
                type(r.get("max_connections", 10)) is not int
                or not 1 <= r.get("max_connections", 10) <= 128
            ):
                raise ValueError()
            destinations = r["allowed_destinations"]
            if (not isinstance(destinations, list) or len(destinations) > 1000
                    or not destinations and profiles[r["hops"][0]]["purposes"] != ["server"]):
                raise ValueError()
            for d in destinations:
                if set(d) != {"cidr", "ports"} or not isinstance(d["cidr"], str):
                    raise ValueError()
                ipaddress.ip_network(d["cidr"], strict=True)
                if (
                    not isinstance(d["ports"], list)
                    or not d["ports"]
                    or len(d["ports"]) > 1000
                    or any(
                        type(v) is not int or not 1 <= v <= 65535 for v in d["ports"]
                    )
                ):
                    raise ValueError()
        for p in profiles.values():
            if "server_via" in p:
                via = routes[p["server_via"]]
                gateway = profiles[via["hops"][0]]
                if ("bastion" not in gateway["purposes"]
                        or "stored-key" not in gateway["allowed_auth_methods"]
                        or not destination_allowed(via, ipaddress.ip_address(p["host"]), p["port"])):
                    fail("登録済み鍵を使用し、実行サーバーの IP とポートを許可した踏み台経路を選択してください。")
    except BastionError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise BastionError(
            "SSH_ROUTE_INVALID",
            "SSH profile／route の属性・参照・許可範囲・版を確認してください。",
        ) from None
    return document


def read_regular(path, *, private=False, maximum=1024**2, missing_ok=False):
    path = Path(path).absolute()
    if any(p.is_symlink() for p in (path, *path.parents)):
        fail("SSH 設定・鍵の path に symlink は使用できません。")
    try:
        fd = os.open(
            path,
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0),
        )
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            forbidden = 0o077 if private else 0o022
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > maximum
                or os.name == "posix"
                and (info.st_mode & forbidden or info.st_uid not in {0, os.getuid()})
            ):
                fail(
                    "SSH 設定・鍵の所有者・アクセス権・通常ファイル・サイズを確認してください。"
                )
            raw = stream.read(maximum + 1)
        if len(raw) > maximum:
            fail("SSH 設定・鍵のサイズ上限を超えています。")
        return raw
    except OSError as exc:
        if missing_ok and isinstance(exc, FileNotFoundError):
            return b""
        raise BastionError(
            "SSH_ROUTE_INVALID", "SSH 設定・鍵を読み取れません。"
        ) from None


def load(path):
    # File identity, ownership and permissions are checked on every read.
    # Only parsing the exact, bounded bytes may be reused; no decision is cached.
    raw = read_regular(path)
    return deepcopy(_definition(raw)), sha(raw)


@lru_cache(maxsize=4)
def _definition(raw):
    try:
        if any(
            isinstance(
                t,
                (yaml.tokens.AliasToken, yaml.tokens.AnchorToken, yaml.tokens.TagToken),
            )
            for t in yaml.scan(raw)
        ):
            fail("SSH 定義に alias・anchor・tag は使用できません。")
        document = validate(load_text(raw.decode("utf-8")))
    except (yaml.YAMLError, UnicodeError, ProjectError):
        raise BastionError(
            "SSH_ROUTE_INVALID", "SSH 定義の UTF-8・YAML 構文を確認してください。"
        ) from None
    return document


def allowed(value, items):
    return "*" in items or value is not None and value in items


@dataclass(repr=False)
class Credentials:
    method: str
    username: str | None = None
    password: str | None = field(default=None, repr=False)
    key_passphrase: str | None = field(default=None, repr=False)

    def __repr__(self):
        return "BastionCredentials(<redacted>)"


class ChannelLease:
    def __init__(self, channel, release):
        self.channel, self._release = channel, release
        self._lock = threading.Lock()
        self._closed = False

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                try:
                    self.channel.close()
                finally:
                    self._release(self)

    def __getattr__(self, name):
        return getattr(self.channel, name)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def destination_allowed(route, ip, port):
    return any(ip in ipaddress.ip_network(d["cidr"]) and port in d["ports"]
               for d in route["allowed_destinations"])


def host_key_state(base, profile, *, purpose):
    """Read only pinned host keys. A missing file does not constitute trust."""
    target = "実行サーバー" if purpose == "server" else "踏み台"
    path = base / relative(profile["host_key_ref"])
    try:
        raw = read_regular(path, missing_ok=True)
    except BastionError as exc:
        fail(f"{target}の known_hosts を読み取れません。{exc}", "SSH_BASTION_HOST_KEY")
    known = paramiko.HostKeys()
    host, port = profile["host"], profile["port"]
    identity = host if port == 22 else f"[{host}]:{port}"
    try:
        for line in raw.decode("utf-8").splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            entry = paramiko.hostkeys.HostKeyEntry.from_line(line)
            if entry is None or entry.key is None:
                raise ValueError()
            for hostname in entry.hostnames:
                existing = known.lookup(hostname)
                if (
                    existing is not None
                    and entry.key.get_name() in existing
                    and existing[entry.key.get_name()] != entry.key
                ):
                    raise ValueError()
                known.add(hostname, entry.key.get_name(), entry.key)
        known.lookup(identity)  # Also validate hashed host entries.
    except (ValueError, UnicodeError, paramiko.SSHException, paramiko.hostkeys.InvalidHostKey):
        raise BastionError(
            "SSH_BASTION_HOST_KEY",
            f"{target}の known_hosts の形式・公開鍵・重複する鍵を確認してください。",
        ) from None
    return known, sha(raw), identity


def trust_digest(document, profile, base):
    target = sha(read_regular(base / relative(profile["host_key_ref"])))
    if "server_via" not in profile:
        return target
    route = document["ssh_routes"][profile["server_via"]]
    gateway = document["ssh_profiles"][route["hops"][0]]
    jump = sha(read_regular(base / relative(gateway["host_key_ref"])))
    return sha(encoded([target, jump]))


def server_gateway(document, profile, base, *, project, origin, check, timeout=15):
    gateway = Session(document, profile["server_via"], base, Credentials("stored-key"),
                      project=project, origin=origin, check=check, timeout=timeout)
    try:
        gateway.authorize(profile["host"], profile["port"])
        return gateway
    except BaseException:
        gateway.close()
        raise


class Session:
    """One explicitly authenticated bastion session with bounded forward channels."""

    def __init__(
        self,
        document,
        route_id,
        base,
        credentials,
        *,
        project=None,
        origin="cli",
        timeout=15,
        check=lambda: None,
        purpose="bastion",
    ):
        validate(document)
        if route_id not in document["ssh_routes"]:
            fail("SSH 踏み台 route が登録されていません。")
        self.route = deepcopy(document["ssh_routes"][route_id])
        self.profile = deepcopy(document["ssh_profiles"][self.route["hops"][0]])
        if (
            not self.route.get("enabled", True)
            or not self.profile["enabled"]
            or purpose not in {"bastion", "server"}
            or purpose not in self.profile["purposes"]
            or not allowed(project, self.route["allowed_projects"])
            or not allowed(project, self.profile["allowed_projects"])
            or not allowed(origin, self.route["allowed_origins"])
        ):
            fail(
                "選択した Project・実行元ではこの SSH 踏み台経路を利用できません。",
                "SSH_ROUTE_NOT_ALLOWED",
            )
        if type(timeout) not in (int, float) or not 0 < timeout <= 120:
            fail("SSH 接続 timeout は 0 より大きく 120 秒以下にしてください。")
        if not isinstance(credentials, Credentials):
            fail("踏み台の実行時認証情報を確認してください。")
        for secret in (credentials.password, credentials.key_passphrase):
            if secret is not None and (
                not isinstance(secret, str) or len(secret) > 4096
            ):
                fail("踏み台の実行時認証情報を確認してください。")
        if credentials.method not in self.profile["allowed_auth_methods"]:
            fail(
                "選択した踏み台認証方式は許可されていません。", "SSH_ROUTE_NOT_ALLOWED"
            )
        self.username = (
            credentials.username
            if credentials.method == "runtime-password"
            else self.profile.get("username")
        )
        if (
            not name(self.username)
            or "allowed_users" in self.profile
            and self.username not in self.profile["allowed_users"]
        ):
            fail(
                "踏み台用の実行ユーザー名を確認してください。", "SSH_ROUTE_NOT_ALLOWED"
            )
        if credentials.method == "runtime-password" and (
            not credentials.password or credentials.key_passphrase is not None
        ):
            fail("踏み台用 username／password を今回の実行用に入力してください。")
        if credentials.method == "stored-key" and credentials.password is not None:
            fail("保存済み鍵方式に password を混在させないでください。")
        self.base, self.credentials, self.timeout, self.check = (
            Path(base).absolute(),
            credentials,
            timeout,
            check,
        )
        self.route_id, self._transport = route_id, None
        self.definition_sha256 = sha(encoded(document))
        self.project, self.origin = project, origin
        self.purpose = purpose
        self._guard = threading.RLock()
        self._slots = threading.BoundedSemaphore(self.route.get("max_connections", 10))
        self._channels = set()
        self._failed = False
        self._closed = False
        self._host_keys, self.known_hosts_sha256, self._identity = host_key_state(
            self.base, self.profile, purpose=purpose
        )
        if not self._host_keys.lookup(self._identity):
            target = "実行サーバー" if purpose == "server" else "踏み台"
            fail(
                f"{target}のホスト鍵が未登録です。接続先とポートを確認し、別経路で照合したホスト鍵を登録してください。",
                "SSH_BASTION_HOST_KEY",
            )
        self._key = None
        if credentials.method == "stored-key":
            raw = read_regular(
                self.base / relative(self.profile["credential_ref"]), private=True
            )
            for key_type in (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey):
                try:
                    self._key = key_type.from_private_key(
                        io.StringIO(raw.decode("utf-8")),
                        password=credentials.key_passphrase,
                    )
                    break
                except (paramiko.SSHException, ValueError, UnicodeError):
                    pass
            if self._key is None:
                fail(
                    "踏み台の秘密鍵形式・実行時 passphrase を確認してください。",
                    "SSH_BASTION_KEY",
                )

        self._gateway = None
        if "server_via" in self.profile:
            self._gateway = server_gateway(
                document, self.profile, self.base, project=project,
                origin=origin, check=check, timeout=timeout
            )
            self.known_hosts_sha256 = sha(encoded(
                [self.known_hosts_sha256, self._gateway.known_hosts_sha256]
            ))

    def allows_origin(self, origin):
        return allowed(origin, self.route["allowed_origins"]) and (
            self._gateway is None or self._gateway.allows_origin(origin)
        )

    def description(self):
        """Non-secret, stable connection identity for fixed previews and replay."""
        result = dict(
            schema_version=1,
            route_id=self.route_id,
            route_revision=self.route["revision"],
            profile_id=self.route["hops"][0],
            profile_revision=self.profile["revision"],
            definition_sha256=self.definition_sha256,
            known_hosts_sha256=self.known_hosts_sha256,
            project=self.project,
            origin=self.origin,
        )
        if self.purpose != 'bastion':
            result['purpose'] = self.purpose
        return result

    def authorize(self, address, port):
        if self.purpose != 'bastion':
            fail('server 用 session は機器への TCP forward に利用できません。', 'SSH_ROUTE_NOT_ALLOWED')
        try:
            if not isinstance(address, str):
                raise ValueError()
            ip = ipaddress.ip_address(address)
            if "%" in str(address) or type(port) is not int or not 1 <= port <= 65535:
                raise ValueError()
        except ValueError:
            raise BastionError(
                "SSH_ROUTE_NOT_ALLOWED",
                "最終宛先は台帳の IP と port を指定してください。",
            ) from None
        if not destination_allowed(self.route, ip, port):
            fail(
                "最終宛先の IP／port が踏み台経路で許可されていません。",
                "SSH_ROUTE_NOT_ALLOWED",
            )
        return str(ip), port

    def connect(self):
        with self._guard:
            self.check()
            if self._closed or self._failed:
                fail(
                    "踏み台接続は終了しています。認証失敗・切断後は新しい実行で確認してください。",
                    "SSH_BASTION_CLOSED",
                )
            if self._transport is not None:
                if (
                    not self._transport.is_active()
                    or not self._transport.is_authenticated()
                ):
                    self._failed = True
                    fail(
                        "踏み台接続が切断されました。自動再接続は行いません。",
                        "SSH_BASTION_CLOSED",
                    )
                return self._transport
            sock, transport = None, None
            try:
                endpoint = (self.profile["host"], self.profile["port"])
                if self._gateway is not None:
                    sock = self._gateway.open(*endpoint)
                else:
                    sock = socket.create_connection(endpoint, timeout=self.timeout)
                transport = paramiko.Transport(sock)
                transport.auth_timeout = self.timeout
                transport.banner_timeout = self.timeout
                transport.start_client(timeout=self.timeout)
                self.check()
                if not self._host_keys.check(self._identity, transport.get_remote_server_key()):
                    target = "実行サーバー" if self.purpose == "server" else "踏み台"
                    fail(
                        f"{target}の SSH host key が登録された鍵と一致しません。接続を中止しました。管理者に確認してください。",
                        "SSH_BASTION_HOST_KEY",
                    )
                if self.credentials.method == "runtime-password":
                    transport.auth_password(
                        self.username, self.credentials.password, fallback=False
                    )
                else:
                    transport.auth_publickey(self.username, self._key)
                if not transport.is_authenticated():
                    fail(
                        "踏み台の認証が完了していません。追加 challenge には対応していません。",
                        "SSH_BASTION_AUTH",
                    )
                self.check()
                self._transport = transport
                return transport
            except BaseException as exc:
                self._failed = True
                if transport is not None:
                    transport.close()
                elif sock is not None:
                    sock.close()
                if isinstance(exc, BastionError):
                    raise
                if isinstance(exc, paramiko.AuthenticationException):
                    raise BastionError(
                        "SSH_BASTION_AUTH",
                        "踏み台の認証に失敗しました。同じ実行で再認証しません。",
                    ) from None
                if isinstance(exc, (OSError, EOFError, paramiko.SSHException)):
                    raise BastionError(
                        "SSH_BASTION_CONNECT",
                        "踏み台へ SSH 接続できません。接続先・経路・サーバー状態を確認してください。",
                    ) from None
                raise

    def open(self, address, port):
        target = self.authorize(address, port)
        deadline = time.monotonic() + self.timeout
        while True:
            self.check()
            if self._closed or self._failed:
                fail("踏み台接続は終了しています。", "SSH_BASTION_CLOSED")
            if self._slots.acquire(
                timeout=min(0.1, max(0, deadline - time.monotonic()))
            ):
                break
            if time.monotonic() >= deadline:
                fail(
                    "踏み台の同時接続数上限です。並列数または実行中の接続を確認してください。",
                    "SSH_ROUTE_BUSY",
                )
        try:
            transport = self.connect()
            self.check()
            try:
                channel = transport.open_channel(
                    "direct-tcpip",
                    dest_addr=target,
                    src_addr=("127.0.0.1", 0),
                    timeout=self.timeout,
                )
            except (OSError, EOFError, paramiko.SSHException):
                raise BastionError(
                    "SSH_FORWARD_DENIED",
                    "踏み台から最終宛先へ接続できません。forward 許可・経路・宛先を確認してください。",
                ) from None
            try:
                self.check()
            except BaseException:
                channel.close()
                raise
            lease = ChannelLease(channel, self._release)
            with self._guard:
                if self._closed:
                    channel.close()
                    fail("踏み台接続は終了しています。", "SSH_BASTION_CLOSED")
                self._channels.add(lease)
            return lease
        except BaseException:
            self._slots.release()
            raise

    def _release(self, lease):
        with self._guard:
            self._channels.discard(lease)
            self._slots.release()

    def close(self):
        with self._guard:
            self._closed = True
            channels = list(self._channels)
            transport, self._transport = self._transport, None
            self.credentials, self._key = None, None
        error = None
        for channel in channels:
            try:
                channel.close()
            except Exception as exc:
                error = error or exc
        try:
            if transport is not None:
                transport.close()
        finally:
            if self._gateway is not None:
                self._gateway.close()
            if error is not None:
                raise error

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def load_session(path, route_id, credentials, *, expected=None, **options):
    """Load and pin a route before any socket; credentials are never in its record."""
    path = Path(path).absolute()
    document, digest = load(path)
    session = Session(document, route_id, path.parent, credentials, **options)
    descriptor = dict(
        session.description(), source_path=str(path), source_sha256=digest
    )
    if expected is not None and descriptor != expected:
        session.close()
        fail(
            "SSH 踏み台の定義・ホスト鍵・利用範囲が確認時から変更されています。再確認してください。",
            "SSH_ROUTE_CHANGED",
        )
    return session, descriptor


@contextmanager
def device_connection(host, route, connect, ssh_options, logger=None):
    """Supply a bounded channel to the existing executor, then release both."""
    channel = None
    conn = None
    try:
        selected = host
        if route is not None:
            options = dict(host.get("_ssh_options") or ssh_options())
            if options.get("sock") is not None or options.get("ssh_config_file"):
                fail("SSH route は既存 socket／SSH config と併用できません。")
            channel = route.open(host["ip"], int(options.get("port", 22)))
            selected = dict(host, _ssh_options=dict(options, sock=channel))
        conn = connect(selected)
        yield conn
    finally:
        try:
            if conn is not None:
                conn.disconnect()
                if logger is not None:
                    logger.info("DISCONNECT %s", host["hostname"])
        finally:
            if channel is not None:
                channel.close()


def require_direct_operation_context(workspace):
    """Fail closed until managed executors can pin and inherit a before route."""
    from .health.execution_context import load_health_execution_context

    context = load_health_execution_context(workspace.operation_root)
    collection = (context['spec'].get('collection') or {}) if context else {}
    if collection.get('ssh_bastion'):
        fail(
            'この変更処理は before の SSH 踏み台経路の継承に未対応です。直接接続へ切り替えず停止しました。',
            'SSH_ROUTE_UNSUPPORTED_OPERATION',
        )
