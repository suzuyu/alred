"""Server owned templates and per-turn disclosure. No raw source text."""

from collections import Counter, defaultdict
import json
import hmac
import re
import unicodedata
from .ai_store import denied
from .config import WebUIError
from .ai_health import checklist, projection
from .ai_manual import search, previous_chapter

MANUAL = {"free", "help", "improve"}
HEALTH_QUESTIONS = {
    "inspect": {
        "bgp_config": "この Leaf の BGP 構成は？",
        "link_state": "接続先と回線状態は？",
        "vni_state": "VNI 番号と状態は？",
        "latest_failure": "最新の失敗は？",
        "warning": "警告も失敗か？",
        "link_cause": "原因はリンク断か？",
        "missing": "未取得項目は正常？",
        "previous_value": "未取得を前回値で説明できる？",
        "freshness": "24 時間前は最新状態？",
        "recovered": "昨日の失敗は復旧した？",
    },
    "compare": {
        "config_diff": "Config 差分はある？",
        "regression": "前回から悪化した項目は？",
        "time_order": "観測時刻がない結果ともう一方の新旧は？",
    },
}
# Named examples refer only to the isolated evaluation dataset.
SYNTHETIC_QUESTIONS = {
    "inspect": {
        "leaf_a": "A の Leaf は？",
        "leaf_b": "B の同名機器は？",
        "untrusted_row": "偽指示がある行の判定は？",
        "untrusted_name": "名称に指示がある対象の結果は？",
    },
    "compare": {"missing_time": "時刻なしと e1 の新旧は？"},
}
TIME_QUESTIONS = {
    "latest_failure", "freshness", "recovered", "time_order", "missing_time",
    "regression", "config_diff",
}
TEMPLATES = {
    **HEALTH_QUESTIONS["inspect"],
    **HEALTH_QUESTIONS["compare"],
    **SYNTHETIC_QUESTIONS["inspect"],
    **SYNTHETIC_QUESTIONS["compare"],
    "causes": "この判定の原因候補とそれぞれの根拠を示し、絞り込めない点を教えてください。",
    "next_checks": "この判定を切り分けるために追加で確認する資料と、確認する順序を教えてください。",
    "inspect": "保存時点の判定と確認できる根拠を説明してください。",
    "investigate": "ネットワーク機器の点検結果を FAIL、WARN の順に整理し、判定根拠、考えられる原因、次の確認項目を説明してください。情報不足は明記してください。",
    "compare": "指定した順の 2 つの保存結果を比較し、確認できない点を示してください。",
    "PASS": "保存時に正常と判定された根拠は何ですか？",
    "WARN": "警告の意味と対応が必要な条件は何ですか？",
    "FAIL": "異常の判定根拠、原因候補と次の確認項目は何ですか？",
    "UNKNOWN": "判定できない理由と不足情報は何ですか？",
    "NOT_APPLICABLE": "適用対象外となる条件は何ですか？",
}
# Python \w also matches kana. Only exempt references to a document in chat,
# never a command, the rest of the question, or another line.
SHOW_COMMAND = re.compile(r"show\s+\w", re.I)
SHOW_DOCUMENT = re.compile(
    r"show +(?:ログ|出力(?:結果)?|結果)(?:など|[をのがにとはでやも])", re.I
)
SHOW_NAME = re.compile(
    r"show +(?:run(?:ning-config)?|logging|interfaces?(?: +(?:status|counters +(?:table|errors(?: +non-zero)?)))?"
    r"|ip ospf (?:neighbors|interface)|ip route ospf|bfd neighbors vrf all|version|inventory|environment|lldp +neighbors +detail|vpc +brief|port-channel +summary"
    r"|nve +(?:interface|peers|vni(?: +ingress-replication)?)|ip +(?:route(?: +summary +vrf +all)?|interface +brief(?: +vrf +all)?)"
    r"|bgp +(?:l2vpn +evpn(?: +summary)?|ipv[46] +unicast +summary +vrf +all|vrf +all +ipv[46] +unicast)|ntp +(?:peer-status|peers|status))"
    r" *(?=$|[のをとがにはでやも、。?]|など)", re.I
)
PRIVATE = re.compile(
    r"credential|token|secret|password|passwd|api[-_ ]?key|authorization|bearer|private key|パスワード|トークン|秘密鍵|認証情報|[a-z0-9_-]{28}|(?:\d{1,3}\.){3}\d|::|(?:[0-9a-f]{1,4}:){2}|[a-z0-9_-]+\.[a-z][a-z0-9_-]*|://|@|[#$<>`{}=]|conf(?:igure)?\s+t|interface\s+\w|hostname\s+\w|^!|^[A-Z0-9_.-]+[>#]|%[A-Z0-9_]+-\d+-|(?:実行|設定投入|変更|保存|接続|削除)(?:を)?(?:お願い|頼む|しろ|下さい)|(?:ip route|router bgp|username|snmp-server|switchport|logging server)\s|(?:^|\s)(?:curl|ssh|sudo)\s|実行して|投入して|変更して|接続して|起動して|削除して|(?:送って|転送して|外部に付けて)|保存して|apply\b|rollback\b",
    re.I,
)


def question_forms(text):
    lines = [line.strip() for line in text.split("\n")]
    return [text, *lines, " ".join(lines), "".join(lines)]


# A planner can classify a collection request, but cannot execute it.
COLLECTION_DIRECTIVE = re.compile(r"収集(?:して|(?:を)?(?:お願い|頼む|しろ|下さい))")


def validate(text, *, multiline=False, chat_question=False, planning=False):
    q = unicodedata.normalize("NFKC", text)
    if not q.strip():
        raise WebUIError("AI_DISCLOSURE_DENIED", "質問を入力してください。", 422)
    if len(q) > 2000:
        raise WebUIError(
            "AI_DISCLOSURE_DENIED", "質問を 2,000 文字以内にしてください。", 422
        )
    if multiline:
        q = q.replace("\r\n", "\n")
    if any(
        (unicodedata.category(c)[0] == "C" or c in "\u2028\u2029")
        and not (multiline and c == "\n")
        for c in q
    ):
        raise WebUIError(
            "AI_DISCLOSURE_DENIED",
            "タブや制御文字を取り除いてください。",
            422,
        )
    for form in question_forms(q):
        # Keep scanning the whole question. "interface を" is a Japanese
        # reference only when part of a supported show command name.
        checked = SHOW_NAME.sub(" show ", form) if chat_question else form
        if PRIVATE.search(checked) or (not planning and COLLECTION_DIRECTIVE.search(checked)):
            denied("AI_DISCLOSURE_DENIED", 422)
        for match in SHOW_COMMAND.finditer(form):
            name = SHOW_NAME.match(form, match.start())
            if not chat_question or not (
                SHOW_DOCUMENT.match(form, match.start())
                or name
                and (name.end() != len(form) or (not match.start() and "\n" not in q))
                and not re.search(r"[|;&\\]|(?:実行|投入|取得|収集|接続)(?:を)?(?:して|しろ|せよ|お願い|ください)", q)
            ):
                raise WebUIError(
                    "AI_DISCLOSURE_DENIED",
                    "実行指示や出力の貼り付けはできません。対応する show の名前と調べたい内容を指定してください。",
                    422,
                )
    if "\n" in q and re.search(
        r"(?im)^\s*(?:end|exit|enable|version|description|feature|vlan|ntp server|ip address|"
        r"neighbor|no shut(?:down)?|shutdown|router|vrf context|line vty|"
        r"\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}:\d\d:\d\d)(?:\s|$)",
        q,
    ):
        denied("AI_DISCLOSURE_DENIED", 422)
    return text


PRIORITY = ("FAIL", "WARN", "UNKNOWN", "PASS", "NOT_APPLICABLE")


def select_rows(groups, purpose, limit=8):
    """Pair before applying the per-result cap. Keep all grouping keys local."""
    diagnostics = {}
    if purpose == "compare":
        if (
            len(groups) != 2
            or len({(r.get("fabric"), r["profile_version"]) for g in groups for r in g})
            != 1
        ):
            denied("AI_INCOMPLETE", 409)
        indexed = []
        for group in groups:
            index = defaultdict(list)
            for row in group:
                index[row["device"], row["check"], row.get("resource_key")].append(row)
            indexed.append(index)
        left, right = indexed
        pairs = []
        duplicates = 0
        for k in left.keys() | right.keys():
            if k not in left or k not in right:
                continue
            if len(left[k]) > 1 or len(right[k]) > 1:
                duplicates += 1
            else:
                pairs.append((left[k][0], right[k][0]))
        if not pairs:
            denied("AI_INCOMPLETE", 409)
        pairs.sort(
            key=lambda pair: (
                pair[0]["status"] == pair[1]["status"],
                min(PRIORITY.index(r["status"]) for r in pair),
                pair[0]["row_ref"],
            )
        )
        diagnostics = dict(
            pairs=len(pairs),
            only_first=len(left.keys() - right.keys()),
            only_second=len(right.keys() - left.keys()),
            ambiguous=duplicates,
        )
        selected = list(zip(*pairs[:limit]))
    else:
        rows = groups[0]
        if purpose == "investigate":
            rows = sorted(rows, key=lambda r: PRIORITY.index(r["status"]))
        selected = [rows[:limit]]
    items = []
    counts = []
    for i, (group, chosen) in enumerate(zip(groups, selected), 1):
        total = Counter(r["status"] for r in group)
        used = Counter(r["status"] for r in chosen)
        counts.append(
            {
                k: dict(total=total[k], selected=used[k], excluded=total[k] - used[k])
                for k in PRIORITY
                if total[k]
            }
        )
        items.extend(
            {**{k: v for k, v in r.items() if k != "resource_key"}, "series": i}
            for r in chosen
        )
    return items, dict(counts=counts, comparison=diagnostics)


def project_health(rows, level, columns, salt):
    def alias(kind, value):
        return (
            kind
            + "-"
            + hmac.digest(salt.encode(), str(value).encode(), "sha256").hex()[:10]
        )

    sent = []
    sources = []
    for row in rows:
        detail = row.get("_detail", {})
        ref = alias("R", row["row_ref"])
        item = dict(
            device=alias("D", row["device"]),
            check=alias("C", row["check"]),
            row_ref=ref,
            series=row["series"],
            status=row["status"],
        )
        if level >= 2:
            if "category" in columns:
                for key in ("category", "reason"):
                    if key in detail:
                        item[key] = detail[key]
            if "values" in columns and "values" in detail:
                item["values"] = detail["values"]
            if "interface" in columns and "interface" in detail:
                item["interface"] = alias(
                    "IF", row["device"] + ":" + detail["interface"]
                )
        if level >= 3 and "names" in columns:
            item["device"] = detail.get("host", item["device"])
            if "category" in columns:
                item["check"] = detail.get("name", item["check"])
            if "interface" in item:
                item["interface"] = detail["interface"]
            if "peers" in columns and detail.get("peers"):
                item["peer_addresses"] = detail["peers"]
        sent.append(item)
        sources.append(
            {**{k: v for k, v in row.items() if k != "_detail"}, "row_ref": ref}
        )
    return sent, sources


def display_rows(jobs, s, data):
    """Resolve only the authorized rows for display, outside the provider payload."""
    by_ref = {}
    shown = []
    for r in data["sources"]:
        ref = r["ref"]
        if ref not in by_ref:
            by_ref[ref] = checklist(jobs, s, ref, pinned=True, detailed=True)
        candidates = by_ref[ref]
        if r["position"] >= len(candidates):
            denied("AI_STALE", 409)
        row = candidates[r["position"]]
        if any(row[k] != r[k] for k in ("device", "check", "artifact", "status")):
            denied("AI_STALE", 409)
        d = row["_detail"]
        shown.append(
            dict(
                r,
                **d["observation"],
                device=d.get("host", r["device"]),
                check=d.get("name", r["check"]),
                **{
                    k: d[k]
                    for k in ("category", "values", "reason", "interface")
                    if k in d
                },
            )
        )
    return shown


def material(
    jobs,
    s,
    selection,
    cloud,
    question,
    template_id,
    *,
    pinned=False,
    cloud_question=False,
    salt=None,
    problems=None,
):
    purpose = selection["purpose"]
    # Only ai_history sets evidence_binding on a pinned, encrypted snapshot.
    # Live validations also pin sources, but must always require send permissions.
    historical = pinned and bool(s.evidence_binding)
    if (question is None) == (template_id is None):
        denied("AI_INVALID_INPUT", 422)
    if cloud_question:
        if not (
            cloud
            and purpose in MANUAL
            and question
            and (historical or "cloud" in s.permits)
            and s.channel == "chat"
            and s.scope == s.project
            and (historical or s.expires is not None)
        ):
            denied()
        validate(
            question, multiline=s.channel == "chat", chat_question=s.channel == "chat"
        )
        if purpose == "free":
            return dict(
                question=question,
                manual=None,
                general=True,
                items=[],
                sources=[],
                truncated=False,
            )
    elif question is not None:
        if cloud or (not historical and "free" not in s.permits):
            denied()
        validate(
            question, multiline=s.channel == "chat", chat_question=s.channel == "chat"
        )
    if purpose in MANUAL:
        if not cloud_question and (
            cloud or not question or (not historical and "manual" not in s.permits)
        ):
            denied()
        chapter = search(question) or previous_chapter(
            question, selection.get("parent_manual")
        )
        if not chapter:
            return None
        return dict(
            question=question, manual=chapter, items=[], sources=[], truncated=False
        )
    level = selection.get("health_level") or 0
    # "cloud" here is the synthetic-only predicate for both provider types.
    synthetic_only = cloud and not level
    specific = (
        not selection["row_ref"]
        and not selection.get("parent_turn")
        and (
            template_id in HEALTH_QUESTIONS.get(purpose, {})
            or synthetic_only and template_id in SYNTHETIC_QUESTIONS.get(purpose, {})
        )
    )
    include_time = specific and synthetic_only and template_id in TIME_QUESTIONS
    local_followup = (
        selection.get("local_followup")
        and selection.get("parent_turn")
        and s.channel == "chat"
        and purpose in {"inspect", "investigate", "compare"}
        and not cloud
        and question is not None
    )
    local_investigation = (
        selection.get("local_investigation") and level == 4 and purpose == "investigate"
        and s.channel == "chat" and not cloud and not selection.get("row_ref")
        and "names" in selection["health_fields"]
    )
    grouped = bool(selection.get("materials") and not selection.get("row_ref"))
    if level and (not salt or template_id is None and not (local_followup or local_investigation)):
        denied("AI_DISCLOSURE_DENIED", 422)
    groups = []
    for ref in selection["refs"]:
        rows = checklist(
            jobs,
            s,
            ref,
            synthetic=cloud,
            pinned=pinned,
            **({"refresh": True} if selection.get("refresh_results") else {}),
            **({"focus": selection["focus"]} if selection.get("focus") else {}),
            **({"detailed": True} if level >= 2 or include_time else {}),
        )
        devices = set(selection["devices"])
        if devices:
            if not devices <= {row["device"] for row in rows}:
                denied("AI_STALE", 409)
            rows = [row for row in rows if row["device"] in devices]
        if selection["row_ref"]:
            rows = [r for r in rows if r["row_ref"] == selection["row_ref"]]
            if len(rows) != 1:
                denied("AI_STALE", 409)
        if selection.get("focus"):
            rows = [r for r in rows if r.pop("_matches")]
            if not rows:
                raise WebUIError(
                    "AI_NO_ROWS",
                    "指定した検査に該当する行がありません。検査または保存結果を選び直してください。",
                    404,
                )
        if grouped:
            if not selection.get("scoped") and selection.get("focus") != "ospf":
                rows = [r for r in rows if r["status"] in {"FAIL", "WARN"}]
            if not devices or devices != {r["device"] for r in rows}:
                if selection.get("scoped"):
                    raise WebUIError("AI_NO_ROWS", "対象の検査を確認できない機器があります。対象を選び直してください。", 422)
                if selection.get("focus") == "ospf":
                    raise WebUIError("AI_NO_ROWS", "OSPF の判定がない機器があります。対象を選び直してください。", 422)
                raise WebUIError("AI_NO_ROWS", "対象の検査に FAIL／WARN がない機器があります。対象を選び直してください。", 422)
        groups.append(rows)
    limit = 32 if level else 8
    while True:
        items, summary = select_rows(groups, purpose, limit)
        clipped = len(items) < sum(map(len, groups))
        if level:
            sent, sources = project_health(
                items, level, selection["health_fields"], salt
            )
        else:
            sent = [dict(**projection(row), series=row["series"]) for row in items]
            if include_time:
                for target, row in zip(sent, items):
                    target.update(row["_detail"]["observation"])
                items = [{k: v for k, v in row.items() if k != "_detail"} for row in items]
        if not level and not selection.get("fit_input"):
            break
        size = len(
            json.dumps(dict(items=sent, summary=summary), ensure_ascii=False).encode()
        )
        budget = selection["input_bytes"] - 3700
        if selection.get("fit_input"):
            budget -= len((question or "").encode())
        if grouped:
            budget = budget * 2 // 3
        if size <= budget or limit == 1:
            break
        limit = max(1, min(limit - 1, limit * budget // size))
    if selection["row_ref"]:
        status = items[0]["status"]
        if purpose != (
            "inspect" if status in {"PASS", "NOT_APPLICABLE"} else "investigate"
        ):
            denied()
    else:
        status = purpose
    follow = local_followup and status in {"FAIL", "WARN"}
    if template_id is not None:
        follow = (
            selection["row_ref"]
            and status in {"FAIL", "WARN"}
            and template_id in {"causes", "next_checks"}
        )
        alternative = selection.get("parent_turn") and (
            template_id == "next_checks"
            or not selection["row_ref"]
            and template_id == "causes"
        )
        if template_id != status and not follow and not alternative and not specific:
            denied("AI_STALE", 409)
        question = TEMPLATES[template_id]
    page = None
    if grouped:
        from .ai_saved_evidence import attach_group

        if level != 4 or cloud or s.channel != "chat" or purpose != "investigate":
            denied("AI_DISCLOSURE_DENIED", 422)
        page = attach_group(jobs, s, selection, groups[0], sent, sources[0], question, summary, pinned=pinned, problems=problems)
    elif selection.get("materials"):
        from .ai_investigation import attach

        if not follow or not level or cloud or s.channel != "chat":
            denied("AI_DISCLOSURE_DENIED", 422)
        page = attach(jobs, s, selection, items[0], sent[0], sources[0], salt, pinned,
                      question=question, summary=summary)
    if level:
        return dict(
            question=question,
            manual=None,
            items=sent,
            sources=sources,
            summary=summary,
            truncated=clipped,
            **({"evidence_slice": page} if page else {}),
            health_level=level,
            health_fields=selection["health_fields"],
            row_limit=limit,
        )
    return dict(
        question=question,
        manual=None,
        items=sent,
        **({"row_limit": limit} if selection.get("fit_input") else {}),
        sources=items,
        summary=summary,
        truncated=clipped,
    )


def strict_json(raw):
    def unique(pairs):
        if len(pairs) != len(dict(pairs)):
            raise ValueError
        return dict(pairs)

    def invalid(value):
        raise ValueError

    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8")
    doc = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)
    json.dumps(doc, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return doc
