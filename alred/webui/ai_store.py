"""Management DB schema 12. No grant, model, key or external service by default."""

import json
import secrets
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag
from .config import WebUIError, read_private

BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_settings(id INTEGER PRIMARY KEY CHECK(id=1),chat INTEGER NOT NULL DEFAULT 0,mcp INTEGER NOT NULL DEFAULT 0,pat_days INTEGER NOT NULL DEFAULT 30,revision INTEGER NOT NULL DEFAULT 1,budget INTEGER NOT NULL DEFAULT 0);
INSERT OR IGNORE INTO ai_settings(id) VALUES(1);
CREATE TABLE IF NOT EXISTS ai_policy(subject TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, project TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE, scope TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE, expires REAL NOT NULL, revision INTEGER NOT NULL, permissions TEXT NOT NULL, PRIMARY KEY(subject,project,scope));
CREATE TABLE IF NOT EXISTS ai_provider(id TEXT PRIMARY KEY,revision INTEGER NOT NULL,enabled INTEGER NOT NULL DEFAULT 0,config TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ai_model(id TEXT PRIMARY KEY,provider TEXT NOT NULL REFERENCES ai_provider(id),revision INTEGER NOT NULL,enabled INTEGER NOT NULL DEFAULT 0,config TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ai_client(id TEXT PRIMARY KEY,subject TEXT NOT NULL,project TEXT NOT NULL,scope TEXT NOT NULL,label TEXT NOT NULL,kind TEXT NOT NULL,tools TEXT NOT NULL,expires REAL,enabled INTEGER NOT NULL DEFAULT 0,revision INTEGER NOT NULL DEFAULT 1, UNIQUE(subject,label));
CREATE TABLE IF NOT EXISTS ai_token(id TEXT PRIMARY KEY,client TEXT NOT NULL REFERENCES ai_client(id),digest TEXT UNIQUE NOT NULL,issued REAL NOT NULL,expires REAL NOT NULL,kind TEXT NOT NULL,binding TEXT NOT NULL,revoked REAL,last_used REAL,request_key TEXT NOT NULL,UNIQUE(client,request_key));
CREATE UNIQUE INDEX IF NOT EXISTS ai_active_token ON ai_token(client) WHERE revoked IS NULL;
CREATE TABLE IF NOT EXISTS ai_conversation(id TEXT PRIMARY KEY,subject TEXT NOT NULL,project TEXT NOT NULL,scope TEXT NOT NULL,session TEXT NOT NULL,purpose TEXT NOT NULL,model TEXT NOT NULL,revision INTEGER NOT NULL DEFAULT 1,binding TEXT NOT NULL,expires REAL NOT NULL,request_key TEXT NOT NULL,selection BLOB NOT NULL,UNIQUE(subject,request_key));
CREATE TABLE IF NOT EXISTS ai_preview(id TEXT PRIMARY KEY,conversation TEXT NOT NULL REFERENCES ai_conversation(id) ON DELETE CASCADE,revision INTEGER NOT NULL,expires REAL NOT NULL,body BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS ai_turn(id TEXT PRIMARY KEY,conversation TEXT NOT NULL REFERENCES ai_conversation(id) ON DELETE CASCADE,request_key TEXT NOT NULL,preview TEXT NOT NULL UNIQUE,body BLOB NOT NULL,answer BLOB, UNIQUE(conversation,request_key));
CREATE TABLE IF NOT EXISTS ai_usage(turn TEXT NOT NULL,step INTEGER NOT NULL,subject TEXT NOT NULL,model TEXT NOT NULL,provider TEXT NOT NULL,at REAL NOT NULL,tokens INTEGER NOT NULL,cost INTEGER NOT NULL,state TEXT NOT NULL,PRIMARY KEY(turn,step));
CREATE INDEX IF NOT EXISTS ai_usage_time ON ai_usage(at);
CREATE TABLE IF NOT EXISTS ai_request_log(id TEXT PRIMARY KEY,subject TEXT NOT NULL,client TEXT,at REAL NOT NULL,operation TEXT NOT NULL,outcome TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ai_request_time ON ai_request_log(at);
CREATE TRIGGER IF NOT EXISTS ai_end_session AFTER DELETE ON sessions
 BEGIN DELETE FROM ai_conversation WHERE session=OLD.id; END;
CREATE TRIGGER IF NOT EXISTS ai_end_policy AFTER DELETE ON ai_policy
 BEGIN UPDATE ai_token SET revoked=CAST(strftime('%s','now') AS INTEGER) WHERE revoked IS NULL AND client IN
 (SELECT id FROM ai_client WHERE subject=OLD.subject AND project=OLD.project AND scope=OLD.scope);
 DELETE FROM ai_conversation WHERE subject=OLD.subject AND project=OLD.project AND scope=OLD.scope; END;
CREATE TRIGGER IF NOT EXISTS ai_change_policy AFTER UPDATE ON ai_policy
 BEGIN UPDATE ai_token SET revoked=CAST(strftime('%s','now') AS INTEGER) WHERE revoked IS NULL AND client IN
 (SELECT id FROM ai_client WHERE subject=OLD.subject AND project=OLD.project AND scope=OLD.scope); END;
CREATE TRIGGER IF NOT EXISTS ai_stop_mcp AFTER UPDATE OF mcp,pat_days ON ai_settings
 BEGIN UPDATE ai_token SET revoked=CAST(strftime('%s','now') AS INTEGER) WHERE revoked IS NULL AND
 (NEW.mcp=0 OR (kind='pat' AND expires-issued>NEW.pat_days*86400)); END;
CREATE TRIGGER IF NOT EXISTS ai_stop_chat AFTER UPDATE OF chat ON ai_settings WHEN NEW.chat=0
 BEGIN DELETE FROM ai_conversation; END;
CREATE TRIGGER IF NOT EXISTS ai_change_roles AFTER DELETE ON grants
 BEGIN UPDATE ai_token SET revoked=CAST(strftime('%s','now') AS INTEGER) WHERE revoked IS NULL AND client IN
 (SELECT id FROM ai_client WHERE subject=OLD.user_id); END;
"""


MANAGEMENT = """
CREATE TABLE IF NOT EXISTS ai_control(id INTEGER PRIMARY KEY CHECK(id=1),limits TEXT NOT NULL DEFAULT '{}',key_id TEXT);
INSERT OR IGNORE INTO ai_control(id) VALUES(1);
CREATE TABLE IF NOT EXISTS ai_group(id TEXT PRIMARY KEY,name TEXT NOT NULL UNIQUE,members TEXT NOT NULL,revision INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS ai_secret(id TEXT PRIMARY KEY,provider TEXT NOT NULL UNIQUE REFERENCES ai_provider(id) ON DELETE CASCADE,updated REAL NOT NULL,expires REAL NOT NULL,actor TEXT NOT NULL,value BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS ai_saved(id TEXT PRIMARY KEY,subject TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,project TEXT NOT NULL,scope TEXT NOT NULL,model TEXT NOT NULL,purpose TEXT NOT NULL,created REAL NOT NULL,expires REAL NOT NULL,revision INTEGER NOT NULL,body BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS ai_saved_owner ON ai_saved(subject,expires);
CREATE TABLE IF NOT EXISTS ai_activity(id TEXT PRIMARY KEY,subject TEXT NOT NULL,project TEXT NOT NULL,at REAL NOT NULL,channel TEXT NOT NULL,operation TEXT NOT NULL,outcome TEXT NOT NULL,provider TEXT,model TEXT,detail TEXT NOT NULL,elapsed INTEGER);
CREATE INDEX IF NOT EXISTS ai_activity_owner ON ai_activity(subject,at);
CREATE INDEX IF NOT EXISTS ai_activity_time ON ai_activity(at);
CREATE TABLE IF NOT EXISTS ai_meter(turn TEXT NOT NULL,step INTEGER NOT NULL,project TEXT NOT NULL,rate INTEGER NOT NULL,price_version TEXT NOT NULL,input INTEGER,output INTEGER,maximum INTEGER NOT NULL,PRIMARY KEY(turn,step),FOREIGN KEY(turn,step) REFERENCES ai_usage(turn,step) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS ai_daily(day TEXT NOT NULL,subject TEXT NOT NULL,project TEXT NOT NULL,provider TEXT NOT NULL,model TEXT NOT NULL,channel TEXT NOT NULL,outcome TEXT NOT NULL,metrics TEXT NOT NULL,PRIMARY KEY(day,subject,project,provider,model,channel,outcome));
CREATE TABLE IF NOT EXISTS ai_synthetic(project TEXT NOT NULL,job TEXT PRIMARY KEY,generation TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ai_usage_owner ON ai_usage(subject,at);
CREATE INDEX IF NOT EXISTS ai_usage_provider ON ai_usage(provider,at);
CREATE INDEX IF NOT EXISTS ai_usage_model ON ai_usage(model,at);
"""
# Kept across isolated restores alongside the meter, without question content.
METER_TERMS = """CREATE TABLE IF NOT EXISTS ai_meter_terms(
    turn TEXT NOT NULL, step INTEGER NOT NULL, input_limit INTEGER NOT NULL,
    prices TEXT, cached INTEGER, PRIMARY KEY(turn,step),
    FOREIGN KEY(turn,step) REFERENCES ai_meter(turn,step) ON DELETE CASCADE);"""
SCHEMA = BASE_SCHEMA + MANAGEMENT + METER_TERMS


def meter_terms(db, tid, step):
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ai_meter_terms'"
    ).fetchone():
        return db.execute(
            "SELECT input_limit,prices,cached FROM ai_meter_terms WHERE turn=? AND step=?",
            (tid, step),
        ).fetchone()


def _install(db, script):
    import sqlite3

    statement = ""
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ""
    if statement.strip():
        raise ValueError("Incomplete schema")


def migrate_management(db):
    _install(db, MANAGEMENT)
    # v11 had no attestation for the downstream route. Keep IDs and accounting.
    db.execute("UPDATE ai_settings SET chat=0,mcp=0,revision=revision+1")
    db.execute("UPDATE ai_provider SET enabled=0,revision=revision+1")
    db.execute("UPDATE ai_model SET enabled=0,revision=revision+1")
    db.execute("UPDATE ai_usage SET state='unknown' WHERE state='reserved'")
    db.execute("DELETE FROM ai_policy")


def migrate(db):
    _install(db, BASE_SCHEMA)
    if db.execute(
        "SELECT chat OR mcp OR budget FROM ai_settings WHERE id=1"
    ).fetchone()[0]:
        raise ValueError("Unexpected enabled policy in legacy database")


def scrub(db):
    """Invalidate all transient data in an isolated copy, never the source."""
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='ai_settings'"
    ).fetchone():
        return
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='ai_control'").fetchone():
        db.execute(
            "DELETE FROM metadata WHERE key IN ('ai_auto_save','ai_history_limits') OR key GLOB 'ai_history_route:*' OR key GLOB 'ai_time:*'"
        )
        db.execute("DELETE FROM ai_saved")
        db.execute("DELETE FROM ai_secret")
        db.execute("DELETE FROM ai_group")
        db.execute("DELETE FROM ai_activity")
        db.execute("DELETE FROM ai_synthetic")
        db.execute("UPDATE ai_control SET limits='{}',key_id=NULL")
    db.execute("DELETE FROM ai_turn")
    db.execute("DELETE FROM ai_preview")
    db.execute("DELETE FROM ai_conversation")
    db.execute("DELETE FROM ai_token")
    db.execute("DELETE FROM ai_client")
    db.execute("DELETE FROM ai_policy")
    db.execute("DELETE FROM ai_model")
    db.execute("DELETE FROM ai_provider")
    db.execute("DELETE FROM ai_request_log")
    db.execute("UPDATE ai_settings SET chat=0,mcp=0,budget=0,revision=revision+1")
    db.execute("UPDATE ai_usage SET state='unknown' WHERE state='reserved'")


def denied(code="AI_DENIED", status=403):
    messages = {
        "AI_CONNECT_FAILED": "推論先に接続できません。サーバーの起動状態と接続先を確認してください。",
        "AI_TLS_FAILED": "推論先との TLS 接続に失敗しました。証明書とホスト名を確認してください。",
        "AI_SEND_UNCERTAIN": "要求の送信中に通信が途切れました。再送前に推論先の記録を確認してください。",
        "AI_RECEIVE_INTERRUPTED": "推論先の応答を最後まで受信できませんでした。再送前に推論先の記録を確認してください。",
        "AI_DISCLOSURE_DENIED": "送信できない入力です。ログ、識別子、秘密情報や実行指示を除いて質問してください。",
        "AI_LIMIT": "入力または利用枠の上限を超えました。対象を絞るか管理者に利用枠を確認してください。",
        "AI_BUSY": "処理中の要求があります。完了後に再確認してください。",
        "AI_NARROW_SCOPE": "件数または処理時間の上限を超えました。対象の少ない保存結果を選ぶか、検索条件を絞ってください。",
        "AI_UNSUPPORTED_RESULT": "この形式は対象外です。保存済みの正常性確認結果を選択してください。",
        "AI_RESULT_UNAVAILABLE": "この範囲で参照できる収集結果がありません。収集の成否、保存状態と閲覧範囲を確認してください。",
        "AI_INCOMPLETE": "比較できる共通項目がありません。同じ Fabric・機器・検査・判定版の結果を選んでください。",
        "AI_NO_ROWS": "判定行がありません。別の保存結果を選んでください。",
        "AI_INVALID_RESULT": "保存結果の形式を確認できません。元の収集結果を確認してください。",
        "AI_STALE": "対象、権限または期限が変わりました。対象を選び直してください。",
        "MANUAL_UNAVAILABLE": "同じ版の公開資料を確認できません。管理者に確認してください。",
        "AI_NOT_FOUND": "会話の期限または利用範囲を確認してください。",
    }
    raise WebUIError(
        code,
        messages.get(code, "AI の権限・対象・期限と利用条件を確認してください。"),
        status,
    )


def protected(store, name, maximum):
    from .config import private_directory

    try:
        folder = store.state / "ai-secret"
        if not folder.is_dir():
            denied()
        private_directory(folder)
        return read_private(folder / name, maximum=maximum, single_link=True)
    except (OSError, ValueError, WebUIError):
        denied("AI_KEY_UNAVAILABLE", 503)


def key(store):
    try:
        raw = protected(store, "key", 32)
    except (OSError, ValueError, WebUIError):
        denied("AI_KEY_UNAVAILABLE", 503)
    if len(raw) != 32:
        denied("AI_KEY_UNAVAILABLE", 503)
    return raw


def seal(store, context, value):
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key(store)).encrypt(
        nonce, json.dumps(value, sort_keys=True).encode(), context.encode()
    )


def unseal(store, context, value):
    try:
        return json.loads(
            AESGCM(key(store)).decrypt(value[:12], value[12:], context.encode())
        )
    except (InvalidTag, ValueError):
        denied("AI_INTEGRITY", 409)
