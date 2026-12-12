"""Explicit, loss-accounted transcript prefix removal shared by offline consumers."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import re
import unicodedata

VERSION = "1.0"
MODES = ("none", "teraterm-default", "leading-bracket")
_TIMESTAMP = re.compile(r"^\[([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3})\] ")


class TranscriptPrefixError(ValueError):
    code = "VALIDATION_ERROR"

    def __init__(self, input_id: str, line: int, reason: str):
        self.line = line
        self.reason = reason
        super().__init__(f"{input_id}: line {line}: {reason}")


@dataclass(frozen=True)
class PrefixResult:
    data: bytes
    manifest: dict


def transform(raw: bytes, mode: str = "none", *, input_id: str = "input") -> PrefixResult:
    """Keep physical lines, endings and BOM; offsets refer to original UTF-8 bytes."""
    def fail(line, reason):
        raise TranscriptPrefixError(input_id, line, reason)

    if mode not in MODES:
        fail(1, "unsupported prefix mode")
    if mode == "none":
        return PrefixResult(raw, _manifest(raw, raw, mode, [], []))
    try:
        raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        fail(raw[:exc.start].count(b"\n") + 1, "invalid UTF-8")
    # Only LF and CRLF are accepted line endings; lone CR is retained as body.
    pieces = raw.split(b"\n")
    lines = [p + b"\n" for p in pieces[:-1]] + ([pieces[-1]] if pieces[-1] else [])
    output = bytearray()
    removed, mapping = [], []
    offset = 0
    for number, physical in enumerate(lines, 1):
        ending = b"\r\n" if physical.endswith(b"\r\n") else b"\n" if physical.endswith(b"\n") else b""
        body = physical[:-len(ending)] if ending else physical
        bom = 3 if number == 1 and body.startswith(b"\xef\xbb\xbf") else 0
        text = body[bom:].decode("utf-8")
        count = 0
        if text:
            if mode == "teraterm-default":
                match = _TIMESTAMP.match(text)
                if not match:
                    fail(number, "expected standard Tera Term prefix")
                try:
                    datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S.%f")
                except ValueError:
                    fail(number, "invalid timestamp")
                count = len(match.group(0).encode("utf-8"))
            else:
                close = text.find("]")
                if not text.startswith("[") or close < 0:
                    fail(number, "expected leading bracket prefix")
                content = text[1:close]
                if "[" in content or any(unicodedata.category(c).startswith("C") for c in content):
                    fail(number, "nested bracket or control character in prefix")
                end = close + 1
                if text[end:end + 1] == " ":
                    end += 1
                count = len(text[:end].encode("utf-8"))
            removed.append(dict(line=number, raw_start_byte=offset + bom,
                                raw_end_byte=offset + bom + count))
        new = body[:bom] + body[bom + count:] + ending
        mapping.append(dict(line=number, raw_start_byte=offset, raw_end_byte=offset + len(physical),
                            preprocessed_start_byte=len(output), preprocessed_end_byte=len(output) + len(new)))
        output.extend(new)
        offset += len(physical)
    if not removed:
        fail(1, "no prefix removed")
    result = bytes(output)
    return PrefixResult(result, _manifest(raw, result, mode, removed, mapping))


def _manifest(raw, result, mode, removed, mapping):
    return dict(schema_version=1, preprocessor_version=VERSION, mode=mode,
                original_sha256="sha256:" + hashlib.sha256(raw).hexdigest(),
                preprocessed_sha256="sha256:" + hashlib.sha256(result).hexdigest(),
                removed=removed, mapping=mapping)


def retain_inputs(paths, destination, mode):
    """Retain every original before preprocessing; never replace earlier evidence."""
    import json
    import os
    from pathlib import Path

    destination = Path(destination)
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    (destination / "original").mkdir(mode=0o700)
    (destination / "preprocessed").mkdir(mode=0o700)
    records = []

    def write(path, data):
        with path.open("xb") as stream:
            os.chmod(path, 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

    def publish():
        temporary = destination / ".manifest.tmp"
        write(temporary, (json.dumps(dict(schema_version=1, mode=mode,
              preprocessor_version=VERSION, inputs=records), ensure_ascii=False, indent=2) + "\n").encode())
        temporary.replace(destination / "transformation-manifest.json")

    # Do not retain input bytes in memory beyond a single file.
    for index, source in enumerate(paths, 1):
        source = Path(source)
        input_id = f"input-{index:06d}"
        with source.open("rb") as stream:
            before = os.fstat(stream.fileno())
            raw = stream.read()
            after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns) or len(raw) != after.st_size:
            raise TranscriptPrefixError(input_id, 1, "input changed while reading")
        target = destination / "original" / f"{input_id}.log"
        write(target, raw)
        records.append(dict(input_id=input_id, source=str(source), original=str(target),
                            original_relative_path=target.relative_to(destination).as_posix(),
                            original_size=len(raw), encoding="utf-8",
                            original_sha256="sha256:" + hashlib.sha256(raw).hexdigest(),
                            mtime_ns=after.st_mtime_ns, status="pending"))
    publish()
    for record in records:
        try:
            result = transform(Path(record["original"]).read_bytes(), mode, input_id=record["input_id"])
        except TranscriptPrefixError as exc:
            record.update(status="failed", error=dict(code=exc.code, line=exc.line, reason=exc.reason))
            publish()
            raise
        target = destination / "preprocessed" / f"{record['input_id']}.log"
        write(target, result.data)
        record.update(status="completed", preprocessed=str(target), transformation=result.manifest,
                      preprocessed_relative_path=target.relative_to(destination).as_posix(),
                      preprocessed_size=len(result.data), removed_lines=len(result.manifest["removed"]))
        publish()
    return records
