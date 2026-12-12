"""Local certificate management; never downgrades a failed TLS configuration."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import ipaddress
import json
from pathlib import Path
import secrets
import ssl
import stat
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .config import (
    Settings,
    WebUIError,
    atomic_private,
    private_directory,
    read_private,
)


def certificate(path: Path):
    if (
        path.is_symlink()
        or not stat.S_ISREG(path.stat().st_mode)
        or path.stat().st_size > 131072
    ):
        raise WebUIError(
            "WEBUI_TLS_INVALID", "証明書は上限内の regular file にしてください。"
        )
    return x509.load_pem_x509_certificate(path.read_bytes())


def names(cert):
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    return set(san.get_values_for_type(x509.DNSName)), {
        str(v) for v in san.get_values_for_type(x509.IPAddress)
    }


def fingerprint(cert):
    return cert.fingerprint(hashes.SHA256()).hex()


def matching(cert, key):
    fmt = serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    return cert.public_key().public_bytes(*fmt) == key.public_key().public_bytes(*fmt)


def validate_pair(cert_path, key_path):
    cert = certificate(cert_path)
    key = serialization.load_pem_private_key(
        read_private(key_path, 32768), password=None
    )
    if not matching(cert, key):
        raise WebUIError("WEBUI_TLS_MISMATCH", "証明書と秘密鍵が一致しません。")
    return cert, key


def generate(key, dns, ips, now):
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "alred WebUI")])
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName(v) for v in sorted(dns)]
                + [x509.IPAddress(ipaddress.ip_address(v)) for v in sorted(ips)]
            ),
            critical=False,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .sign(key, hashes.SHA256())
    )


def recover(directory):
    journal = directory / "pending.json"
    if not journal.exists():
        return
    data = json.loads(read_private(journal))
    generation = data.get("generation", "")
    if (
        not isinstance(generation, str)
        or len(generation) != 32
        or any(c not in "0123456789abcdef" for c in generation)
    ):
        raise WebUIError("WEBUI_TLS_RECOVERY", "TLS journal が不正です。")
    stage = directory / generation
    private_directory(stage)
    cert, key = validate_pair(stage / "server.crt", stage / "server.key")
    metadata = json.loads(read_private(stage / "managed.json"))
    if fingerprint(cert) != metadata.get("fingerprint"):
        raise WebUIError("WEBUI_TLS_RECOVERY", "TLS generation の検証に失敗しました。")
    for filename in ["server.key", "server.crt", "managed.json"]:
        atomic_private(directory / filename, read_private(stage / filename, 131072))
    journal.unlink()
    for filename in ["server.key", "server.crt", "managed.json"]:
        (stage / filename).unlink()
    stage.rmdir()


def prepare_tls(settings: Settings, now=None):
    if not settings.https:
        return None, None, None
    now = now or datetime.now(timezone.utc)
    directory = settings.state / "tls"
    private_directory(directory)
    explicit = settings.cert is not None
    cert_path = settings.cert or directory / "server.crt"
    key_path = settings.key or directory / "server.key"
    metadata_path = directory / "managed.json"
    try:
        if not explicit:
            recover(directory)
        present = [p.exists() or p.is_symlink() for p in [cert_path, key_path]]
        managed = not explicit and metadata_path.exists()
        if any(present) != all(present) or managed and not all(present):
            raise WebUIError(
                "WEBUI_TLS_INCOMPLETE",
                "TLS file が一部欠損しています。復旧が必要です。",
            )
        dns = {"localhost", *settings.dns}
        ips = {"127.0.0.1", "::1", *settings.ips}
        bind = ipaddress.ip_address(settings.host)
        if not bind.is_unspecified:
            ips.add(str(bind))
        public_host = urlsplit(settings.url).hostname
        try:
            ips.add(str(ipaddress.ip_address(public_host)))
        except ValueError:
            dns.add(public_host)
        cert = key = None
        old = None
        if all(present):
            cert, key = validate_pair(cert_path, key_path)
            old = fingerprint(cert)
            if managed:
                meta = json.loads(read_private(metadata_path))
                if meta.get("fingerprint") != old or meta.get("schema_version") != 1:
                    raise WebUIError(
                        "WEBUI_TLS_MISMATCH", "TLS 管理記録が証明書と一致しません。"
                    )
            if cert.not_valid_before_utc > now:
                raise WebUIError(
                    "WEBUI_TLS_CLOCK",
                    "証明書の有効開始前です。時刻を確認してください。",
                )
        if explicit or settings.tls_mode == "provided" or (cert and not managed):
            if settings.tls_mode == "self-signed":
                raise WebUIError(
                    "WEBUI_TLS_OWNERSHIP",
                    "手動配置の証明書は自動管理へ取り込めません。",
                )
            if not cert or cert.not_valid_after_utc <= now:
                raise WebUIError(
                    "WEBUI_TLS_EXPIRED",
                    "配置済み証明書がありません、または期限切れです。",
                )
            actual_dns, actual_ips = names(cert)
            try:
                valid = str(ipaddress.ip_address(public_host)) in actual_ips
            except ValueError:
                valid = any(
                    public_host.lower() == n.lower()
                    or n.startswith("*.")
                    and public_host.count(".") == n.count(".")
                    and public_host.lower().endswith(n[1:].lower())
                    for n in actual_dns
                )
            if not valid:
                raise WebUIError(
                    "WEBUI_TLS_SAN", "公開 URL が証明書の SAN にありません。"
                )
        else:
            actual_dns, actual_ips = names(cert) if cert else (set(), set())
            renew = (
                not cert
                or not dns <= actual_dns
                or not ips <= actual_ips
                or cert.not_valid_after_utc <= now + timedelta(days=30)
            )
            if renew:
                key = key or rsa.generate_private_key(
                    public_exponent=65537, key_size=3072
                )
                cert = generate(key, dns | actual_dns, ips | actual_ips, now)
                generation = secrets.token_hex(16)
                stage = directory / generation
                private_directory(stage)
                atomic_private(
                    stage / "server.key",
                    key.private_bytes(
                        serialization.Encoding.PEM,
                        serialization.PrivateFormat.PKCS8,
                        serialization.NoEncryption(),
                    ),
                )
                atomic_private(
                    stage / "server.crt", cert.public_bytes(serialization.Encoding.PEM)
                )
                atomic_private(
                    stage / "managed.json",
                    json.dumps(
                        {
                            "schema_version": 1,
                            "fingerprint": fingerprint(cert),
                            "previous_fingerprint": old,
                            "created_at": now.isoformat(),
                        }
                    ).encode(),
                )
                atomic_private(
                    directory / "pending.json",
                    json.dumps({"generation": generation}).encode(),
                )
                recover(directory)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert_path, key_path)
        return cert_path, key_path, fingerprint(cert)
    except WebUIError:
        raise
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        x509.ExtensionNotFound,
        ssl.SSLError,
    ) as exc:
        raise WebUIError(
            "WEBUI_TLS_INVALID",
            "TLS file の読込・検証・生成に失敗しました。配置と権限を確認してください。",
        ) from exc
