"""Resolve explicit path fields from restored history without source fallback."""
import os
from pathlib import Path

from .config import WebUIError


def require_archive(payload):
    if payload.get('restoration') and payload['restoration'].get('archive_available') is not True:
        raise WebUIError('WEBUI_RESTORE_DATA_UNAVAILABLE',
                         'この復元履歴の一括 ZIP は未収録または未確認です。収録済みの個別成果物を取得してください。', 410)


def resolve(payload, value):
    restoration = payload.get('restoration')
    if not restoration:
        return Path(value)
    try:
        path = Path(value)
        isolated = Path(restoration['isolated_root'])
        mappings = restoration['root_mappings']
        if (not path.is_absolute() or os.path.normpath(str(path)) != str(path)
                or not isolated.is_absolute() or not isinstance(mappings, list)
                or len(mappings) > 1001):
            raise ValueError()
        for item in mappings:
            if not isinstance(item, dict) or set(item) != {'original', 'restored'}:
                raise ValueError()
            old, new = Path(item['original']), Path(item['restored'])
            if (not old.is_absolute() or not new.is_absolute() or '..' in old.parts
                    or '..' in new.parts or not new.is_relative_to(isolated)):
                raise ValueError()
            if path.is_relative_to(new):
                return path
            if path.is_relative_to(old):
                return new/path.relative_to(old)
    except (KeyError, TypeError, ValueError):
        pass
    raise WebUIError('WEBUI_RESTORE_DATA_UNAVAILABLE',
                     'この履歴の保存先を隔離復元先へ対応付けられません。元サーバーからは読み取りません。', 410)
