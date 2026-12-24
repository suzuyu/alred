"""Bounded per-destination audit outbox. Only administrators configure receivers."""

from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import ipaddress
import json
import random
import re
import secrets
import socket
import ssl
import time

from .config import WebUIError, read_private

SCHEMA = [
    "CREATE TABLE syslog_destinations (id TEXT PRIMARY KEY, config TEXT NOT NULL, revision INTEGER NOT NULL, enabled INTEGER NOT NULL, sent INTEGER NOT NULL DEFAULT 0, dropped INTEGER NOT NULL DEFAULT 0, expired INTEGER NOT NULL DEFAULT 0, last_success REAL, last_error TEXT)",
    "CREATE TABLE syslog_outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, event_id INTEGER NOT NULL REFERENCES audit(id) ON DELETE CASCADE, destination TEXT NOT NULL REFERENCES syslog_destinations(id) ON DELETE CASCADE, revision INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0, lease_until REAL NOT NULL DEFAULT 0, claim TEXT, last_error TEXT, test INTEGER NOT NULL DEFAULT 0)",
    "CREATE INDEX syslog_outbox_destination ON syslog_outbox(destination,next_at,lease_until)",
    "CREATE INDEX syslog_outbox_event ON syslog_outbox(event_id)",
]
MAX_PENDING = 100000


def enqueue(db, event_id):
    # Old schemas remain usable during startup migration; there are no receivers yet.
    row = db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
    if not row or int(row[0]) < 6:
        return
    for dest in list(
        db.execute("SELECT id,revision FROM syslog_destinations WHERE enabled=1")
    ):
        count = db.execute(
            "SELECT count(*) FROM syslog_outbox WHERE destination=?", (dest[0],)
        ).fetchone()[0]
        if count >= MAX_PENDING:
            db.execute(
                "UPDATE syslog_destinations SET dropped=dropped+1 WHERE id=?",
                (dest[0],),
            )
        else:
            db.execute(
                "INSERT INTO syslog_outbox(event_id,destination,revision) VALUES (?,?,?)",
                (event_id, *dest),
            )


def validate(config, state):
    allowed = {
        "name",
        "host",
        "port",
        "transport",
        "facility",
        "server_name",
        "ca",
        "client_cert",
        "client_key",
        "max_bytes",
    }
    if set(config) != allowed:
        raise WebUIError(
            "WEBUI_SYSLOG_INPUT", "syslog の設定項目を確認してください。", 422
        )

    if any(
        not isinstance(config[k], str)
        for k in (
            "name",
            "host",
            "transport",
            "server_name",
            "ca",
            "client_cert",
            "client_key",
        )
    ):
        raise WebUIError(
            "WEBUI_SYSLOG_INPUT", "syslog の文字列項目を確認してください。", 422
        )

    def host(value):
        if (
            not isinstance(value, str)
            or len(value) > 253
            or not value
            or any(c in value for c in "\r\n\t /@[]")
        ):
            raise WebUIError(
                "WEBUI_SYSLOG_INPUT",
                "host は DNS 名または IP アドレスにしてください。",
                422,
            )
        try:
            ipaddress.ip_address(value)
        except ValueError:
            if (
                not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", value)
                or ".." in value
            ):
                raise WebUIError("WEBUI_SYSLOG_INPUT", "host の形式が不正です。", 422)

    host(config["host"])
    if config["server_name"]:
        host(config["server_name"])
    if (
        not isinstance(config["name"], str)
        or not 1 <= len(config["name"]) <= 128
        or any(ord(c) < 32 for c in config["name"])
    ):
        raise WebUIError("WEBUI_SYSLOG_INPUT", "宛先名を確認してください。", 422)
    if (
        config["transport"] not in {"tls", "tcp", "udp"}
        or type(config["port"]) is not int
        or not 1 <= config["port"] <= 65535
        or type(config["facility"]) is not int
        or not 0 <= config["facility"] <= 7
        or type(config["max_bytes"]) is not int
        or not 1024 <= config["max_bytes"] <= 8192
    ):
        raise WebUIError(
            "WEBUI_SYSLOG_INPUT",
            "通信方式・port・facility・サイズを確認してください。",
            422,
        )
    for key in ("ca", "client_cert", "client_key"):
        if config[key]:
            certificate(state, config[key])
    if bool(config["client_cert"]) != bool(config["client_key"]):
        raise WebUIError(
            "WEBUI_SYSLOG_INPUT", "client 証明書と鍵を両方指定してください。", 422
        )
    if config["transport"] != "tls" and any(
        config[k] for k in ("server_name", "ca", "client_cert", "client_key")
    ):
        raise WebUIError(
            "WEBUI_SYSLOG_INPUT", "TLS 項目は TLS 通信だけで指定してください。", 422
        )
    return config


def certificate(state, ref):
    if not isinstance(ref, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", ref
    ):
        raise WebUIError(
            "WEBUI_SYSLOG_INPUT",
            "証明書は登録済みのファイル名で指定してください。",
            422,
        )
    parent = state / "syslog-certificates"
    if parent.is_symlink():
        raise WebUIError(
            "WEBUI_SYSLOG_INPUT", "証明書 directory の symlink は使用できません。", 422
        )
    path = parent / ref
    try:
        read_private(path, maximum=1024 * 1024)
    except OSError as exc:
        raise WebUIError(
            "WEBUI_SYSLOG_INPUT", "登録済み証明書の存在と権限を確認してください。", 422
        ) from exc
    return path


def frame(event, instance, config):
    payload = {
        "schema_version": 1,
        "instance_id": instance,
        "event_id": event["id"],
        "actor": event["actor"],
        "action": event["action"],
        "outcome": event["outcome"],
        "detail": event["detail"],
    }
    severity = (
        6
        if event["outcome"] == "success"
        else 4
        if event["outcome"]
        in {"denied", "rejected", "failure", "locked", "rate_limited"}
        else 3
    )
    timestamp = (
        datetime.fromtimestamp(event["at"], timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )
    prefix = f"<{(16 + config['facility']) * 8 + severity}>1 {timestamp} - alred-webui - audit - "

    def encode():
        return (
            prefix + json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
        ).encode("ascii")

    message = encode()
    if len(message) > config["max_bytes"]:
        del payload["detail"]
        payload["details_omitted"] = True
        message = encode()
    if len(message) > config["max_bytes"]:
        raise WebUIError("message_too_large", "syslog message exceeds receiver limit")
    return (
        message
        if config["transport"] == "udp"
        else str(len(message)).encode() + b" " + message
    )


def send(state, config, message):
    if config["transport"] == "udp":
        # A successful send is not receiver acknowledgement.
        address = socket.getaddrinfo(
            config["host"], config["port"], type=socket.SOCK_DGRAM
        )[0]
        with socket.socket(address[0], socket.SOCK_DGRAM) as conn:
            conn.settimeout(5)
            conn.sendto(message, address[4])
        return
    with socket.create_connection((config["host"], config["port"]), timeout=5) as conn:
        conn.settimeout(5)
        if config["transport"] == "tls":
            context = ssl.create_default_context(
                cafile=str(certificate(state, config["ca"])) if config["ca"] else None
            )
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            if config["client_cert"]:
                context.load_cert_chain(
                    certificate(state, config["client_cert"]),
                    certificate(state, config["client_key"]),
                )
            with context.wrap_socket(
                conn, server_hostname=config["server_name"] or config["host"]
            ) as secure:
                secure.sendall(message)
        else:
            conn.sendall(message)


def list_destinations(store, token):
    with store.transaction() as db:
        actor, failure = store._administrator(db, token, "syslog.read")
        if failure:
            raise failure
        return {
            "items": [
                {
                    **dict(row),
                    "config": json.loads(row["config"]),
                    "pending": db.execute(
                        "SELECT count(*) FROM syslog_outbox WHERE destination=?",
                        (row["id"],),
                    ).fetchone()[0],
                }
                for row in db.execute("SELECT * FROM syslog_destinations ORDER BY id")
            ]
        }


def change(store, token, body, ip):
    def operation(db, actor):
        action = body["operation"]
        ident = body.get("id")
        old = None
        if action != "create":
            old = db.execute(
                "SELECT * FROM syslog_destinations WHERE id=?", (ident,)
            ).fetchone()
            if not old:
                raise WebUIError(
                    "WEBUI_SYSLOG_NOT_FOUND", "宛先が見つかりません。", 404
                )
            if old["revision"] != body["revision"]:
                raise WebUIError(
                    "WEBUI_CONFLICT", "syslog 宛先を再取得してください。", 409
                )
        if action == "create":
            if (
                db.execute("SELECT count(*) FROM syslog_destinations").fetchone()[0]
                >= 20
            ):
                raise WebUIError("WEBUI_SYSLOG_LIMIT", "宛先は 20 件までです。", 422)
            config = validate(body["config"], store.state)
            if config["transport"] != "tls" and not body["allow_plaintext"]:
                raise WebUIError(
                    "WEBUI_SYSLOG_INPUT", "平文送信への同意が必要です。", 422
                )
            ident = secrets.token_hex(16)
            db.execute(
                "INSERT INTO syslog_destinations(id,config,revision,enabled) VALUES (?,?,1,0)",
                (ident, json.dumps(config)),
            )
        elif action == "update":
            config = validate(body["config"], store.state)
            previous = json.loads(old["config"])
            if any(
                config[k] != previous[k]
                for k in ("host", "port", "transport", "server_name")
            ):
                raise WebUIError(
                    "WEBUI_SYSLOG_INPUT",
                    "接続先や検証先の変更は新しい宛先として登録してください。",
                    422,
                )
            pending = db.execute(
                "SELECT count(*) FROM syslog_outbox WHERE destination=?", (ident,)
            ).fetchone()[0]
            if (
                body.get("expected_pending") != pending
                or db.execute(
                    "SELECT 1 FROM syslog_outbox WHERE destination=? AND lease_until>?",
                    (ident, store.clock()),
                ).fetchone()
            ):
                raise WebUIError(
                    "WEBUI_CONFLICT",
                    "送信待ちが変わったか送信中です。状況を再取得してください。",
                    409,
                )
            db.execute(
                "UPDATE syslog_destinations SET config=?,revision=revision+1 WHERE id=?",
                (json.dumps(config), ident),
            )
            db.execute(
                "UPDATE syslog_outbox SET revision=? WHERE destination=?",
                (old["revision"] + 1, ident),
            )
            return {"id": ident}, {
                "destination": ident,
                "operation": action,
                "before": previous,
                "after": config,
                "pending": pending,
            }
        elif action == "toggle":
            if old["enabled"] and not body["enabled"]:
                store.audit(
                    db,
                    actor["user_id"],
                    "syslog.disable",
                    "success",
                    json.dumps({"destination": ident, "reason": body["reason"]}),
                )
            db.execute(
                "UPDATE syslog_destinations SET enabled=?,revision=revision+1 WHERE id=?",
                (int(body["enabled"]), ident),
            )
            # Same receiver: queued records remain valid under an enable toggle.
            db.execute(
                "UPDATE syslog_outbox SET revision=? WHERE destination=?",
                (old["revision"] + 1, ident),
            )
        elif action == "delete":
            count = db.execute(
                "SELECT count(*) FROM syslog_outbox WHERE destination=?", (ident,)
            ).fetchone()[0]
            if count and not body["discard_pending"]:
                raise WebUIError(
                    "WEBUI_SYSLOG_PENDING",
                    "送信待ちがあります。待機するか破棄を明示してください。",
                    409,
                )
            if db.execute(
                "SELECT 1 FROM syslog_outbox WHERE destination=? AND lease_until>?",
                (ident, store.clock()),
            ).fetchone():
                raise WebUIError(
                    "WEBUI_CONFLICT", "送信中です。完了後に再確認してください。", 409
                )
            db.execute("DELETE FROM syslog_destinations WHERE id=?", (ident,))
            return {"id": ident, "deleted": True}, {
                "destination": ident,
                "operation": action,
                "discarded": count,
            }
        elif action == "test":
            count = db.execute(
                "SELECT count(*) FROM syslog_outbox WHERE destination=?", (ident,)
            ).fetchone()[0]
            if count >= MAX_PENDING:
                raise WebUIError(
                    "WEBUI_SYSLOG_LIMIT", "送信待ち上限に達しています。", 409
                )
            event = db.execute(
                "INSERT INTO audit(at,actor,action,outcome,detail) VALUES(?,?,?,?,?)",
                (
                    store.clock(),
                    actor["user_id"],
                    "syslog.test",
                    "success",
                    "synthetic test",
                ),
            ).lastrowid
            db.execute(
                "INSERT INTO syslog_outbox(event_id,destination,revision,test) VALUES (?,?,?,1)",
                (event, ident, old["revision"]),
            )
            return {"id": ident, "event_id": event}, {
                "destination": ident,
                "operation": action,
                "event_id": event,
            }
        return {"id": ident}, {"destination": ident, "operation": action}

    return store._admin_mutation(
        token,
        body["current_password"],
        body["reason"],
        ip,
        "syslog.configure",
        operation,
    )


def deliver_one(store, ident, transport=send):
    now = store.clock()
    claim = secrets.token_hex(16)
    with store.transaction() as db:
        destination = db.execute(
            "SELECT * FROM syslog_destinations WHERE id=?", (ident,)
        ).fetchone()
        if not destination:
            return
        job = db.execute(
            "SELECT * FROM syslog_outbox WHERE destination=? AND next_at<=? AND lease_until<=? AND (test=1 OR ?=1) ORDER BY id LIMIT 1",
            (ident, now, now, destination["enabled"]),
        ).fetchone()
        if not job:
            return
        config = json.loads(destination["config"])
        if job["revision"] != destination["revision"]:
            return
        db.execute(
            "UPDATE syslog_outbox SET claim=?,lease_until=? WHERE id=?",
            (claim, now + 120, job["id"]),
        )
        event = dict(
            db.execute("SELECT * FROM audit WHERE id=?", (job["event_id"],)).fetchone()
        )
        instance = db.execute(
            "SELECT value FROM metadata WHERE key='database_id'"
        ).fetchone()[0]
    error = None
    try:
        transport(store.state, config, frame(event, instance, config))
    except ssl.SSLError:
        error = "tls_verification_or_transport"
    except WebUIError as exc:
        error = exc.code
    except OSError:
        error = "transport_unavailable"
    with store.transaction() as db:
        if not db.execute(
            "SELECT 1 FROM syslog_outbox WHERE id=? AND claim=?", (job["id"], claim)
        ).fetchone():
            return
        if error:
            delay = min(300, 5 * 2 ** min(job["attempts"], 6)) + random.uniform(0, 1)
            db.execute(
                "UPDATE syslog_outbox SET attempts=attempts+1,next_at=?,lease_until=0,claim=NULL,last_error=? WHERE id=?",
                (store.clock() + delay, error, job["id"]),
            )
            db.execute(
                "UPDATE syslog_destinations SET last_error=? WHERE id=?", (error, ident)
            )
        else:
            db.execute("DELETE FROM syslog_outbox WHERE id=?", (job["id"],))
            db.execute(
                "UPDATE syslog_destinations SET sent=sent+1,last_success=?,last_error=NULL WHERE id=?",
                (store.clock(), ident),
            )


def dispatch(store):
    from ..runtime_capacity import inspect_capacity

    if inspect_capacity(store.state, 64 * 1024)["status"] not in {"ok", "warning"}:
        return
    now = store.clock()
    with store.read_snapshot() as db:
        ids = [
            row[0] for row in db.execute(
                """SELECT d.id FROM syslog_destinations d WHERE EXISTS (
                    SELECT 1 FROM syslog_outbox o
                    WHERE o.destination=d.id AND o.next_at<=? AND o.lease_until<=?
                      AND (o.test=1 OR d.enabled=1)
                )""",
                (now, now),
            )
        ]
    if ids:
        with ThreadPoolExecutor(max_workers=min(4, len(ids))) as pool:
            list(pool.map(lambda ident: deliver_one(store, ident), ids))


def expire(db, cutoff):
    ids = [
        r[0]
        for r in db.execute(
            "SELECT id FROM audit WHERE at<? ORDER BY at,id LIMIT 1000", (cutoff,)
        )
    ]
    if not ids:
        return
    placeholders = ",".join("?" for _ in ids)
    counts = list(
        db.execute(
            f"SELECT destination,count(*) FROM syslog_outbox WHERE event_id IN ({placeholders}) GROUP BY destination",
            ids,
        )
    )
    for ident, count in counts:
        db.execute(
            "UPDATE syslog_destinations SET expired=expired+? WHERE id=?",
            (count, ident),
        )
