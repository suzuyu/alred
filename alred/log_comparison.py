"""Fixed host-log comparison candidates, without reading log bodies."""

import shlex

from .collection_catalog import CatalogError
from .log_command_index import load


def selection(service, hostname, after, before=None, *, mode="sanitized"):
    if mode not in {"sanitized", "verbatim"}:
        raise CatalogError("COLLECTION_INDEX_INVALID", "表示方式を確認してください。")
    identity = service.device(hostname)

    def checked(record_id):
        record = service.catalog.load(record_id, verify_content=False)
        if (
            record["device_id"] != identity
            or record["kind"] != "log"
            or record["status"] != "success"
        ):
            raise CatalogError(
                "COLLECTION_INDEX_IDENTITY",
                "同じ機器の成功した収集ログを指定してください。",
            )
        return record

    right = checked(after)
    automatic = before is None
    with service.catalog.lock.guard(), service.catalog.db() as db:
        if automatic:
            row = db.execute(
                "SELECT id,at FROM records WHERE device=? AND kind='log' "
                "AND status='success' AND at < ? ORDER BY at DESC,id DESC LIMIT 1",
                (identity, right["collected_at"]),
            ).fetchone()
            before = row[0] if row else None
            if row and checked(before)["collected_at"] != row[1]:
                raise CatalogError(
                    "COLLECTION_INDEX_INTEGRITY", "履歴と記録の対応が一致しません。"
                )
        left = checked(before) if before else None
        warning = None
        commands = []
        if left:
            try:
                indices = [load(service.catalog, item) for item in (left, right)]
                if any(index is None for index in indices):
                    warning = "コマンド境界が未登録の世代があります。全文比較を利用してください。"
                else:
                    commands = sorted(
                        {c["id"] for index in indices for c in index["commands"]}
                    )

            except CatalogError:
                warning = (
                    "コマンド境界情報を検証できません。元の収集情報を確認してください。"
                )
        else:
            warning = "比較先より前に取得した成功ログがありません。比較元を個別に選択してください。"

    def summary(record):
        return {key: record[key] for key in ("id", "collected_at")} if record else None

    return dict(
        before=summary(left),
        after=summary(right),
        automatic=automatic,
        commands=commands,
        warning=warning,
        cli=(
            "cd "
            + shlex.quote(str(service.project.root))
            + " &&\n"
            + shlex.join(
                [
                    "alred",
                    "collection-index",
                    "diff",
                    "--project-dir",
                    str(service.project.root),
                    "--target-host",
                    hostname,
                    "--kind",
                    "log",
                    "--before-record",
                    left["id"],
                    "--after-record",
                    right["id"],
                    "--content",
                    mode,
                ]
            )
        )
        if left
        else None,
    )
