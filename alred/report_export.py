"""Sanitized table serialization shared by standalone CLI and Web."""

import csv
import io
import ijson
from .collection_catalog import CatalogError
from .collection_export import sanitize_log
from .report_tables import checks, csv_rows


def safe_cell(value):
    """Sanitize before filtering: search/count must not disclose removed secrets."""
    try:
        return sanitize_log(str(value).encode(), "saved-report").decode().rstrip("\n")
    except CatalogError:
        return "[機密情報の可能性があるため非表示]"


def write_report(
    source, output, *, input_format, format, max_bytes=1024**3, check=lambda size: None
):
    if input_format not in {"health-result", "csv"} or format not in {
        "csv",
        "markdown",
    }:
        raise CatalogError(
            "COLLECTION_REPORT_INVALID", "入力・出力形式を確認してください。"
        )
    text, size, count = None, 0, 0
    try:
        if input_format == "csv":
            text = io.TextIOWrapper(source, encoding="utf-8-sig", newline="")
            rows = csv_rows(text)
            columns = next(rows, [])
            if not columns or len(columns) > 256:
                raise CatalogError(
                    "COLLECTION_REPORT_INVALID",
                    "CSV の列数は 1～256 列にしてください。",
                )
        else:
            rows = checks(source)
            columns = ["ホスト", "Profile", "チェック", "結果", "詳細"]

        def emit(values, heading=False):
            nonlocal size
            cells = []
            for value in values:
                value = str(value if value is not None else "")
                if len(value.encode()) > 1024**2:
                    raise CatalogError(
                        "COLLECTION_REPORT_LIMIT",
                        "レポートの 1 セルが 1 MiB を超えています。原本を確認してください。",
                    )
                cells.append(safe_cell(value))
            if format == "csv":
                buffer = io.StringIO(newline="")
                csv.writer(buffer, lineterminator="\n").writerow(
                    [
                        "'" + v if v.lstrip().startswith(("=", "+", "-", "@")) else v
                        for v in cells
                    ]
                )
                raw = buffer.getvalue().encode()
            else:
                escaped = [
                    v.replace("\\", "\\\\")
                    .replace("|", "\\|")
                    .replace("\r", "")
                    .replace("\n", " / ")
                    .replace("<", "&lt;")
                    .replace(">", "&gt;")
                    for v in cells
                ]
                raw = ("| " + " | ".join(escaped) + " |\n").encode()
                if heading:
                    raw += ("| " + " | ".join("---" for _ in cells) + " |\n").encode()
            size += len(raw)
            if size > max_bytes:
                raise CatalogError(
                    "COLLECTION_REPORT_LIMIT",
                    "レポートが出力上限を超えています。対象を分割してください。",
                )
            check(len(raw))
            output.write(raw)

        emit(columns, True)
        for row in rows:
            if len(row) != len(columns):
                raise CatalogError(
                    "COLLECTION_REPORT_INVALID", "レポートの列数が一致しません。"
                )
            emit(row)
            count += 1
        return dict(size=size, rows=count, format=format, sanitized=True)
    except (UnicodeError, csv.Error, ijson.JSONError) as exc:
        raise CatalogError(
            "COLLECTION_REPORT_INVALID",
            "レポートの形式が不正です。原本を確認してください。",
        ) from exc
    finally:
        if text:
            text.detach()


def run(args):
    import hashlib
    import json
    import os
    from pathlib import Path
    import stat
    import sys
    import tempfile
    from .runtime_capacity import inspect_capacity

    staging = None
    try:
        source, output = Path(args.input).absolute(), Path(args.output).absolute()
        if args.max_export_size_mib <= 0:
            raise CatalogError(
                "COLLECTION_REPORT_INVALID", "上限は正の MiB 値を指定してください。"
            )
        if any(
            p.is_symlink() for p in [source, *source.parents, output, *output.parents]
        ):
            raise CatalogError("COLLECTION_INDEX_PATH", "symlink は使用できません。")
        if output.exists():
            raise CatalogError(
                "COLLECTION_REPORT_INVALID",
                "出力先が既に存在します。別名を指定してください。",
            )
        budget = 0

        def check(size):
            nonlocal budget
            if size > budget:
                budget = max(8 * 1024**2, size + 1024**2)
                if inspect_capacity(output.parent, budget)["status"] not in {
                    "ok",
                    "warning",
                }:
                    raise CatalogError(
                        "COLLECTION_REPORT_CAPACITY",
                        "出力先の空き容量を確保してください。",
                    )
            budget -= size

        with os.fdopen(
            os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
        ) as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > 1024**3:
                raise CatalogError(
                    "COLLECTION_REPORT_INVALID",
                    "入力は 1 GiB 以下の regular file を指定してください。",
                )
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if args.expected_sha256 and args.expected_sha256 != digest:
                raise CatalogError(
                    "COLLECTION_INDEX_INTEGRITY", "入力 hash が一致しません。"
                )
            stream.seek(0)
            check(1024**2)
            with tempfile.NamedTemporaryFile(
                dir=output.parent, prefix=".report-", delete=False
            ) as target:
                staging = Path(target.name)
                result = write_report(
                    stream,
                    target,
                    input_format=args.input_format,
                    format=args.format,
                    max_bytes=args.max_export_size_mib * 1024**2,
                    check=check,
                )
                target.flush()
                os.fsync(target.fileno())
            after = os.fstat(stream.fileno())
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size,
                after.st_mtime_ns,
                after.st_ctime_ns,
            ):
                raise CatalogError(
                    "COLLECTION_INDEX_INTEGRITY", "入力が処理中に変更されました。"
                )
        os.link(staging, output)
        directory_fd = os.open(output.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        with output.open("rb") as rendered:
            result.update(
                sha256=hashlib.file_digest(rendered, "sha256").hexdigest(),
                source_sha256=digest,
            )
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except CatalogError as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    except OSError:
        print(
            "COLLECTION_REPORT_IO: 入出力の path・権限・容量を確認してください。",
            file=sys.stderr,
        )
        raise SystemExit(2) from None
    finally:
        if staging is not None:
            staging.unlink(missing_ok=True)


def add_parser(commands):
    parser = commands.add_parser(
        "report", help="Export a sanitized saved Health/CSV table"
    )
    parser.add_argument("--input", required=True)
    parser.add_argument(
        "--input-format", required=True, choices=["health-result", "csv"]
    )
    parser.add_argument("--format", choices=["csv", "markdown"], default="csv")
    parser.add_argument("--output", required=True)
    parser.add_argument("--expected-sha256")
    parser.add_argument("--max-export-size-mib", type=int, default=1024)
    parser.set_defaults(func=run)
