"""Generate a deterministic, reviewed subset of the public manual offline."""

import hashlib
import re
import json
from pathlib import Path
import tomllib
from scripts.stage_release import LIST, paths, checked_bytes, public_document

ROOT = Path(__file__).resolve().parents[1]
# Approved topics and exact headings. Publication alone never opts a document in.
GUIDE = "docs/manual/common/WEBUI_GUIDE.md"
SSH = "docs/manual/common/SSH_BASTION_COLLECTION.md"
BACKUP = "docs/manual/common/WEBUI_BACKUP.md"
CHAT = "docs/manual/common/AI_CHAT.md"
CHAPTERS = [
    ("overview", "README.md", "主な用途", "alredの概要|alredとは|主な用途"),
    (
        "hosts",
        "docs/manual/common/TARGET_HOSTS.md",
        "対象ホストの指定",
        "対象ホスト|target-hosts|ホスト名|hostname|対象機器|収集対象|対象を絞",
    ),
    (
        "bastion",
        SSH,
        "Web で定義を編集する|踏み台のホスト鍵を初回登録する|Web で機器を収集する",
        "踏み台|踏台|bastion|中継サーバ|ジャンプサーバ|jump host|jumphost",
    ),
    ("backup", BACKUP, "WebUI での作成", "バックアップ|backup"),
    ("restore", BACKUP, "WebUI での検証と隔離復元", "復元|リストア|restore"),
    ("switch", BACKUP, "復元先を通常起動で使う", "通常起動|一時復元|環境切替"),
    (
        "inventory",
        "docs/manual/common/PROJECT_WORKSPACE.md",
        "機器台帳の登録間違いを訂正する",
        "台帳|登録間違い|登録ミス|ホスト名を変更",
    ),
    (
        "register",
        GUIDE,
        "Project と機器を登録する",
        "初回登録|projectの登録|機器を登録|台帳登録",
    ),
    (
        "collect",
        GUIDE,
        "読み取り収集で正常性を確認する",
        "正常性確認|収集方法|機器から収集|収集する",
    ),
    (
        "results",
        GUIDE,
        "保存済みの結果を開いて比較する",
        "収集結果|前後比較|収集した結果",
    ),
    (
        "topology",
        GUIDE,
        "接続図と Overlay の配置を見る",
        "構成図|接続図|トポロジー|接続情報",
    ),
    (
        "vni",
        "docs/manual/network-ops/09_VNI_MAP_GUIDE.md",
        "1. 目的|2. 推奨経路",
        "vni-map|vni map|vniマップ",
    ),
    (
        "description",
        "docs/manual/network-ops/02_HEALTH_CHECK_OPERATIONS.md",
        "2.3 外部ツールや手動で取得したtranscript",
        "description|lldp|対向機器",
    ),
    ("help", CHAT, "同梱ヘルプを検索する", "ヘルプ|マニュアル検索|操作マニュアル"),
    (
        "investigation",
        CHAT,
        "保存結果を質問できない場合",
        "ai_unsupported_result|複数fabric|failを調べ|異常を調査|保存結果",
    ),
    ("provider", CHAT, "管理と復旧", "推論先の登録|推論先を追加|api key|apiキー"),
    (
        "model",
        CHAT,
        "推論先とモデルを有効化する",
        "推論先|モデル登録|合成試験|有効化",
    ),
    ("grant", CHAT, "委任の有効期限", "個別委任|委任期限|委任の期限"),
    ("output", CHAT, "回答が途中で切れる場合", "最大出力|出力上限|回答が途中"),
    ("timeout", CHAT, "推論に時間がかかる場合", "推論時間|タイムアウト|thinking"),
    (
        "config",
        "docs/manual/common/WEBUI_STARTUP.md",
        "保存先と設定",
        "webui.yaml|設定ファイル|管理データの保存先",
    ),
]


def sections(text):
    """ATX headings outside fenced blocks. Never read embedded links or HTML."""
    heading = None
    fence = ""
    comment = False
    for line in text.splitlines():
        stripped = line.strip()
        if fence:
            if re.fullmatch(re.escape(fence[0]) + "{%d,}" % len(fence), stripped):
                fence = ""
            continue
        if opener := re.match(r"^(`{3,}|~{3,})", stripped):
            fence = opener[1]
            continue
        if stripped.startswith("<!-- end-public-manual -->"):
            break
        if comment or "<!--" in line:
            comment = "-->" not in line
            continue
        if match := re.match(r"^#{1,6}\s+(.+)$", stripped):
            heading = match[1]
            lines = []
            yield heading, lines
        elif heading and not stripped.startswith(("<", "![")):
            if line.startswith(("    ", "\t")):
                continue

            if stripped.startswith("|"):
                fields = [f.strip() for f in stripped.strip("|").split("|")]
                if all(re.fullmatch("[-: ]+", f) for f in fields):
                    continue
                line = " ・ ".join(fields)
            lines.append(re.sub(r"!?\[([^]]*)\]\([^)]+\)", r"\1", line))


def extract(text, titles):
    table = {}
    for heading, lines in sections(text):
        if heading in titles:
            if heading in table:
                raise ValueError(f"duplicate heading {heading}")
            table[heading] = lines
    parts = []
    for heading in titles:
        paragraphs = re.split(r"\n\s*\n", "\n".join(table[heading]).strip())
        if heading.startswith("2.3 "):
            paragraphs = [
                p for p in paragraphs if p.startswith("`lldp_evidence_completeness`")
            ]
        body = ""
        for para in paragraphs:
            candidate = (body + "\n\n" + para).strip()
            if len(candidate.encode()) > 3900 // len(titles):
                break
            body = candidate
        if not body:
            raise ValueError(f"empty excerpt {heading}")
        parts.append(body)
    return "\n\n".join(parts)


def build(root):
    from alred.cli import build_parser, _find_active_parser, _option_action_map

    parser = _find_active_parser(build_parser(), ["alred", "collect-all"])
    option = _option_action_map(parser)["--target-hosts"]
    public = paths(root, LIST)
    chapters = []
    for ident, name, headings, terms in CHAPTERS:
        if len(headings.split("|")) > 3 or any(c["id"] == ident for c in chapters):
            raise ValueError(ident)
        if name not in public:
            raise ValueError(name)
        text = public_document(name, checked_bytes(root, name)).decode()
        titles = headings.split("|")
        excerpt = extract(text, titles)
        if ident == "hosts":
            excerpt += f"\n\nCLI ・ collect-all --target-hosts {option.metavar or option.dest.upper()}\n{option.help}"
        if re.search(r"https?://", excerpt) or len(excerpt.encode()) > 4096:
            raise ValueError(ident)
        chapters.append(
            dict(
                id=ident,
                source=name,
                heading=" ／ ".join(titles),
                text=excerpt,
                terms=terms.split("|"),
                sha256=hashlib.sha256(excerpt.encode()).hexdigest(),
            )
        )
    version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    return (
        json.dumps(
            dict(format=1, version=version, chapters=chapters),
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
        )
        + "\n"
    ).encode()


if __name__ == "__main__":
    data = build(ROOT)
    (ROOT / "alred/webui/data/ai-manual.json").write_bytes(data)
    (ROOT / "alred/webui/ai_manual_hash.py").write_text(
        f'# Generated by scripts.build_ai_manual\nDIGEST = "{hashlib.sha256(data).hexdigest()}"\n'
    )
