"""Portable Project Config storage settings shared by CLI and Web adapters."""

from copy import deepcopy
import hashlib
import os
import stat

from .collection_catalog import CatalogError
from .project import Project, load_text, ProjectError

DEFAULT = dict(schema_version=1, git=dict(enabled=False, content="sanitized"))


def validate(value):
    if (
        not isinstance(value, dict)
        or set(value) != {"schema_version", "git"}
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or not isinstance(value["git"], dict)
        or set(value["git"]) != {"enabled", "content"}
        or type(value["git"]["enabled"]) is not bool
        or value["git"]["content"] not in ("sanitized", "verbatim")
    ):
        raise CatalogError(
            "CONFIG_STORAGE_POLICY",
            "Config 保存設定の schema・Git 有効化・保存方式を確認してください。",
        )
    return value


def read(project_dir):
    path = Project(project_dir).path("settings/config-storage.yaml")
    if not path.exists():
        return dict(document=deepcopy(DEFAULT), sha256="missing", path=str(path))
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_size > 65536
        ):
            raise CatalogError(
                "CONFIG_STORAGE_POLICY",
                "Config 保存設定は実行ユーザー所有の 64 KiB 以下の通常ファイルにしてください。",
            )
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise CatalogError("CONFIG_STORAGE_POLICY", "Config 保存設定が大きすぎます。")
    try:
        document = validate(load_text(raw.decode("utf-8")))
    except (ProjectError, UnicodeError) as exc:
        raise CatalogError(
            "CONFIG_STORAGE_POLICY", "Config 保存設定の形式を確認してください。"
        ) from exc
    return dict(
        document=document, sha256=hashlib.sha256(raw).hexdigest(), path=str(path)
    )
