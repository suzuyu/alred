"""Build the offline reader from the public manual without changing AI excerpts."""

import hashlib
import json
import re
import tomllib
from pathlib import Path

from scripts.build_ai_manual import CHAPTERS, ROOT
from scripts.stage_release import checked_bytes, LIST, paths, public_document

BOOKS = (
    "GETTING_STARTED",
    "CLI_EXAMPLES",
    "WEBUI_GUIDE",
    "TARGET_HOSTS",
    "SSH_BASTION_COLLECTION",
    "PROJECT_WORKSPACE",
    "WEBUI_BACKUP",
    "WEBUI_STARTUP",
    "AI_CHAT",
)


def plain(line):
    # Links are labels only. Even code examples are rendered as inert text.
    return re.sub(r"!?\[([^]]*)\]\([^)]+\)", r"\1", line).strip()


def sections(text):
    heading = None
    blocks = []
    fence = ""
    code = []
    join = False
    for line in text.splitlines():
        value = line.strip()
        if fence:
            if re.fullmatch(re.escape(fence[0]) + "{%d,}" % len(fence), value):
                blocks.append(["code", "\n".join(code)])
                fence = ""
                join = False
            else:
                code.append(line)
            continue
        if opener := re.match(r"^(`{3,}|~{3,})", value):
            fence = opener[1]
            code = []
            continue
        if title := re.match(r"^(#{1,6})\s+(.+)", line):
            heading = plain(title[2])
            blocks = []
            join = False
            yield heading, len(title[1]), blocks
            continue
        if not heading or not value or value.startswith(("<", "![")):
            join = False
            continue
        # The reader supplies its own navigation for Markdown link lists.
        if (
            value.startswith("[")
            and "](" in value
            and ")・[" in value
            and value.endswith(")")
        ):
            join = False
            continue
        if value.startswith("|"):
            cells = [plain(s) for s in re.split(r"(?<!\\)\|", value.strip("|"))]
            if all(re.fullmatch(r"[-: ]+", s) for s in cells):
                continue
            if not join or blocks[-1][0] != "table":
                blocks.append(["table", []])
            blocks[-1][1].append(cells)
            join = True
            continue
        kind = (
            "note"
            if value.startswith((">", "注意", "警告", "**注意", "**重要"))
            else "p"
        )
        if re.match(r"^(?:[-*]|\d+\.)\s+", value):
            kind = "step"
        if join and kind == "p" and blocks[-1][0] in ("p", "step", "note"):
            blocks[-1][1] += " " + plain(value)
        else:
            blocks.append([kind, plain(value.removeprefix("> "))])
        join = True
    if fence:
        raise ValueError("Unclosed example")


def build(root: Path):
    allowed = paths(root, LIST)
    chapters = []
    aliases = {
        (source, titles.split("|")[0]): (ident, terms.split("|"))
        for ident, source, titles, terms in CHAPTERS
    }
    aliases["docs/manual/common/WEBUI_GUIDE.md", "保存結果の集計"] = (
        "insights",
        ["帯域", "速度", "使用率", "ランキング"],
    )
    aliases["docs/manual/common/WEBUI_GUIDE.md", "チェックルールの管理"] = (
        "check-exceptions",
        ["チェック除外ルール", "UNKNOWN", "判定設定", "除外ルールを作成", "影響試算", "帯域", "電源", "初回一致", "詳細変化"],
    )
    aliases["docs/manual/common/CLI_EXAMPLES.md", "目的別 CLI コマンド例"] = (
        "cli-examples",
        ["CLI", "コマンド例", "コマンド一覧", "情報収集"],
    )
    aliases["docs/manual/common/WEBUI_BACKUP.md", "バックアップ・復元"] = (
        "backup-overview",
        ["バックアップ・復元"],
    )
    aliases["docs/manual/common/AI_CHAT.md", "推論先とモデル"] = (
        "provider-overview",
        ["推論先とモデル", "推論先の設定"],
    )
    aliases["docs/manual/common/AI_CHAT.md", "閉域の HTTP で通常利用に切り替える"] = (
        "local-http",
        ["Local HTTP", "閉域 HTTP"],
    )
    for book in BOOKS:
        source = f"docs/manual/common/{book}.md"
        if source not in allowed:
            raise ValueError(source)
        text = public_document(source, checked_bytes(root, source)).decode()
        items = list(sections(re.sub(r"<!--.*?-->", "", text, flags=re.S)))
        for heading, level, blocks in items:
            ident, terms = aliases.get((source, heading), ("", []))
            if not ident:
                ident = (
                    "h-"
                    + hashlib.sha256((source + "#" + heading).encode()).hexdigest()[:16]
                )
            chapters.append(
                dict(
                    id=ident,
                    book=items[0][0],
                    heading=heading,
                    level=level,
                    terms=terms,
                    blocks=blocks,
                )
            )
    # Preserve existing references outside common without importing whole books.
    excerpts = json.loads(checked_bytes(root, "alred/webui/data/ai-manual.json"))
    version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    if excerpts["version"] != version:
        raise ValueError("Regenerate manual excerpts first")
    for c in excerpts["chapters"]:
        if not c["source"].startswith("docs/manual/common/"):
            chapters.append(
                dict(
                    id=c["id"],
                    book="その他の公開抜粋",
                    heading=c["heading"],
                    level=2,
                    terms=c["terms"],
                    blocks=[["p", p] for p in c["text"].split("\n\n")],
                )
            )
    ids = {c["id"] for c in chapters}
    if len(ids) != len(chapters) or not all(
        c["id"] in ids for c in excerpts["chapters"]
    ):
        raise ValueError("Duplicate or missing chapter")
    return (
        json.dumps(
            dict(format=1, version=version, chapters=chapters),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        + "\n"
    ).encode()


if __name__ == "__main__":
    data = build(ROOT)
    (ROOT / "alred/webui/data/help-reader.json").write_bytes(data)
    (ROOT / "alred/webui/help_reader_hash.py").write_text(
        f'# Generated by scripts.build_help_reader\nDIGEST = "{hashlib.sha256(data).hexdigest()}"\n'
    )
