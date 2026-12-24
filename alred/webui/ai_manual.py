"""Offline lookup in the same build's allowlisted manual excerpts."""

import hashlib
import json
import re
from pathlib import Path
import unicodedata
from .. import __version__
from .ai_store import denied
from .ai_manual_hash import DIGEST

INDEX = Path(__file__).with_name("data") / "ai-manual.json"


def catalog():
    return _load(INDEX, DIGEST)


def reader():
    from .help_reader_hash import DIGEST as reader_digest

    return _load(INDEX.with_name("help-reader.json"), reader_digest)


def _load(path, expected):
    try:
        data = path.read_bytes()
    except OSError:
        denied("MANUAL_UNAVAILABLE", 409)
    if hashlib.sha256(data).hexdigest() != expected:
        denied("MANUAL_UNAVAILABLE", 409)
    doc = json.loads(data)
    if doc["version"] != __version__ or doc["format"] != 1:
        denied("MANUAL_UNAVAILABLE", 409)
    return doc


def normalized(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value).casefold())


def candidates(question):
    q = normalized(question)
    if (
        "description" in q and any(word in q for word in ("規則", "ルール", "自動生成"))
    ) or ("lldp" in q and "設定方法" in q):
        return []
    scored = {}
    for c in catalog()["chapters"]:
        terms = [normalized(t) for t in c["terms"] if normalized(t) in q]
        if terms:
            heading = normalized(c["heading"])
            body = normalized(c["text"])
            score = sum(
                8 if t in heading else 5 if "--" + t in body else 3 if t in body else 1
                for t in terms
            )
            scored[c["id"]] = (score, c)
    # More specific actions disambiguate a generic noun in the same request.
    for topic, generic in (
        ("switch", ("restore", "backup")),
        ("restore", ("backup",)),
        ("inventory", ("hosts",)),
        ("register", ("inventory",)),
        ("bastion", ("collect",)),
        ("hosts", ("collect",)),
        ("investigation", ("results",)),
        ("description", ("hosts",)),
        ("provider", ("model",)),
        ("grant", ("model",)),
        ("output", ("model",)),
        ("timeout", ("model",)),
    ):
        if topic in scored:
            for name in generic:
                scored.pop(name, None)
    return [
        item[1] for item in sorted(scored.values(), key=lambda v: (-v[0], v[1]["id"]))
    ]


def search(question):
    hits = candidates(question)
    if len(hits) != 1:
        return None
    return {**hits[0], "version": __version__, "index": DIGEST}


def previous_chapter(question, ref):
    if not ref or ref["index"] != DIGEST or candidates(question):
        return None
    for chapter in catalog()["chapters"]:
        if chapter["id"] == ref["id"]:
            return {**chapter, "version": __version__, "index": DIGEST}
    return None


def guidance(question):
    # Exact, harmless phrases only. These responses never create a sendable preview.
    if not question or any(unicodedata.category(ch)[0] == "C" for ch in question):
        return None
    q = normalized(question).rstrip("!?。")
    if q in {
        "こんにちは",
        "こんばんは",
        "おはよう",
        "おはようございます",
        "ありがとう",
        "ありがとうございます",
        "何ができますか",
        "alredの使い方を教えてください",
        "質問の例を見せてください",
    }:
        return dict(
            state="local",
            reason="alred の操作や設定の改善について質問できます。保存した判定を調べるには「異常を調査」や「前後を比較」を選んでください。",
            suggestions=[
                "踏み台経由で収集するには？",
                "復元方法は？",
                "構成図を生成する方法は？",
            ],
        )
    if q in {
        "ssh踏み台経由で収集するには",
        "ssh経由で収集するには",
        "apiキーはどこに登録できますか",
        "apikeyはどこに登録できますか",
        "apiキーはどこに登録しますか",
        "apikeyはどこに登録しますか",
        "最大出力トークン数の変更方法は",
    }:
        ident = (
            "bastion"
            if "踏み台" in q
            else "collect"
            if q.startswith("ssh")
            else "output"
            if "出力" in q
            else "provider"
        )
        return dict(
            state="local",
            version=__version__,
            reason="同梱ヘルプで確認できます。認証情報は入力しないでください。",
            manual=next(c for c in catalog()["chapters"] if c["id"] == ident),
        )
    return None
