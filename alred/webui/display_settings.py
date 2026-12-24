"""Server-wide branding with optimistic updates and atomic, summarized audit."""
import base64
import hashlib
import json
import unicodedata

from .config import WebUIError
from .favicon import normalized_png, preset

DEFAULT = {
    'revision': 1,
    'header_display_name': 'alred',
    'header_text_color': 'auto',
    'header_font_size': 26,
    'favicon_preset': 'a-red',
}


def read(db):
    row = db.execute("SELECT value FROM metadata WHERE key='display-settings'").fetchone()
    return dict(DEFAULT, **(json.loads(row[0]) if row else {}))


def public(value):
    return {**{key: value[key] for key in DEFAULT}, 'favicon_url': f"/favicon.ico?v={value['revision']}"}


def summary(value):
    result = public(value)
    if value.get('favicon_png'):
        raw = base64.b64decode(value['favicon_png'])
        result.update(favicon_sha256=hashlib.sha256(raw).hexdigest(), favicon_bytes=len(raw))
    return result


def branding(store):
    """Only non-secret UI identity is available before authentication."""
    with store.read_snapshot() as db:
        return public(read(db))


def image(store):
    with store.read_snapshot() as db:
        value = read(db)
    if value['favicon_preset'] == 'custom':
        return base64.b64decode(value['favicon_png']), 'image/png'
    return preset(value['favicon_preset']), 'image/svg+xml'


def view(store, token):
    with store.read_snapshot() as db:
        _, failure = store._session(db, token, readonly=True)
        if failure:
            raise failure
        return public(read(db))


def save(store, token, body, ip):
    name = body.header_display_name.strip()
    if not 1 <= len(name) <= 40 or any(unicodedata.category(c) in {'Cc', 'Cf', 'Cs', 'Zl', 'Zp'} for c in name):
        raise WebUIError('WEBUI_INPUT_INVALID', '表示名は改行・制御文字を含まない 1～40 文字にしてください。', 422)

    def operation(db, actor):
        before = read(db)
        if before['revision'] != body.revision:
            raise WebUIError('WEBUI_CONFLICT', '表示設定が更新されています。再取得してください。', 409)
        updated = dict(before, revision=before['revision'] + 1, header_display_name=name)
        fields = body.model_dump(exclude_unset=True)
        for key in ('header_text_color', 'header_font_size', 'favicon_preset'):
            if key in fields:
                if fields[key] is None:
                    raise WebUIError('WEBUI_INPUT_INVALID', '表示設定の値を指定してください。', 422)
                updated[key] = fields[key]
        encoded = fields.get('favicon_png')
        if encoded is not None:
            if updated['favicon_preset'] != 'custom':
                raise WebUIError('WEBUI_INPUT_INVALID', '画像アップロードを選択してください。', 422)
            updated['favicon_png'] = base64.b64encode(normalized_png(encoded)).decode('ascii')
        if updated['favicon_preset'] == 'custom':
            if not updated.get('favicon_png'):
                raise WebUIError('WEBUI_INPUT_INVALID', 'favicon の画像を選択してください。', 422)
        else:
            preset(updated['favicon_preset'])
            updated.pop('favicon_png', None)
        db.execute("INSERT INTO metadata VALUES ('display-settings',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(updated),))
        return public(updated), dict(before=summary(before), after=summary(updated))
    return store._admin_mutation(token, body.current_password, body.reason, ip, 'display.settings.update', operation)
