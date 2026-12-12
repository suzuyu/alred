"""Pure binding and same-session location checks for generated forward Config."""

import re

from .collection_catalog import CatalogError, sha
from .location_codec import extract, valid_value
from .managed_config import nxos_cli_error


class LocationConfigError(CatalogError):
    mutation_not_started = False


def fail(message):
    raise LocationConfigError("LOCATION_CONFIG_DRIFT", message)


def bind(document, hostname, commands, *, device_id=None):
    if (
        not isinstance(document, dict)
        or document.get("schema_version") != 1
        or document.get("kind") != "LocationConfigPlan"
    ):
        fail("location 計画の形式が不正です。生成し直してください。")
    changes, files = document.get("changes"), document.get("files")
    if not isinstance(changes, list) or not isinstance(files, dict):
        fail("生成済み location 計画と Config hash が必要です。")
    names = [r.get("hostname") for r in changes if isinstance(r, dict)]
    if (
        len(names) != len(changes)
        or any(not isinstance(n, str) for n in names)
        or len(names) != len(set(names))
    ):
        fail("location 計画の対象ホストが不正です。")
    change = next((r for r in changes if r["hostname"] == hostname), None)
    if not change or change.get("changed") is not True:
        fail("選択ホストに location の変更がありません。")
    if (
        not isinstance(change.get("device_id"), str)
        or not change["device_id"]
        or (device_id is not None and change["device_id"] != device_id)
    ):
        fail("生成元と現在の機器 ID が一致しません。")
    if not {"before", "after"} <= set(change):
        fail("変更前後の location 値が必要です。")
    for key in ("before", "after"):
        value = change.get(key)
        if key == "before" and value is None:
            continue
        if (
            not isinstance(value, str)
            or not valid_value(value)
            or not re.fullmatch(r"[A-Za-z0-9 _./:@()+,-]{1,255}", value)
        ):
            fail("location 計画値を安全に投入・復元できません。")
    line = "snmp-server location " + change["after"]
    if commands != [line] or files.get(f"config/{hostname}.cfg") != sha(
        (line + "\n").encode()
    ):
        fail(
            "投入 Config と生成元が一致しません。余分なコマンドを含めず再生成してください。"
        )
    return dict(change)


def check_output(output, hostname, expected):
    if not isinstance(output, str) or nxos_cli_error(output):
        fail("running Config を確認できません。投入・保存は継続しません。")
    if not re.search(r"^version[ \t]+\S+", output, re.M) or re.findall(
        r"^hostname[ \t]+([^\s]+)[ \t]*\r?$", output, re.M
    ) != [hostname]:
        fail("取得した Config のホスト名・NX-OS version を確認できません。")
    actual = extract(output)
    if actual["status"] not in {"unset", "pending"} or len(actual["line_numbers"]) > 1:
        fail("現在の location が不明・重複しています。再収集してください。")
    if actual["value"] != expected:
        fail(
            "現在の location が計画値と一致しません。変更前後を確認して再計画してください。"
        )
    return dict(
        value=actual["value"], config_sha256=sha(output.encode()), status="MATCH"
    )


def check_connection(connection, hostname, expected):
    output = connection.send_command(
        "show running-config", read_timeout=120, strip_prompt=True, strip_command=True
    )
    return check_output(output, hostname, expected)


def read(path):
    from pathlib import Path
    import os
    import stat
    import yaml
    from .evidence_yaml import load_manifest

    path = Path(path).absolute()
    if any(p.is_symlink() for p in (path, *path.parents)):
        fail("location 計画に symlink は使用できません。")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                fail("location 計画は通常ファイルにしてください。")
            raw = stream.read(4 * 1024**2 + 1)
        if len(raw) > 4 * 1024**2:
            fail("location 計画は 4 MiB 以下にしてください。")
        return load_manifest(raw)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise CatalogError(
            "LOCATION_CONFIG_DRIFT",
            "location 計画の形式・保存先・読取権限を確認してください。",
        ) from exc
