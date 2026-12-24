"""Explicit WebUI configuration and private state paths."""

from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

import yaml


class WebUIError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.status = code, status


def require_restoration_ready(state: Path) -> None:
    marker = state/'restore-required.json'
    if marker.exists() or marker.is_symlink():
        raise WebUIError('WEBUI_RESTORE_PENDING',
                         '隔離復元は準備中です。参照先と復元結果の検証・有効化が終わるまで起動できません。', 409)


def private_directory(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or path.is_symlink():
        raise WebUIError(
            "WEBUI_STATE_INVALID",
            "管理 directory に symlink／特殊 file は使用できません。",
        )
    if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise WebUIError(
            "WEBUI_PERMISSIONS",
            f"管理 directory は実行 user 所有の 0700 にしてください: {path}",
        )


def read_private(path: Path, maximum: int = 4096, *, single_link: bool = False) -> bytes:
    fd = os.open(
        path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum or single_link and info.st_nlink != 1:
            raise WebUIError(
                "WEBUI_FILE_INVALID", "入力は上限内の regular file にしてください。"
            )
        if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise WebUIError(
                "WEBUI_PERMISSIONS",
                "秘密 file は実行 user 所有、group／other 権限なしにしてください。",
            )
        result = os.read(fd, maximum + 1)
        if len(result) > maximum:
            raise WebUIError("WEBUI_FILE_INVALID", "入力 file が上限を超えています。")
        return result
    finally:
        os.close(fd)


def atomic_private(path: Path, content: bytes) -> None:
    import secrets

    tmp = path.with_name("." + path.name + "." + secrets.token_hex(8))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        if os.name == "posix":
            directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        tmp.unlink(missing_ok=True)


def dns_name(value: str) -> str:
    try:
        name = value.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError as exc:
        raise WebUIError("WEBUI_DNS_INVALID", "DNS 名が不正です。") from exc
    if len(name) > 253 or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", p)
        for p in name.split(".")
    ):
        raise WebUIError("WEBUI_DNS_INVALID", "DNS 名が不正です。")
    return name


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    mode: str
    tls_mode: str
    url: str
    origins: frozenset[str]
    state: Path
    workspace: Path
    cert: Path | None
    key: Path | None
    dns: tuple[str, ...]
    ips: tuple[str, ...]
    open_browser: bool
    initial_password_file: Path | None
    definitions: dict[str, Path]
    runtime: object | None = None
    source_config: Path | None = None
    lab_route_profile: Path | None = None
    environment_base: Settings | None = None

    @property
    def https(self) -> bool:
        return self.url.startswith("https:")


def load_settings(args, *, cwd=None) -> Settings:
    cwd = Path(cwd) if cwd is not None else Path.cwd()
    raw = {}
    base = cwd
    if args.config:
        config = Path(args.config).absolute()
        base = config.parent
        try:
            raw = yaml.safe_load(config.read_text(encoding="utf-8"))
            if raw is None:
                raw = {}
        except (OSError, yaml.YAMLError) as exc:
            raise WebUIError(
                "WEBUI_CONFIG_INVALID", "WebUI 設定を読み込めません。"
            ) from exc
    keys = {
        "host",
        "port",
        "mode",
        "tls_mode",
        "public_url",
        "state_dir",
        "workspace",
        "tls_cert",
        "tls_key",
        "tls_dns_name",
        "tls_ip_address",
        "open_browser",
        "roles",
        "sites",
        "fabrics",
        "mappings",
        "description_rules",
        "location_rules",
        "transceiver_catalog",
        "cable_colors",
        "runtime_config",
        "lab_route_profile",
    }
    if not isinstance(raw, dict) or set(raw) - keys:
        raise WebUIError("WEBUI_CONFIG_INVALID", "WebUI 設定に未対応の項目があります。")

    def value(name, default=None):
        explicit = getattr(args, name, None)
        return explicit if explicit is not None else raw.get(name, default)

    def path(name, default=None):
        v = value(name, default)
        if v is None:
            return None
        if not isinstance(v, str) or not v:
            raise WebUIError(
                "WEBUI_CONFIG_INVALID", f"{name} は path 文字列にしてください。"
            )
        root = cwd if getattr(args, name, None) is not None or name not in raw else base
        return (root / v).absolute()

    host = value("host", "127.0.0.1")
    if not isinstance(host, str):
        raise WebUIError("WEBUI_BIND_INVALID", "host は IP 文字列にしてください。")
    if host == "localhost":
        host = "127.0.0.1"
    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        raise WebUIError(
            "WEBUI_BIND_INVALID", "--host は IP または localhost を指定してください。"
        ) from exc
    host = str(address)
    port = value("port", 11080)
    if type(port) is not int or not 1 <= port <= 65535:
        raise WebUIError("WEBUI_PORT_INVALID", "port は 1〜65535 にしてください。")
    mode, tls = value("mode", "auto"), value("tls_mode", "auto")
    if not isinstance(mode, str) or not isinstance(tls, str):
        raise WebUIError("WEBUI_CONFIG_INVALID", "mode は文字列にしてください。")
    if mode not in {"auto", "local", "shared"} or tls not in {
        "auto",
        "self-signed",
        "provided",
    }:
        raise WebUIError("WEBUI_CONFIG_INVALID", "公開 mode／TLS mode が不正です。")
    public = value("public_url")
    public_host = None
    public_port = None
    if public is not None and (not isinstance(public, str) or not public):
        raise WebUIError(
            "WEBUI_URL_INVALID", "公開 URL は空でない文字列にしてください。"
        )
    if public:
        if not isinstance(public, str) or any(ord(c) < 33 for c in public):
            raise WebUIError("WEBUI_URL_INVALID", "公開 URL は文字列にしてください。")
        try:
            parsed = urlsplit(public)
            public_host = parsed.hostname
            public_port = parsed.port
            if public_port is None:
                public_port = 443 if parsed.scheme == "https" else 80
            if (
                parsed.scheme not in {"http", "https"}
                or not public_host
                or parsed.username
                or parsed.password
                or parsed.path not in {"", "/"}
                or parsed.query
                or parsed.fragment
                or not 1 <= public_port <= 65535
            ):
                raise ValueError()
            try:
                public_address = ipaddress.ip_address(public_host)
                if public_address.is_unspecified:
                    raise ValueError()
                public_host = str(public_address)
            except ValueError:
                if ":" in public_host or public_host in {"0.0.0.0", "::"}:
                    raise
                public_host = dns_name(public_host)
        except (ValueError, TypeError) as exc:
            raise WebUIError(
                "WEBUI_URL_INVALID",
                "公開 URL は port が 1〜65535 の具体的な HTTP(S) origin にしてください。",
            ) from exc
    if address.is_unspecified and not public:
        raise WebUIError(
            "WEBUI_PUBLIC_URL_REQUIRED", "wildcard bind は --public-url が必要です。"
        )
    local_public = not public_host or public_host == "localhost"
    if public_host and not local_public:
        try:
            local_public = ipaddress.ip_address(public_host).is_loopback
        except ValueError:
            pass
    shared = not address.is_loopback or not local_public or mode == "shared"
    if mode == "local" and shared:
        raise WebUIError("WEBUI_MODE_INVALID", "local mode で外部公開はできません。")
    # Certificate/key pairs must come from the same precedence level.
    if bool(getattr(args, "tls_cert", None)) != bool(
        getattr(args, "tls_key", None)
    ) or bool(raw.get("tls_cert")) != bool(raw.get("tls_key")):
        raise WebUIError("WEBUI_TLS_PAIR", "証明書と秘密鍵は対で指定してください。")
    cert, key = path("tls_cert"), path("tls_key")
    if tls == "self-signed" and cert:
        raise WebUIError(
            "WEBUI_TLS_CONFLICT", "self-signed と明示証明書は併用できません。"
        )
    https = (
        shared
        or tls != "auto"
        or cert is not None
        or bool(public and urlsplit(public).scheme == "https")
    )
    scheme = "https" if https else "http"
    if public and urlsplit(public).scheme != scheme:
        raise WebUIError(
            "WEBUI_TLS_REQUIRED", "公開 URL と TLS の指定が矛盾しています。"
        )
    dns, ips = value("tls_dns_name", []), value("tls_ip_address", [])
    if not isinstance(dns, list) or not isinstance(ips, list):
        raise WebUIError("WEBUI_SAN_INVALID", "SAN は文字列の配列にしてください。")
    if (dns or ips) and (not https or tls == "provided" or cert):
        raise WebUIError(
            "WEBUI_SAN_INVALID", "追加 SAN は自動管理の HTTPS で指定してください。"
        )
    try:
        if any(not isinstance(v, str) for v in [*dns, *ips]):
            raise ValueError()
        dns = tuple(dns_name(v) for v in dns)
        ips = tuple(str(ipaddress.ip_address(v)) for v in ips)
        if any(ipaddress.ip_address(v).is_unspecified for v in ips):
            raise ValueError()
    except (ValueError, TypeError, AttributeError) as exc:
        raise WebUIError("WEBUI_SAN_INVALID", "SAN の DNS／IP が不正です。") from exc

    def origin(name, origin_port=port):
        netloc = f"[{name}]" if ":" in name else name
        suffix = "" if origin_port == (443 if https else 80) else f":{origin_port}"
        return f"{scheme}://{netloc}{suffix}"

    url = origin(public_host, public_port) if public_host else origin(host)
    origins = {url}
    names = {host, *dns, *ips}
    if address.is_loopback:
        names.update({"localhost", "127.0.0.1", "::1"})
    for name in names:
        if name in {"0.0.0.0", "::"}:
            continue
        origins.add(origin(name))
    browser = value("open_browser", not shared)
    if not isinstance(browser, bool):
        raise WebUIError(
            "WEBUI_CONFIG_INVALID", "open_browser は true／false にしてください。"
        )
    if not path("workspace", ".").is_dir():
        raise WebUIError(
            "WEBUI_WORKSPACE_INVALID", "workspace directory が存在しません。"
        )
    from ..runtime_config import load_runtime_config

    runtime_path = path("runtime_config")
    runtime = load_runtime_config(str(runtime_path) if runtime_path else None, cwd=cwd)
    if runtime:
        from ..runtime_locks import LockRoot

        LockRoot(runtime.root)
    lab_route_profile = path("lab_route_profile")
    if lab_route_profile and (shared or not address.is_loopback):
        raise WebUIError("WEBUI_CONFIG_INVALID", "ラボの通信試験には loopback の専用 WebUI が必要です。")
    return Settings(
        host,
        port,
        "shared" if shared else "local",
        tls,
        url,
        frozenset(origins),
        path("state_dir", ".alred/webui"),
        path("workspace", "."),
        cert,
        key,
        dns,
        ips,
        browser,
        path("initial_admin_password_file"),
        {
            n: path(n, {"location_rules": "location-rules", "transceiver_catalog": "transceiver-catalog", "cable_colors": "CableColor"}.get(n, n) + ".yaml")
            for n in ["roles", "sites", "fabrics", "mappings", "description_rules", "location_rules", "transceiver_catalog", "cable_colors"]
        },
        runtime,
        Path(args.config).absolute() if args.config else None,
        lab_route_profile,
    )
