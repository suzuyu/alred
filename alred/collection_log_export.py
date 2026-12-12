"""Bounded-memory log sanitization preserving the shared scanner's context."""

import hashlib
import os
from pathlib import Path
import stat

from .collection_catalog import CatalogError
from .secret_scan import SecretScanLimitError
from .eos_config_secrets import scan_lines

MAX_LINE = 1024**2
MAX_LOG = 1024**3
MAX_FINDINGS = 50000


def fail(message):
    raise CatalogError("COLLECTION_EXPORT_INVALID", message)


def lines(stream, *, check=lambda: None, digest=None):
    total = 0
    checked = 0
    while raw := stream.readline(MAX_LINE + 1):
        if len(raw) > MAX_LINE:
            fail("ログの 1 行が 1 MiB を超えています。")
        total += len(raw)
        if total > MAX_LOG:
            fail("ログが 1 GiB を超えています。")
        if total - checked >= MAX_LINE:
            check()
            checked = total
        if digest is not None:
            digest.update(raw)
        try:
            yield from raw.decode("utf-8").splitlines()
        except UnicodeError as exc:
            raise CatalogError(
                "COLLECTION_EXPORT_INVALID", "ログが UTF-8 ではありません。"
            ) from exc
    check()


def scan(stream, *, check=lambda: None, digest=None):
    try:
        return scan_lines(
            lines(stream, check=check, digest=digest),
            artifact_id="saved-log",
            path="saved-log",
            diff_prefixes=True,
            rename_shared_rules=False,
            max_findings=MAX_FINDINGS,
        )
    except SecretScanLimitError as exc:
        raise CatalogError(
            "COLLECTION_EXPORT_INVALID", "ログの秘密値検出件数が上限を超えています。"
        ) from exc


def sanitize_file(
    source, target, expected_sha256, *, expected_size=None, check=lambda: None
):
    source, target = Path(source), Path(target)
    if any(path.is_symlink() for path in (source, *source.parents)):
        fail("ログ原本の symlink は使用できません。")
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        original = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(original.st_mode)
            or original.st_uid != os.getuid()
            or original.st_size > MAX_LOG
            or expected_size is not None
            and original.st_size != expected_size
        ):
            fail("ログ原本の形式・所有者・サイズを確認してください。")
        digest = hashlib.sha256()
        findings = scan(stream, check=check, digest=digest)
        if digest.hexdigest() != expected_sha256:
            fail("ログ原本の hash が一致しません。")
        if any(finding.confidence != "high" for finding in findings):
            fail("ログに判別できない秘密値候補があります。")
        starts = {finding.line: finding for finding in findings}
        stream.seek(0)
        digest = hashlib.sha256()
        fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        with os.fdopen(fd, "w+b") as output:
            skip_until, last_content = 0, 0
            for number, line in enumerate(lines(stream, check=check, digest=digest), 1):
                if number <= skip_until:
                    continue
                finding = starts.get(number)
                if finding:
                    line = "! REDACTED " + finding.rule_id
                    skip_until = finding.end_line or finding.line
                raw = line.encode("utf-8")
                if line.rstrip():
                    last_content = output.tell() + len(line.rstrip().encode("utf-8"))
                output.write(raw + b"\n")
                if output.tell() > MAX_LOG:
                    fail("秘密値除去版ログが 1 GiB を超えています。")
            if digest.hexdigest() != expected_sha256:
                fail("処理中にログ原本が変更されました。")
            output.seek(last_content)
            output.truncate()
            output.write(b"\n")
            output.flush()
            output.seek(0)
            if scan(output, check=check):
                fail("秘密値除去版ログの再検証に失敗しました。")
            os.fsync(output.fileno())
        final = os.fstat(stream.fileno())
        if (original.st_size, original.st_mtime_ns, original.st_ctime_ns) != (
            final.st_size,
            final.st_mtime_ns,
            final.st_ctime_ns,
        ):
            fail("処理中にログ原本が変更されました。")
    return target.stat().st_size
