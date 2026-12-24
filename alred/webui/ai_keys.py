"""Separate the ephemeral HMAC key from the versioned encryption of durable data."""

import json
import re
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .ai_store import denied, key, protected
from .config import atomic_private, private_directory


def initialize(store, db):
    folder = store.state / "ai-secret"
    private_directory(folder)
    if not (folder / "key").exists():
        if db.execute("SELECT 1 FROM ai_conversation LIMIT 1").fetchone():
            denied("AI_BUSY", 409)
        atomic_private(folder / "key", secrets.token_bytes(32))
    key(store)
    if db.execute("SELECT key_id FROM ai_control").fetchone()[0] is None:
        rotate(store, db)


def _cipher(store, ident):
    if not isinstance(ident, str) or not re.fullmatch("[0-9a-f]{32}", ident):
        denied("AI_KEY_UNAVAILABLE", 503)
    raw = protected(store, "data-" + ident, 32)
    if len(raw) != 32:
        denied("AI_KEY_UNAVAILABLE", 503)
    return AESGCM(raw)


def encrypt(store, db, aad, value):
    ident = db.execute("SELECT key_id FROM ai_control").fetchone()[0]
    nonce = secrets.token_bytes(12)
    return nonce + _cipher(store, ident).encrypt(nonce, json.dumps(value).encode(), aad)


def decrypt(store, db, aad, value):
    ident = db.execute("SELECT key_id FROM ai_control").fetchone()[0]
    try:
        return json.loads(_cipher(store, ident).decrypt(value[:12], value[12:], aad))
    except (InvalidTag, ValueError):
        denied("AI_INTEGRITY", 409)


def secret_context(provider, ref):
    return json.dumps(["provider", provider, ref]).encode()


def saved_context(subject, ident):
    return json.dumps(["saved", subject, ident]).encode()


def rotate(store, db):
    """Publish a new key ID only after all rows were re-encrypted. Keep old keys offline."""
    old = db.execute("SELECT key_id FROM ai_control").fetchone()[0]
    ident = secrets.token_hex(16)
    raw = secrets.token_bytes(32)
    atomic_private(store.state / "ai-secret" / ("data-" + ident), raw)
    target = _cipher(store, ident)
    if old:
        source = _cipher(store, old)

        def convert(value, aad):
            nonce = secrets.token_bytes(12)
            try:
                plain = source.decrypt(value[:12], value[12:], aad)
            except (InvalidTag, ValueError):
                denied("AI_INTEGRITY", 409)
            return nonce + target.encrypt(nonce, plain, aad)

        for ref, p, value in db.execute("SELECT id,provider,value FROM ai_secret"):
            db.execute(
                "UPDATE ai_secret SET value=? WHERE id=?",
                (convert(value, secret_context(p, ref)), ref),
            )
        for cid, u, value in db.execute("SELECT id,subject,body FROM ai_saved"):
            db.execute(
                "UPDATE ai_saved SET body=? WHERE id=?",
                (convert(value, saved_context(u, cid)), cid),
            )
    db.execute("UPDATE ai_control SET key_id=?", (ident,))


def credential_address(server):
    address = [
        server.kind,
        server.host,
        server.ip,
        server.port,
        server.upstream,
        server.deployment,
    ]
    # Preserve the encrypted address format of existing HTTPS credentials.
    if server.scheme == "http":
        address.extend([server.scheme, server.credential_kind])
        if server.standard_http:
            address.append("standard")
    return address


def write_credential(store, db, actor, provider, server, secret, expires):
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,4096}", secret) or expires <= store.clock():
        denied("AI_INVALID_INPUT", 422)
    ref = secrets.token_hex(16)
    address = credential_address(server)
    value = encrypt(store, db, secret_context(provider, ref), [address, secret])
    db.execute("DELETE FROM ai_secret WHERE provider=?", (provider,))
    db.execute(
        "INSERT INTO ai_secret VALUES(?,?,?,?,?,?)",
        (ref, provider, store.clock(), expires, actor, value),
    )
    return ref


def read_credential(store, db, provider, server):
    if server.credential_kind == "none":
        if server.key_ref:
            denied("AI_KEY_UNAVAILABLE", 503)
        return None
    row = db.execute(
        "SELECT value FROM ai_secret WHERE id=? AND provider=? AND expires>?",
        (server.key_ref, provider, store.clock()),
    ).fetchone()
    if not row:
        denied("AI_KEY_UNAVAILABLE", 503)
    address, secret = decrypt(
        store, db, secret_context(provider, server.key_ref), row[0]
    )
    if address != credential_address(server):
        denied("AI_KEY_UNAVAILABLE", 503)
    return secret
