"""Canonical Health/CSV table rows shared by CLI and Web readers."""

import csv
import ijson
from .collection_catalog import CatalogError

CSV_RECORD_CHARS = 16 * 1024**2
csv.field_size_limit(CSV_RECORD_CHARS)


def invalid(message):
    raise CatalogError("COLLECTION_REPORT_INVALID", message)


def checks(stream, *, include_evidence=False):
    current, seen = None, False
    fields = {"host", "device", "profile", "check_id", "result", "message"}
    for prefix, event, value in ijson.parse(stream):
        if prefix == "checks" and event == "start_array":
            seen = True
        elif prefix == "checks.item" and event not in {
            "start_map",
            "end_map",
            "map_key",
        }:
            invalid("checks の各項目はチェック結果のオブジェクトである必要があります。")
        elif prefix == "checks.item" and event == "start_map":
            current = {}
            evidence, evidence_size = [], 0
        elif current is not None and prefix.startswith("checks.item."):
            name = prefix[len("checks.item.") :]
            if name in fields and event in {"string", "null", "number", "boolean"}:
                current[name] = value
            elif (
                include_evidence
                and name.startswith("evidence.")
                and event in {"string", "null", "number", "boolean"}
            ):
                if evidence_size < 4096:
                    line = name.removeprefix("evidence.") + ": " + str(value)
                    remaining = 4096 - evidence_size
                    evidence.append(
                        line[:remaining]
                        + ("…（表示省略）" if len(line) > remaining else "")
                    )
                    evidence_size += len(line) + 1
        elif prefix == "checks.item" and event == "end_map" and current is not None:
            yield [
                current.get("host") or current.get("device") or "—",
                current.get("profile") or "unknown",
                current.get("check_id", ""),
                current.get("result", ""),
                current.get("message") or "",
            ] + (
                [
                    (
                        "\n".join(evidence)
                        + (
                            "\n…（根拠の表示上限。全文は原本を確認してください。）"
                            if evidence_size >= 4096
                            else ""
                        )
                    )
                    or "根拠情報は記録されていません。"
                ]
                if include_evidence
                else []
            )
            current = None
    if not seen:
        invalid("正常性確認結果に checks がありません。未評価を正常とは扱いません。")


class CSVLines:
    """Bound an entire logical CSV record, including quoted multiline fields."""

    def __init__(self, text):
        self.text = text
        self.remaining = CSV_RECORD_CHARS

    def __iter__(self):
        return self

    def __next__(self):
        line = self.text.readline(self.remaining + 1)
        if not line:
            raise StopIteration
        self.remaining -= len(line)
        if self.remaining < 0:
            invalid(
                "CSV の 1 レコードが表示用の解析上限 16 Mi 文字を超えています。原本を取得してください。"
            )
        return line


def csv_rows(text):
    lines = CSVLines(text)
    reader = csv.reader(lines, strict=True)
    while True:
        lines.remaining = CSV_RECORD_CHARS
        row = next(reader, None)
        if row is None:
            return
        yield row
