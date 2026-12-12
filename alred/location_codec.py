"""Bounded NX-OS sysLocation codec, shared by offline CLI and Web workers."""

import json
import re
import string
import subprocess
import sys
import time
from pathlib import Path

from .collection_catalog import CatalogError

VERSION = "location-codec/1"
FIELDS = ("region", "dc", "floor", "room", "rack", "start", "end", "powerA", "powerB")
CODE = r"[A-Za-z0-9.-]{1,32}"
DEFAULT_PATTERN = "^" + "_".join(
    f"(?P<{field}>[1-9][0-9]{{0,2}})U?" if field in {"start", "end"}
    else f"(?P<{field}>{CODE})" for field in FIELDS
) + "$"
_BUILTIN_PATTERN = re.compile(DEFAULT_PATTERN)
DEFAULT_RULES = {
    "apiVersion": "alred/v1",
    "kind": "LocationRules",
    "spec": {
        "revision": 1,
        "default_output": "underscore-9",
        "rules": [
            {
                "id": "underscore-9",
                "pattern": DEFAULT_PATTERN,
                "output_template": "{region}_{dc}_{floor}_{room}_{rack}_{start}U_{end}U_{powerA}_{powerB}",
            }
        ],
    },
}


def fail(message, code="LOCATION_RULE_INVALID"):
    raise CatalogError(code, message)


def validate_rules(value):
    try:
        if (
            not isinstance(value, dict)
            or set(value) != {"apiVersion", "kind", "spec"}
            or value["apiVersion"] != "alred/v1"
            or value["kind"] != "LocationRules"
        ):
            raise ValueError()
        spec = value["spec"]
        if (
            set(spec) != {"revision", "default_output", "rules"}
            or type(spec["revision"]) is not int
            or spec["revision"] < 1
        ):
            raise ValueError()
        rules = spec["rules"]
        if not isinstance(rules, list) or not 1 <= len(rules) <= 16:
            raise ValueError()
        ids = set()
        for rule in rules:
            if set(rule) - {"id", "pattern", "output_template", "read_only"} or not {
                "id",
                "pattern",
            } <= set(rule):
                raise ValueError()
            if (
                not isinstance(rule["id"], str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", rule["id"])
                or rule["id"] in ids
            ):
                raise ValueError()
            ids.add(rule["id"])
            pattern = rule["pattern"]
            if (
                not isinstance(pattern, str)
                or not 1 <= len(pattern) <= 4096
                or set(re.compile(pattern).groupindex) != set(FIELDS)
            ):
                raise ValueError()
            if type(rule.get("read_only", False)) is not bool:
                raise ValueError()
            if not rule.get("read_only", False):
                template = rule["output_template"]
                if not isinstance(template, str) or not 1 <= len(template) <= 512:
                    raise ValueError()
                parsed = list(string.Formatter().parse(template))
                if any(
                    field is not None and (field not in FIELDS or fmt or conversion)
                    for _, field, fmt, conversion in parsed
                ):
                    raise ValueError()
                if {field for _, field, _, _ in parsed if field is not None} != set(
                    FIELDS
                ):
                    raise ValueError()
        if not any(
            r["id"] == spec["default_output"] and not r.get("read_only", False)
            for r in rules
        ):
            raise ValueError()
    except (ValueError, TypeError, KeyError, re.error, OverflowError, RecursionError):
        fail(
            "location 規則の版・ID・9 個の capture・出力 template を確認してください。"
        )
    return value


def fields(value):
    if not isinstance(value, dict) or set(value) != set(FIELDS):
        fail("設置情報は 9 項目を指定してください。", "LOCATION_VALUE_INVALID")
    result = {}
    for key in FIELDS:
        raw = value[key]
        if key in {"start", "end"}:
            if type(raw) is int:
                raw = str(raw)
            if not isinstance(raw, str) or not re.fullmatch(r"[1-9][0-9]{0,2}", raw):
                fail(
                    "開始 U・終了 U は 1～999 の整数にしてください。",
                    "LOCATION_VALUE_INVALID",
                )
            result[key] = int(raw)
        else:
            if (
                not isinstance(raw, str)
                or not re.fullmatch(CODE, raw)
                or raw.upper() == "UNKNOWN"
            ):
                fail(
                    "設置コードは英数字・ハイフン・ピリオドの 1～32 文字にしてください。UNKNOWN は生成できません。",
                    "LOCATION_VALUE_INVALID",
                )
            result[key] = raw
    if result["start"] > result["end"]:
        fail("開始 U は終了 U 以下にしてください。", "LOCATION_VALUE_INVALID")
    return result


def valid_value(value):
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 255
        and all(32 <= ord(c) <= 126 for c in value)
    )


def evaluate(rules, values, *, check=lambda: None):
    """Evaluate arbitrary regex only in a disposable bounded child process."""
    validate_rules(rules)
    if (
        not isinstance(values, list)
        or len(values) > 1000
        or any(not isinstance(v, str) or len(v) > 255 for v in values)
    ):
        fail("規則評価は 1,000 件・各 255 文字以内に分割してください。")
    check()
    fixed_rules = rules["spec"]["rules"]
    if len(fixed_rules) == 1 and fixed_rules[0]["pattern"] == DEFAULT_PATTERN:
        # Only this exact immutable, delimiter-bounded pattern is trusted.
        # Rule IDs and templates remain caller data; custom regex never runs here.
        return _evaluate_values([(fixed_rules[0]["id"], _BUILTIN_PATTERN)], values, check=check)
    command = (
        [sys.executable, "__location-codec"]
        if getattr(sys, "frozen", False)
        else [sys.executable, "-m", "alred.location_codec"]
    )
    check()
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(Path(__file__).resolve().parent.parent),
    )
    pending = json.dumps(dict(rules=rules, values=values)).encode()
    start = time.monotonic()
    try:
        while True:
            check()
            try:
                out, _ = process.communicate(input=pending, timeout=0.1)
                break
            except subprocess.TimeoutExpired:
                pending = None
                if time.monotonic() - start >= 3:
                    fail(
                        "location 規則評価が 3 秒を超えました。正規表現を見直してください。",
                        "LOCATION_RULE_TIMEOUT",
                    )
        if process.returncode != 0:
            fail(
                f"location 規則評価の子 process が終了しました（exit code: {process.returncode}）。時間・メモリ制限、または定義を確認してください。",
                "LOCATION_RULE_EVALUATION",
            )
        if len(out) > 4 * 1024**2:
            fail("location 規則評価の結果が 4 MiB の上限を超えました。", "LOCATION_RULE_EVALUATION")
        result = json.loads(out)
        if not isinstance(result, list) or len(result) != len(values):
            fail("location 規則評価の結果形式が不正です。")
        return result
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate()


def render_many(values, rules=DEFAULT_RULES, *, rule_id=None, check=lambda: None):
    validate_rules(rules)
    selected = rule_id or rules["spec"]["default_output"]
    rule = next(
        (
            r
            for r in rules["spec"]["rules"]
            if r["id"] == selected and not r.get("read_only", False)
        ),
        None,
    )
    if rule is None:
        fail("逆生成できる出力ルールを選択してください。")
    outputs = []
    for start in range(0, len(values), 1000):
        check()
        normalized = [fields(v) for v in values[start : start + 1000]]
        batch = [rule["output_template"].format(**v) for v in normalized]
        if any(not valid_value(v) for v in batch):
            fail(
                "生成 location は制御文字を含まない ASCII 255 byte 以下にしてください。",
                "LOCATION_VALUE_INVALID",
            )
        results = evaluate(rules, batch, check=check)
        if any(
            r["status"] != "parsed" or r["fields"] != v or r["rule_id"] != selected
            for r, v in zip(results, normalized, strict=True)
        ):
            fail(
                "生成 location を同じ規則で一意に読み戻せません。規則の重複・template を確認してください。"
            )
        outputs.extend(batch)
    return outputs


def render(value, rules=DEFAULT_RULES, *, rule_id=None, check=lambda: None):
    return render_many([value], rules, rule_id=rule_id, check=check)[0]


def extract(config):
    """Separate missing Config, absent global command, conflicts and raw value."""
    if config is None:
        return dict(status="not_collected", value=None, line_numbers=[])
    values = [
        (n, line[len("snmp-server location") :].strip(" "))
        for n, line in enumerate((v.rstrip("\r") for v in config.split("\n")), 1)
        if line == "snmp-server location" or line.startswith("snmp-server location ")
    ]
    if not values:
        return dict(status="unset", value=None, line_numbers=[])
    if len({v for _, v in values}) != 1:
        return dict(status="conflict", value=None, line_numbers=[n for n, _ in values])
    value = values[0][1]
    return dict(
        status="pending" if valid_value(value) else "invalid_format",
        value=value,
        line_numbers=[n for n, _ in values],
    )


def worker_main():
    if sys.platform != "win32":
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (2, 2))
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))
    value = json.loads(sys.stdin.buffer.read(4 * 1024**2))
    rules = validate_rules(value["rules"])["spec"]["rules"]
    patterns = [(r["id"], re.compile(r["pattern"])) for r in rules]
    print(json.dumps(_evaluate_values(patterns, value["values"])))
    return 0


def _evaluate_values(patterns, values, *, check=lambda: None):
    results = []
    for text in values:
        check()
        matches = [
            (ident, match)
            for ident, pattern in patterns
            if (match := pattern.fullmatch(text))
        ]
        status, data, ident = "unstructured", None, None
        if not valid_value(text):
            status = "invalid_format"
        elif len(matches) > 1:
            status = "ambiguous"
        elif matches:
            ident, match = matches[0]
            try:
                data, status = fields(match.groupdict()), "parsed"
            except CatalogError:
                status = "invalid_format"
        results.append(
            dict(status=status, fields=data, rule_id=ident, parser_version=VERSION)
        )
    check()
    return results


if __name__ == "__main__":
    raise SystemExit(worker_main())
