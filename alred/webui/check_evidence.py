"""Resolve a check's sources strictly within its verified published manifest."""

import codecs
from pathlib import Path
import ijson

from .config import WebUIError
from .artifact_views import resolve, verified, invalid, TEXT_BYTES


def _sources(jobs, token, ident, artifact_id, index, generation=None):
    _, _, manifest, entry, path = resolve(jobs, token, ident, artifact_id)
    if generation is not None and generation != entry["sha256"]:
        raise WebUIError("WEBUI_FINDINGS_STALE", "保存結果を選び直してください。", 409)
    if path.name != "health-result.json":
        invalid("正常性確認の結果を選択してください。")
    refs, current, number, found = [], None, -1, False
    clipped = False
    with verified(jobs, token, ident, path, entry) as stream:
        for prefix, event, value in ijson.parse(stream):
            if prefix == "checks.item" and event == "start_map":
                number += 1
                found |= number == index
            if number != index:
                continue
            if prefix == "checks.item.evidence.item" and event == "start_map":
                current = {}
            elif current is not None and prefix.startswith(
                "checks.item.evidence.item."
            ):
                key = prefix.removeprefix("checks.item.evidence.item.")
                if (
                    key in {"file", "sha256", "command", "parse_status"}
                    and event == "string"
                ):
                    current[key] = value[:4096]
                elif (
                    key
                    in {
                        "start_line",
                        "end_line",
                        "output_start_line",
                        "output_end_line",
                    }
                    and event == "number"
                    and type(value) is int
                    and value > 0
                ):
                    current[key] = value
            elif (
                prefix == "checks.item.evidence.item"
                and event == "end_map"
                and current is not None
            ):
                if len(refs) < 64:
                    refs.append(current)
                else:
                    clipped = True
                current = None
    if not found:
        invalid("対象のチェックがありません。")
    output = []
    for ref in refs:
        filename = Path(ref.get("file", "")).name
        matches = [
            f
            for f in manifest["files"]
            if filename
            and Path(f["path"]).name == filename
            and f.get("sha256") == ref.get("sha256")
        ]
        output.append(
            dict(
                command=ref.get("command") or "コマンド未記録",
                parse_status=ref.get("parse_status"),
                start_line=ref.get("output_start_line", ref.get("start_line", 1)),
                end_line=ref.get("output_end_line", ref.get("end_line")),
                artifact=matches[0] if matches else None,
                unavailable=None
                if matches
                else "判定元の raw が未生成・未公開、または hash が一致しません。",
            )
        )
    return dict(sources=output, truncated=clipped)


def sources(jobs, token, ident, artifact_id, index, generation=None):
    try:
        return _sources(jobs, token, ident, artifact_id, index, generation)
    except (ijson.JSONError, UnicodeError):
        invalid("判定元の JSON を読み取れません。原本を確認してください。")


def body(
    jobs, token, ident, artifact_id, index, source_index, offset=0, generation=None
):
    choices = sources(jobs, token, ident, artifact_id, index, generation)["sources"]
    if source_index >= len(choices) or not choices[source_index]["artifact"]:
        invalid("判定元の show 結果を公開済み成果物から特定できません。")
    choice = choices[source_index]
    _, _, _, entry, path = resolve(jobs, token, ident, choice["artifact"]["id"])
    if entry["sha256"] != choice["artifact"]["sha256"]:
        invalid("判定元の世代が変わりました。")
    start, end = choice["start_line"], choice["end_line"]
    if end is not None and end < start:
        invalid("判定元の行範囲が不正です。")
    if offset > entry["size"]:
        invalid("表示位置がファイルの末尾を超えています。")
    chunks, count, line = [], 0, 1
    with verified(jobs, token, ident, path, entry) as stream:
        while stream.tell() < entry["size"] and (end is None or line <= end):
            pos = stream.tell()
            selected = line >= start and pos >= offset
            limit = TEXT_BYTES - count if selected else TEXT_BYTES
            if pos < offset:
                limit = min(limit, offset - pos)
            chunk = stream.readline(limit)
            if not chunk:
                break
            if selected:
                chunks.append(chunk)
                count += len(chunk)
            if chunk.endswith(b"\n"):
                line += 1
            if count == TEXT_BYTES:
                break
        done = stream.tell() >= entry["size"] or end is not None and line > end
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        text = decoder.decode(b"".join(chunks), final=done)
        next_offset = stream.tell() - len(decoder.getstate()[0])
    return dict(
        text=text,
        command=choice["command"],
        start_line=start,
        end_line=end,
        next_offset=None if done else next_offset,
    )
