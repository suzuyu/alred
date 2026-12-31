"""Initial server inspection and an explicitly confirmed, operator or workspace operation."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import PurePosixPath
import re
import shutil
import stat

from .clab_environment import LocalProbeRunner, ProbeError, probe, repository
from .clab_image_archive import matches_id
from .clab_servers import ServerError, _path
from .clab_ssh_probe import SSHProbeRunner
from .lab_images import image

USER = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
TOOLS = (
    "id",
    "getent",
    "awk",
    "test",
    "stat",
    "cat",
    "getconf",
    "uname",
    "grep",
    "rpm",
    "which",
    "readlink",
    "findmnt",
    "sha256sum",
    "systemctl",
    "getenforce",
    "ip",
    "mkdir",
    "docker",
    "containerlab",
)


def require(ok, message="初回診断の入力を確認してください。"):
    if not ok:
        raise ServerError(message)


def valid_root(path):
    return (
        _path(path)
        and len(path) <= 1024
        and len(PurePosixPath(path).parts) <= 32
        and re.fullmatch(r"/[a-zA-Z0-9_./+-]+", path)
    )


def validate(value):
    if isinstance(value, dict) and value.get("stage") == "smoke":
        from .clab_smoke import validate as smoke_plan

        return smoke_plan(value)
    require(
        isinstance(value, dict)
        and not value.keys()
        - {
            "stage",
            "username",
            "account",
            "network",
            "subnet",
            "root",
            "images",
            "provision",
            "sudo_login",
        }
    )
    plan = dict(
        stage="diagnose",
        account="new",
        network="offline",
        subnet="",
        root="",
        images={},
    )
    plan.update(value)
    plan.setdefault("username", "clab" if plan["account"] == "new" else "")
    require(
        all(
            isinstance(v, str)
            for k, v in plan.items()
            if k not in ("images", "provision", "sudo_login")
        )
    )
    if "provision" in plan or "sudo_login" in plan:
        from .clab_operator import valid_actions

        require(
            plan["stage"] == "diagnose"
            and plan["username"]
            and valid_actions(plan.get("provision"))
            and type(plan.get("sudo_login", False)) is bool
        )
    require(
        plan["stage"] in ("connect", "diagnose")
        and plan["account"] in ("new", "existing")
        and plan["network"] in ("direct", "proxy", "offline")
    )
    require(
        USER.fullmatch(plan["username"])
        or (plan["account"] == "existing" and not plan["username"]),
        "ユーザー名は英小文字または _ で始まる 32 文字以内の英小文字・数字・_・- で指定してください。",
    )
    if plan["root"]:
        plan["root"] = plan["root"].rstrip("/")
        require(
            valid_root(plan["root"]), "実行先には正規化した絶対パスを指定してください。"
        )
    if plan["subnet"]:
        try:
            plan["subnet"] = str(ipaddress.IPv4Network(plan["subnet"]))
        except ValueError:
            raise ServerError("管理 IPv4 subnet を確認してください。") from None
    require(isinstance(plan["images"], dict) and len(plan["images"]) <= 64)
    from .project import ProjectError

    for ref, method in plan["images"].items():
        require(method in ("local", "alred", "registry"))
        try:
            image(ref)
        except ProjectError as exc:
            raise ServerError(str(exc)) from exc
    return plan


def runner_for(session, server, check):
    options = dict(endpoint=server["docker_endpoint"], timeout=12, check=check)
    if session:
        return SSHProbeRunner(session, **options)
    runner = LocalProbeRunner(
        binaries={k: shutil.which(k, path=PATH) for k in ("docker", "containerlab")},
        **options,
    )
    runner.binaries.update(
        {k: shutil.which(k, path=PATH) for k in TOOLS if k not in runner.binaries}
    )
    return runner


def read(run, *argv):
    """Only module-owned argv templates reach the bounded transport."""
    try:
        result = run._execute(argv)
        return result["returncode"], result["stdout"].strip()
    except (TimeoutError, ProbeError):
        return None, ""


def output(run, *argv):
    status, text = read(run, *argv)
    return text if status == 0 else ""


def flag(run, *argv):
    status, _ = read(run, *argv)
    return {0: True, 1: False}.get(status)


def number(value):
    return int(value) if re.fullmatch(r"[0-9]{1,18}", value) else None


def identity(run):
    user = output(run, "id", "-un")
    uid = number(output(run, "id", "-u"))
    require(
        uid is not None and USER.fullmatch(user),
        "接続ユーザーまたは UID を確認できません。",
    )
    return dict(user=user, uid=uid)


def account(run, login, plan):
    name = plan["username"] or login["user"]
    new = plan["account"] == "new"
    code, line = read(run, "getent", "passwd", name)
    result = dict(name=name, status="未確認", home=None, uid=None)
    if code == 2 and name != login["user"]:
        result.update(
            status="新規作成予定" if new else "ユーザーなし",
            home="/home/" + name if new else None,
        )
    elif code == 0 and len(line.splitlines()) == 1:
        fields = line.split(":")
        if (
            len(fields) == 7
            and fields[0] == name
            and number(fields[2]) is not None
            and valid_root(fields[5])
        ):
            uid = int(fields[2])
            other = output(run, "getent", "passwd", fields[2]).split(":")[0]
            # NSS resolves a single row. Also check for local aliases without
            # returning the password database to the caller.
            unique = flag(
                run,
                "awk",
                "-F:",
                "-v",
                "u=" + str(uid),
                "-v",
                "n=" + name,
                "$1 == n || $3 == u { if ($1 != n || $3 != u || ++seen > 1) exit 1 }",
                "/etc/passwd",
            )
            status = (
                "UID を確認"
                if other != name or unique is not True
                else "同名あり"
                if new
                else "本人確認済み"
                if (name, uid) == (login["user"], login["uid"])
                else "対象ユーザーで再接続"
            )
            result.update(status=status, home=fields[5], uid=uid)
    return result


def directory(run, path):
    code, text = read(run, "stat", "-c", "%f %u %d %i", "--", str(path))
    if code == 0 and re.fullmatch(r"[0-9a-fA-F]{1,8}( [0-9]{1,22}){3}", text):
        mode, uid, dev, ino = text.split()
        return int(mode, 16), int(uid), dev, ino
    return None


def inspect_root(run, path, uid):
    result = dict(path=path, status="未確認")
    if not valid_root(path):
        return result
    root = PurePosixPath(path)
    for parent in reversed(root.parents):
        info = directory(run, parent)
        if not info:
            return result
        mode, owner, *_ = info
        if (
            not stat.S_ISDIR(mode)
            or owner not in {0, uid}
            or (mode & 0o022 and not (owner == 0 and mode & stat.S_ISVTX))
        ):
            return dict(path=path, status="親の所有者・権限・symlink を確認")
    result["parent"] = info
    info = directory(run, path)
    if info:
        mode, owner, *_ = info
        result["status"] = (
            "適合"
            if stat.S_ISDIR(mode) and owner == uid and stat.S_IMODE(mode) == 0o700
            else "種別・所有者・権限を確認"
        )
    elif (
        uid != 0
        and result["parent"][1] == uid
        and not result["parent"][0] & 0o022
        and all(flag(run, "test", op, str(root.parent)) for op in ("-x", "-w"))
        and flag(run, "test", "-e", path) is False
        and flag(run, "test", "-L", path) is False
    ):
        result["status"] = "作成可能"
    return result


def capacity(run, path):
    raw = output(run, "stat", "-f", "-c", "%S %b %a %c %d", "--", path)
    if re.fullmatch(r"[0-9]{1,22}( [0-9]{1,22}){4}", raw):
        unit, total, free, inodes, available = map(int, raw.split())
        if unit and total and free <= total and available <= inodes:
            return dict(
                total_bytes=unit * total,
                free_bytes=unit * free,
                free_inodes=available if inodes else None,
            )
    return None


def routes(run, subnet):
    if not subnet:
        return "未指定"
    try:
        rows = json.loads(
            output(run, "ip", "-j", "-4", "route", "show", "table", "all")
        )
        if not isinstance(rows, list) or not rows:
            return "未確認"
        for row in rows:
            dest = row["dst"]
            if dest not in ("default", "0.0.0.0/0") and ipaddress.IPv4Network(
                subnet
            ).overlaps(ipaddress.IPv4Network(dest, strict=False)):
                return "経路重複"
        return "取得経路に重複なし"
    except (ValueError, KeyError, TypeError, RecursionError):
        return "未確認"


def system(run, subnet):
    from .lab_start_resources import available_cpu
    info = output(run, "cat", "/etc/os-release")
    os_data = {}
    for key in ("ID", "VERSION_ID", "PRETTY_NAME"):
        m = re.search(r"^" + key + r'="?([a-zA-Z0-9 ()._+-]{1,128})"?$', info, re.M)
        os_data[key] = m[1] if m else None
    mem = output(run, "cat", "/proc/meminfo")

    def memory(name):
        match = re.search(r"^" + name + r":\s+([0-9]{1,18}) kB$", mem, re.M)
        return int(match[1]) // 1024 if match else None

    def known(args, allowed):
        value = output(run, *args)
        return value if value in allowed else "未確認"

    cpu = number(output(run, "getconf", "_NPROCESSORS_ONLN"))
    status, firewall = read(run, "systemctl", "is-active", "firewalld")
    if (status, firewall) not in ((0, "active"), (3, "inactive"), (3, "failed")):
        firewall = "未確認"
    return dict(
        os=os_data,
        architecture=known(("uname", "-m"), ("x86_64", "aarch64", "ppc64le", "s390x")),
        cpu=cpu,
        available_cpu=available_cpu(cpu, output(run, "cat", "/proc/loadavg")),
        memory_mib=memory("MemTotal"),
        available_mib=memory("MemAvailable"),
        virtualization=flag(run, "grep", "-Eq", r"\b(vmx|svm)\b", "/proc/cpuinfo"),
        kvm={
            key: flag(run, "test", op, "/dev/kvm")
            for key, op in (("device", "-c"), ("read", "-r"), ("write", "-w"))
        },
        selinux=known(("getenforce",), ("Enforcing", "Permissive", "Disabled")),
        firewalld=firewall,
        routes=routes(run, subnet),
    )


def tool(run, name, rpm, observation):
    command = observation["commands"][name + "_version"]
    code, text = read(run, "rpm", "-q", "--qf", "%{VERSION}", rpm)
    version = observation.get(name + "_version") or observation.get(
        name + "_client_version"
    )
    if name == "docker" and not version:
        match = re.fullmatch(
            r"Docker version ([0-9][A-Za-z0-9.+_-]*)(?:, build [A-Za-z0-9.+_-]+)?",
            output(run, "docker", "--version"),
        )
        version = match[1] if match else None
    if version and not re.fullmatch(r"[a-zA-Z0-9 .,:+_()-]{1,128}", version):
        version = None
    status = "未確認"
    if version:
        status = "導入済み"
    elif command["status"] == "PARSE_UNSUPPORTED":
        status = "応答形式非対応"
    elif command["exit_code"] == 127 and code == 1 and "is not installed" in text:
        status = "未導入"
    elif code == 0:
        status = "RPM あり・利用未確認"
    elif command["exit_code"] == 126:
        status = "実行権限不足"
    return dict(
        status=status,
        version=version,
        rpm_present=True
        if code == 0
        else False
        if code == 1 and "is not installed" in text
        else None,
    )


def installation(run, tool, network):
    """An RPM receipt or the first-install marker alone does not identify the executable."""

    def real(path):
        if path and valid_root(path):
            value = output(run, "readlink", "-f", "--", path)
            if valid_root(value):
                return value
        return ""

    selected = (
        run.binaries["containerlab"] or ""
        if isinstance(run, LocalProbeRunner)
        else output(run, "which", "containerlab")
    )
    if not valid_root(selected):
        selected = ""
    binary = real(selected)
    status, version = read(run, "rpm", "-q", "--qf", "%{VERSION}", "containerlab")
    rpm = (
        version
        if status == 0 and re.fullmatch(r"[0-9][0-9a-zA-Z_.+-]{0,63}", version)
        else ""
    )
    managed = ""
    owner = ""
    if rpm:
        for path in output(run, "rpm", "-ql", "containerlab").splitlines():
            if path.endswith("/bin/containerlab"):
                managed = real(path)
                if managed:
                    break
    if binary and status in (0, 1):
        value = output(run, "rpm", "-qf", "--qf", "%{NAME}", binary)
        if re.fullmatch(r"[a-zA-Z0-9_.+-]{1,80}", value):
            owner = value
    mode = output(run, "stat", "-Lc", "%u:%g %a", "--", binary) if binary else ""
    marker = flag(run, "test", "-e", "/etc/containerlab/suid_setup_done")
    state = "照合不能"
    if binary and rpm and managed:
        if binary != managed:
            state = "併存・別実体が優先"
        elif owner == "containerlab" and (tool["version"] or "").lstrip("v") == rpm:
            state = "RPM 管理"
    elif status == 127:
        state = (
            "非 RPM 環境"
            if flag(run, "test", "-d", "/var/lib/rpm") is False
            else "照合不能"
        )
    elif tool["rpm_present"] is False and status == 1:
        if binary and not owner:
            state = "手動配置"
        elif tool["status"] == "未導入" and not selected:
            state = "未導入"
    source = {
        "direct": "公式配布元から対象版の RPM を取得",
        "proxy": "許可済み Proxy 経由で公式 RPM を取得。直接接続への切替は禁止",
        "offline": "閉域外で公式 RPM・依存物・検証情報を揃え、承認済み媒体で搬入",
    }[network]
    guide = {
        "RPM 管理": "再導入は不要です。起動権限の不足項目だけを確認してください。",
        "照合不能": "PATH、RPM 所有、実行版、権限を確認してください。照合が済むまで移行・試験を保留します。",
        "非 RPM 環境": "OS の導入手順に沿って実行ファイルと権限を確認してください。",
        "併存・別実体が優先": "同じ版でも別の実行物です。管理者が旧実体を退避し、RPM のパスで再診断してください。",
    }.get(
        state,
        (
            "権限が適合すれば現状維持も可能です。移行時は旧実体を退避します。"
            if binary
            else ""
        )
        + source
        + "。",
    )
    if state in ("未導入", "手動配置", "併存・別実体が優先"):
        guide += (
            " OS 管理者が版・CPU・依存・署名とハッシュ・導入時処理を照合し、既存サービスと初回接続者の権限を維持します。"
            "復元時は今回の変更だけを戻し、退避した実体・所有者・モード・所属を照合します。"
        )
    return dict(
        state=state,
        selected=selected,
        binary=binary,
        rpm_path=managed,
        rpm_version=rpm,
        owner=owner,
        mode=mode if re.fullmatch(r"[0-9]+:[0-9]+ [0-7]{3,4}", mode) else "",
        marker=marker,
        guide=guide
        + " clab_admins の存在と運用ユーザーの所属、SUID、マウントを本人で再診断してください。",
    )


def docker_state(run, observation):
    if observation.get("daemon_id"):
        return "応答あり"
    code, state = read(run, "systemctl", "is-active", "docker")
    if (
        code == 3
        and state in ("inactive", "failed")
        and observation["commands"]["docker_version"]["exit_code"] != 127
    ):
        return "サービス停止"
    if observation["socket"]["present"] and observation["socket"]["writable"] is False:
        return "socket 権限不足"
    return "未確認"


def image_plan(plan, inventory, catalog, project):
    rows = []
    for ref, method in plan["images"].items():
        digest = "@" in ref
        repo, _, tag = ref.partition("@") if digest else ref.rpartition(":")
        name = repository(repo)
        current = [
            i
            for i in inventory["images"]
            if i["repository"] == name
            and (tag in i["repo_digests"] if digest else tag == i["tag"])
        ]
        matches = [
            i
            for i in catalog
            if (project in i["allowed_projects"] or "*" in i["allowed_projects"])
            and i["inspection"]["reference"] == ref
        ]
        state = "配置済み" if current else "未配置"
        candidates = []
        if method == "alred":
            candidates = [i["id"] for i in matches]
            if not matches:
                state = "対象の archive を登録"
            elif len(matches) > 1:
                state = "複数の archive を確認"
            elif current and not matches_id(
                matches[0]["inspection"], current[0]["image_id"]
            ):
                state = "TAG 競合・導入保留"
            elif not current:
                state = "登録済み・導入前確認へ"
        if not inventory["image_inventory_complete"]:
            state = "配置未確認"
            if method == "alred":
                state += " ／ " + ("登録済み" if matches else "対象の archive を登録")
        rows.append(
            dict(
                reference=ref,
                source=method,
                status=state,
                archives=candidates,
                image_ids=sorted({item["image_id"] for item in current})
                if inventory["image_inventory_complete"]
                else [],
            )
        )
    return rows


def instructions(report, *, ssh=False):
    plan = report["plan"]
    account = report["account"]
    name = account["name"]
    path = report["directory"]["path"]
    steps = []

    def step(item, action, verify):
        current, target, authority, impact = {
            "専用ユーザー": (
                account["status"],
                name,
                "OS 管理者",
                "アカウントとホームの新規作成",
            ),
            "実行ユーザー": (
                account["status"],
                name,
                "OS 管理者・実行ユーザー",
                "接続先と認証方法の確認",
            ),
            "運用ユーザーの SSH 鍵": (
                "未確認",
                name + " で鍵認証",
                "OS 管理者・Alred 管理者",
                "公開鍵によるログインの許可",
            ),
            "登録の競合": (
                "、".join(report["conflicts"]),
                "重複なし",
                "Alred 管理者",
                "変更後は環境確認が失効",
            ),
            "実行ディレクトリ": (
                report["directory"]["status"],
                (path or "作業場所") + "（0700）",
                "実行ユーザー",
                "新規ディレクトリのみ",
            ),
            "取得経路": (
                plan["network"],
                "承認した配布元のみ",
                "OS 管理者",
                "配布元と外部通信の制限",
            ),
            "Docker daemon": (
                report["daemon"],
                "登録 socket で応答あり",
                "OS 管理者",
                "起動はホストのネットワークに影響",
            ),
            "Docker 利用権限": (
                report["daemon"],
                "実行ユーザーで応答あり",
                "OS 管理者",
                "権限の拡大に注意",
            ),
            "Containerlab 起動権限": (
                name + " の起動条件を要確認",
                "所属・実行ファイル・マウント条件に適合",
                "OS 管理者",
                "root 相当の権限を持つ利用者の範囲に注意",
            ),
            "N9Kv": (
                "KVM 要確認",
                "ゲストから利用可能",
                "仮想化基盤管理者",
                "設定変更に VM 停止が必要な場合あり",
            ),
            "管理網": (
                report["system"]["routes"],
                "経路の重複なし",
                "ネットワーク管理者",
                "他のラボとの重複を確認",
            ),
        }.get(item, ("未確認", "指定版を使用可能", "OS 管理者", "依存パッケージの変更"))
        if item in ("docker", "containerlab"):
            current = report[item]["status"]
        for row in report["images"]:
            if item == row["reference"]:
                current, target, authority, impact = (
                    row["status"],
                    row["source"],
                    "配布管理者",
                    "Image の追加とディスク消費",
                )
        steps.append(
            dict(
                item=item,
                current=current,
                target=target,
                authority=authority,
                impact=impact,
                action=action,
                verify=verify,
            )
        )

    if account["status"] == "新規作成予定" or (
        ssh and account["status"] == "ユーザーなし"
    ):
        step(
            "専用ユーザー",
            f"管理者が getent passwd {name} で未作成と確認し、作成が承認された場合に限り useradd -m {name} で作成します。",
            "作成後はホームと UID を照合し、診断では既存の運用ユーザーとして名前を指定します。",
        )
    elif ssh and account["status"] == "対象ユーザーで再接続":
        step(
            "実行ユーザー",
            f"{name} は登録済みです。管理者に UID と用途を確認し、再作成せずに本人の SSH 接続を準備します。",
            f"{name} で再診断して UID とホームを確認します。",
        )
    elif account["status"] != "本人確認済み":
        step(
            "実行ユーザー",
            "同名の場合は別名を選ぶか既存ユーザーを選びます。名前と UID を管理者に確認してください。",
            "対象ユーザーの SSH 設定を選び、本人として再診断します。",
        )
    if ssh and account["status"] in (
        "ユーザーなし",
        "新規作成予定",
        "対象ユーザーで再接続",
    ):
        step(
            "運用ユーザーの SSH 鍵",
            f"鍵認証を使う場合は Alred 側で秘密鍵を管理し、{name} の ~/.ssh/authorized_keys に対応する公開鍵だけを管理者が登録します。既存の鍵は保持します。",
            f"別セッションで接続を確認し、実行サーバーの SSH 接続先に {name} と秘密鍵参照を設定して、本人で再診断します。",
        )
    if report["conflicts"]:
        step(
            "登録の競合",
            "重複する実行先は共用するか、重ならない作業場所を指定します。",
            "既存データを移動せず、再診断します。",
        )
    if ssh and account["status"] != "本人確認済み":
        step(
            "実行ディレクトリ",
            "運用ユーザー本人で再診断するまで作成を保留します。",
            "再診断後に登録先と本人所有の親ディレクトリを確認します。",
        )
    elif report["directory"]["status"] != "適合":
        step(
            "実行ディレクトリ",
            f"実行ユーザーで mkdir -m 0700 -- {path}"
            if report["directory"]["status"] == "作成可能" and not report["conflicts"]
            else "実行ユーザーのホーム、親ディレクトリと既存データを確認します。既存の権限は一括変更しません。",
            "登録先とパスを合わせ、本人所有・0700・親に symlink がないことを確認します。",
        )
    system = report["system"]
    steps_by_network = {
        "direct": "承認した Docker と Containerlab の配布元を選択し、版と署名を照合します。",
        "proxy": "DNF と Docker daemon の Proxy を別々に設定します。許可 URL、除外先、組織 CA を確認し、認証情報は各管理者が保護します。直接接続に切り替えません。",
        "offline": "同じ OS 系列・アーキテクチャ用の依存 RPM、署名鍵と checksum を持ち込み、外部 repo を無効にして内部 repo または持込資材だけを使用します。",
    }
    step(
        "取得経路",
        steps_by_network[plan["network"]],
        "検証を無効化せず、使用する配布元と版を確認します。",
    )
    rocky = (
        system["os"]["ID"] == "rocky"
        and (system["os"]["VERSION_ID"] or "").split(".")[0] == "9"
    )
    for item, packages, verify in [
        (
            "docker",
            "docker-ce docker-ce-cli containerd.io",
            "docker version と docker info で daemon を確認します。",
        ),
        (
            "containerlab",
            "containerlab",
            "containerlab version --json で導入版を確認します。",
        ),
    ]:
        status = report[item]["status"]
        if status != "導入済み":
            action = "導入状況と対応 OS を管理者が確認します。既存版は上書きしません。"
            if status == "未導入" and rocky:
                action = (
                    "Rocky Linux 9 用の "
                    + packages
                    + " と依存 RPM を検証してオフラインで導入します。"
                    if plan["network"] == "offline"
                    else "承認済みの RPM リポジトリ設定後に管理者が dnf install "
                    + packages
                    + " で版と依存関係を確認して導入します。"
                )
            step(item, action, verify)
    if ssh and account["status"] != "本人確認済み":
        step(
            "Docker 利用権限",
            f"今回の結果は {report['login']['user']} での確認です。初回診断のために権限を追加する必要はありません。",
            f"{name} で再診断し、権限不足の場合にだけ管理者が付与の可否を判断します。",
        )
    elif report["daemon"] != "応答あり":
        step(
            "Docker daemon",
            "導入後に管理者がサービスを確認し、必要な場合だけ systemctl start docker を実施します。",
            "既存サービスの再起動は行わず、登録 Unix socket で再確認します。",
        )
        step(
            "Docker 利用権限",
            "docker グループは root 相当です。管理者が対象ユーザーと付与の可否を個別に判断します。",
            "実行ユーザーで新たに SSH 接続し、権限と daemon 応答を再確認します。",
        )
    if (
        ssh
        and account["status"] == "本人確認済み"
        and report.get("launch_access") in ("GROUP_UNCONFIRMED", "SUID_UNCONFIRMED")
    ):
        from .clab_operator import launch_advice

        step(
            "Containerlab 起動権限",
            launch_advice(report.get("launch_checks")),
            "clab_admins は root 相当です。グループ作成や SUID の変更は自動で行いません。設定後に運用ユーザーで再接続し、「サーバーを診断」を実行してください。",
        )
    if not system["virtualization"] or not system["kvm"]["device"]:
        step(
            "N9Kv",
            "KVM ホスト側の Nested Virtualization とゲストの /dev/kvm を確認します。",
            "起動後に N9Kv 内の QEMU で KVM 利用を確認します。Linux 単独の試験には不要です。",
        )
    if system["routes"] != "取得経路に重複なし":
        step(
            "管理網",
            "管理 IPv4 subnet を指定し、既存の経路や Docker network との競合を解消します。",
            "起動前にもう一度照合します。",
        )
    for row in report["images"]:
        step(
            row["reference"],
            {
                "local": "配置済みの Image のみ使用します。",
                "alred": "Container image 管理で Docker save archive を登録し、対象 Project・サーバーで導入前確認後、個別に配布します。",
                "registry": ("内部" if plan["network"] == "offline" else "許可された")
                + " Registry から管理者が手動取得します。",
            }[row["source"]],
            "別経路へ切り替えず、再診断で Image ID と TAG を照合します。",
        )
    return steps


def overlaps(server, path, others, profiles):
    if not path:
        return []

    def address(item):
        if item["transport"] == "local":
            return ("local",)
        key = item["ssh_profile"]
        profile = profiles.get(key)
        return (
            (profile["host"].lower(), profile["port"]) if profile else ("profile", key)
        )

    root = PurePosixPath(path)
    conflicts = []
    for other in others:
        if other["id"] != server["id"] and address(other) == address(server):
            other_root = PurePosixPath(other["runtime_root"])
            if root.is_relative_to(other_root) or other_root.is_relative_to(root):
                conflicts.append(other["id"])
    return sorted(conflicts)


def preparation(report, server):
    """Host preparation is independent of any lab's resource or start approval."""
    if server["transport"] == "ssh" and report["account"]["status"] != "本人確認済み":
        return "account"
    for tool_name in ("docker", "containerlab"):
        if report[tool_name]["status"] != "導入済み":
            return tool_name
    if report["daemon"] != "応答あり" or not report["inventory_complete"]:
        return "daemon"
    if report["account"]["status"] != "本人確認済み":
        return "account"
    root = report["directory"]
    if (
        report["conflicts"]
        or root["path"] != server["runtime_root"]
        or root["status"] != "適合"
    ):
        return "workspace"
    system = report["system"]
    if not (
        system["os"]["ID"]
        and system["cpu"]
        and system["memory_mib"]
        and report["capacity"]
        and report["capacity_path"] == root["path"]
    ):
        return "resources"
    return "ready"


def inspect(run, server, plan, context, others, profiles, catalog, project):

    login = identity(run)
    if isinstance(run, SSHProbeRunner):
        require(
            run.session.username == login["user"],
            "SSH 接続ユーザーと実行ユーザーが一致しません。",
        )
    report = dict(
        observed_at=datetime.now(timezone.utc).isoformat(),
        schema_version=1,
        server_id=server["id"],
        revision=server["revision"],
        login=login,
        plan=plan,
        runtime_ready=False,
        created=False,
    )
    if plan["stage"] == "connect":
        return report
    user = account(run, login, plan)
    path = plan["root"] or (user["home"] + "/alred-clab" if user["home"] else "")
    root = inspect_root(run, path, user["uid"])
    conflicts = overlaps(server, path, others, profiles)
    report["creation_eligible"] = (
        not conflicts
        and root["status"] == "作成可能"
        and user["status"] == "本人確認済み"
    )
    if (
        server.get("allow_create_root")
        and report["creation_eligible"]
        and path == server["runtime_root"]
    ):
        binding = [server, plan, login, user, root, context]
        report["confirmation"] = hashlib.sha256(
            json.dumps(binding, sort_keys=True).encode()
        ).hexdigest()
    location = (
        path
        if root["status"] == "適合"
        else str(PurePosixPath(path).parent)
        if root["status"] == "作成可能"
        else None
    )
    system_data = system(run, plan["subnet"])
    from .lab_management import discover
    docker_directory = None

    def observe(name, argv):
        nonlocal docker_directory
        response = run(name, argv)
        if name == "docker_info" and response["returncode"] == 0:
            try:
                info = json.loads(response["stdout"])
                if isinstance(info, dict) and valid_root(info.get("DockerRootDir")):
                    docker_directory = info["DockerRootDir"]
            except (ValueError, RecursionError):
                pass
        return response

    observation = probe(
        observe,
        server_id=server["id"],
        revision=server["revision"],
        endpoint=server["docker_endpoint"],
        check=run.check,
    )
    socket = server["docker_endpoint"][7:]
    observation["management_networks"] = discover(run, server["docker_endpoint"])
    observation["socket"] = dict(
        present=flag(run, "test", "-S", socket),
        writable=flag(run, "test", "-w", socket),
    )
    report.update(
        socket=observation["socket"],
        system=system_data,
        account=user,
        directory=root,
        conflicts=conflicts,
        capacity=capacity(run, location or "/"),
        capacity_path=location or "/",
        docker_path=docker_directory,
        docker_capacity=capacity(run, docker_directory) if docker_directory else None,
        docker=tool(run, "docker", "docker-ce-cli", observation),
        containerlab=tool(run, "containerlab", "containerlab", observation),
        daemon=docker_state(run, observation),
        environment={k: v for k, v in observation.items() if k != "socket"},
        inventory_complete=observation["image_inventory_complete"],
        images=image_plan(plan, observation, catalog, project),
    )
    report["installation"] = installation(run, report["containerlab"], plan["network"])
    if server["transport"] == "ssh":
        from .clab_operator import launch_diagnosis, operator_groups

        report["launch_access"], report["launch_checks"] = launch_diagnosis(
            run, login["uid"]
        )
        if user["status"] != "本人確認済み" and not plan.get("provision"):
            report["operator_groups"] = operator_groups(run, user)
    report["steps"] = instructions(report, ssh=server["transport"] == "ssh")
    return report


@contextmanager
def exclusive(store):
    import fcntl
    from pathlib import Path

    lock = Path(store).with_name(".clab-setup.lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and info.st_nlink == 1
            and not info.st_mode & 0o077
        )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ServerError(
                "作業場所を設定中です。完了後に再診断してください。",
                "CLAB_SERVER_CONFLICT",
            ) from None
        yield
    finally:
        os.close(fd)


def execute(
    run, server, plan, confirmation, context, store, resources, project, *, audit=None
):
    """Rebuild from the current registry and OS. Never accept a serialized result."""
    plan = validate(plan)
    if plan.get("provision"):
        from .clab_operator import authorize, process

        authorize(server, plan)
    run.check()
    others, profiles, catalog = resources()
    report = inspect(run, server, plan, context, others, profiles, catalog, project)
    if plan.get("provision"):
        require(
            not overlaps(server, server["runtime_root"], others, profiles)
            and not overlaps(server, "/home/" + plan["username"], others, profiles),
            "同じ実行先の作業場所または専用ホームの重複を確認してください。",
        )
        process(run, server, report, context, store, confirmation, audit)
        report["preparation"] = "account"
        report["steps"] = instructions(report, ssh=True)
        return report
    if confirmation is None:
        if plan["stage"] == "diagnose":
            report["preparation"] = preparation(report, server)
        return report
    if not confirmation or confirmation != report.get("confirmation"):
        raise ServerError(
            "作業場所の設定条件が変わりました。再診断してください。",
            "CLAB_SERVER_CONFLICT",
        )
    path = server["runtime_root"]
    with exclusive(store):
        others, profiles, _ = resources()
        login = identity(run)
        if (
            login != report["login"]
            or account(run, login, plan) != report["account"]
            or inspect_root(run, path, login["uid"]) != report["directory"]
            or overlaps(server, path, others, profiles)
        ):
            raise ServerError(
                "ユーザーまたは作業場所が変わりました。再診断してください。",
                "CLAB_SERVER_CONFLICT",
            )
        if audit:
            audit("started")
        run.check()
        try:
            response = run._execute(("mkdir", "-m", "0700", "--", path))
        except (ProbeError, TimeoutError, OSError) as exc:
            raise ServerError(
                "作成結果は未確認です。再送せず再診断してください。",
                "CLAB_SETUP_UNKNOWN",
            ) from exc
        final = inspect_root(run, path, login["uid"])
        if response["returncode"] or final["status"] != "適合":
            raise ServerError(
                "作成後の確認に失敗しました。再診断してください。", "CLAB_SETUP_UNKNOWN"
            )
        report.update(
            directory=final,
            created=True,
            capacity=capacity(run, path),
            capacity_path=path,
        )
        if audit:
            audit("verified")
        report["preparation"] = preparation(report, server)
        report.pop("confirmation")
        report["steps"] = instructions(report, ssh=server["transport"] == "ssh")
    return report


def registry_inputs(db, server, profiles):
    from .clab_servers import get
    from .clab_image_catalog import listing

    current = get(db, server["id"])
    if current != server or not current["enabled"]:
        raise ServerError("登録情報を再確認してください。", "CLAB_SERVER_CONFLICT")
    others = [
        dict(id=key, **json.loads(config))
        for key, config in db.execute("SELECT id,config FROM clab_servers")
    ]
    catalog = (
        listing(db)
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='clab_image_artifacts'"
        ).fetchone()
        else []
    )
    return others, profiles, catalog


def add_parser(commands):
    from .ssh_bastion_cli import add_arguments

    p = commands.add_parser(
        "setup",
        help="Inspect a registered server and print setup steps. Use --confirmation for approved operator or directory changes.",
    )
    p.add_argument("--store", default=".alred/clab-servers.sqlite3")
    p.add_argument("--server-id", required=True)
    p.add_argument("--server-revision", type=int, required=True)
    p.add_argument(
        "--plan",
        required=True,
        help="Setup plan JSON (stage: connect, diagnose or smoke, optional SSH provision actions and sudo_login)",
    )
    p.add_argument(
        "--confirmation",
        help="Confirm the directory hash, one-time SSH operator plan token, or smoke action hash",
    )
    p.add_argument(
        "--reason",
        help="Required for stage smoke. Use action run with approve=start-ping-stop-destroy for one isolated Linux pair test including diagnosis and cleanup. Use action preview with pattern linux, image, boot, link or l2 and optional method installed, missing or transfer, choice, L2 linux_choice and linux_method, N9Kv cpu and memory_mib and optional external_network (SSH linux, boot or l2 only) to inspect YAML and obtain the one-use run plan. For manual recovery specify action prepare, start, ping, stop, destroy or inspect. After prepare, include test_id. Confirm each change with --confirmation.",
    )
    add_arguments(p)
    p.set_defaults(func=cli)


def cli(args):
    import sqlite3
    import sys
    from pathlib import Path
    from .clab_registry_store import readonly
    from .clab_servers import get
    from .project import ProjectError, load_text
    from .ssh_bastion import BastionError, load, trust_digest
    from .ssh_bastion_cli import configured, project_id
    from .webui.config import WebUIError

    try:
        plan = validate(load_text(args.plan))
        with readonly(args.store) as db:
            server = get(db, args.server_id)
            require(
                server["enabled"] and server["revision"] == args.server_revision,
                "登録 revision と有効状態を確認してください。",
            )
            project = project_id()
            metadata_id = project
            if (
                project
                and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='project_identities'"
                ).fetchone()
            ):
                row = db.execute(
                    "SELECT scope_id FROM project_identities WHERE metadata_id=?",
                    (project,),
                ).fetchone()
                if row:
                    project = row[0]
            require(
                "*" in server["allowed_projects"]
                or project in server["allowed_projects"],
                "許可された Project から実行してください。",
            )
            if plan.get("action")=="preview":
                from .clab_smoke import lab
                from .clab_trials import preview
                lab(Path.cwd(), metadata_id)
                print(json.dumps(preview(db,server,project,metadata_id,plan),ensure_ascii=False,indent=2))
                return 0
        if plan.get("provision"):
            from .clab_operator import authorize

            authorize(server, plan)
        with configured(args, purpose="server") as session:
            require(
                bool(session) == (server["transport"] == "ssh"),
                "登録した接続方式を指定してください。",
            )

            def profiles():
                if not session:
                    return {}
                record = args._ssh_bastion_record
                path = Path(record["source_path"])
                doc, digest = load(path)
                name = record["profile_id"]
                require(
                    server["ssh_profile"] == name
                    and digest == record["source_sha256"]
                    and trust_digest(doc, doc["ssh_profiles"][name], path.parent)
                    == record["known_hosts_sha256"],
                    "SSH 経路またはホスト鍵を再確認してください。",
                )
                return doc["ssh_profiles"]

            def resources():
                with readonly(args.store) as db:
                    return registry_inputs(db, server, profiles())

            def check():
                if plan["stage"] == "smoke":
                    from .clab_smoke import lab

                    lab(Path.cwd(), metadata_id)
                profiles()
                with readonly(args.store) as db:
                    require(
                        get(db, server["id"]) == server, "登録内容が変更されました。"
                    )

            def audit(state):
                # Never keep a writer transaction open over an SSH operation.
                # A started event without verification requires reinspection.
                from .clab_registry_store import transaction

                with transaction(args.store) as db:
                    require(
                        get(db, server["id"]) == server, "登録内容が変更されました。"
                    )
                    db.execute(
                        "INSERT INTO clab_server_events(actor,action,server_id,revision,at) VALUES (?,?,?,?,?)",
                        (
                            f"cli-uid-{os.getuid()}",
                            f"setup.operator.{state}"
                            if plan.get("provision")
                            else f"setup.mkdir.{state}",
                            server["id"],
                            server["revision"],
                            datetime.now(timezone.utc).isoformat(),
                        ),
                    )

            context = [
                "cli",
                os.getuid(),
                project,
                session.description() if session else None,
                session.credentials.method if session else None,
            ]
            if plan["stage"] == "smoke":
                from .clab_smoke import execute as smoke

                def progress(tid, action):
                    # Losing a progress consumer must not interrupt teardown.
                    try:
                        print(f"試験 ID {tid}  {action}", file=sys.stderr, flush=True)
                    except OSError:
                        pass

                result = smoke(
                    runner_for(session, server, check),
                    server,
                    plan,
                    args.confirmation,
                    context,
                    args.store,
                    resources,
                    project,
                    session=session,
                    reason=args.reason,
                    identity=metadata_id,
                    directory=Path.cwd(),
                    progress=progress if plan["action"] == "run" else None,
                )
                check()
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 2 if plan["action"] == "run" and not result["passed"] else 0
            result = execute(
                runner_for(session, server, check),
                server,
                plan,
                args.confirmation,
                context,
                args.store,
                resources,
                project,
                audit=audit,
            )
            check()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ServerError, ProjectError, BastionError, ProbeError, WebUIError) as exc:
        print(
            json.dumps(dict(code=exc.code, message=str(exc)), ensure_ascii=False),
            file=sys.stderr,
        )
    except (OSError, sqlite3.Error, EOFError):
        print(
            "CLAB_SETUP_UNKNOWN 登録情報・実行先を再診断してください。", file=sys.stderr
        )
    return 2
