"""Suspend restored external integrations inside the management transaction."""
import json
import secrets

from .backup_snapshot import fail


def suspend(db, *, check=lambda:None):
    if not db.in_transaction:
        fail('外部接続の復元停止は管理復元 transaction 内で行ってください。')
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    suffix = secrets.token_hex(16)
    saved = {name:'restore_'+name+'_'+suffix for name in ('syslog_destinations','syslog_outbox','syslog_events','clab_servers','metadata')}
    check()
    # Keep exact pre-restore rows without replaying a previously queued test,
    # which normally bypasses a disabled destination's enabled flag.
    db.execute('CREATE TABLE '+saved['syslog_destinations']+' AS SELECT * FROM syslog_destinations')
    db.execute('CREATE TABLE '+saved['syslog_outbox']+' AS SELECT * FROM syslog_outbox')
    db.execute('CREATE TABLE '+saved['syslog_events']+' AS SELECT * FROM audit WHERE id IN (SELECT event_id FROM syslog_outbox)')
    destinations = db.execute('SELECT count(*) FROM syslog_destinations WHERE enabled=1').fetchone()[0]
    queued = db.execute('SELECT count(*) FROM syslog_outbox').fetchone()[0]
    db.execute('UPDATE syslog_destinations SET enabled=0,revision=revision+1')
    db.execute('DELETE FROM syslog_outbox')
    servers = 0
    if 'clab_servers' in tables:
        from .clab_servers import validate
        db.execute('CREATE TABLE '+saved['clab_servers']+' AS SELECT * FROM clab_servers')
        for row in db.execute('SELECT id,revision,config FROM clab_servers').fetchall():
            check()
            value = validate(json.loads(row['config']))
            servers += int(value['enabled'])
            value['enabled'] = False
            db.execute('UPDATE clab_servers SET revision=revision+1,config=? WHERE id=?',
                       (json.dumps(value, sort_keys=True), row['id']))
    else:
        saved.pop('clab_servers')
    reset_backup = False
    if 'metadata' in tables:
        db.execute('CREATE TABLE '+saved['metadata']+" AS SELECT * FROM metadata WHERE key='backup_policy'")
        reset_backup = bool(db.execute("SELECT 1 FROM metadata WHERE key='backup_policy'").fetchone())
        db.execute("DELETE FROM metadata WHERE key='backup_policy'")
    else:
        saved.pop('metadata')
    return dict(syslog_destinations_disabled=destinations, syslog_pending_quarantined=queued,
                clab_servers_disabled=servers, backup_destination_reset=reset_backup,
                automatic_replay=False, evidence_tables=saved)
