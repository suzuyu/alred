"""Opt-in SSH operator provisioning. No caller-supplied commands or key material."""

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

import paramiko

from .clab_environment import ProbeError
from .clab_servers import ServerError
from .webui.config import private_directory, read_private, atomic_private

ACTIONS = ("user", "key", "docker", "clab_admins")
NAME = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
GROUPS = ACTIONS[2:]


class OperatorError(ServerError):
    """User-facing guidance only. Never include SSH output or exception text."""


def require(ok, msg="専用ユーザーの設定条件を確認してください。"):
    if not ok:
        raise OperatorError(msg)


def valid_actions(values):
    return (
        isinstance(values, list)
        and 0 < len(values) <= len(ACTIONS)
        and all(v in ACTIONS for v in values)
        and len(values) == len(set(values))
    )


def valid_policy(value):
    return (
        isinstance(value, dict)
        and set(value) == {"username", "actions"}
        and isinstance(value["username"], str)
        and NAME.fullmatch(value["username"])
        and value["username"] not in ("root", "nobody")
        and valid_actions(value["actions"])
    )


def authorize(server, plan):
    policy = server.get("operator_setup")
    require(
        server["transport"] == "ssh"
        and server["enabled"]
        and valid_policy(policy)
        and plan["stage"] == "diagnose"
        and plan["username"] == policy["username"]
        and valid_actions(plan["provision"])
        and set(plan["provision"]) <= set(policy["actions"]),
        "登録した SSH サーバーの専用ユーザー名と自動設定の許可項目を確認してください。",
    )


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def key_info(run, server, name, uid, create=False):
    # Never reuse the bootstrap identity. Bind the credential to the pinned target.
    session = run.session
    scope = [
        server["id"],
        session.profile["host"],
        session.profile["port"],
        session.known_hosts_sha256,
        name,
        uid,
    ]
    ref = ".ssh-credentials/clab-" + digest(scope) + ".key"
    path = Path(session.base) / ref
    if create:
        private_directory(path.parent)
    if path.parent.exists() or path.parent.is_symlink():
        info = path.parent.lstat()
        require(
            stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o077,
            "Alred の秘密鍵保管先の所有者と権限を確認してください。",
        )
    if create and not path.exists():
        key = paramiko.RSAKey.generate(3072)
        with io.StringIO() as buf:
            key.write_private_key(buf)
            fd = os.open(
                path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
            with os.fdopen(fd, "wb") as stream:
                stream.write(buf.getvalue().encode("ascii"))
                stream.flush()
                os.fsync(stream.fileno())
    if not path.exists() and not path.is_symlink():
        return ref, None, None
    try:
        raw = read_private(path, maximum=16384, single_link=True)
        key = paramiko.RSAKey.from_private_key(io.StringIO(raw.decode("ascii")))
    except (paramiko.SSHException, ValueError, UnicodeError) as exc:
        raise OperatorError(
            "保存済みの専用鍵を確認してください。上書きしません。"
        ) from exc
    fingerprint = "SHA256:" + base64.b64encode(
        hashlib.sha256(key.asbytes()).digest()
    ).decode().rstrip("=")
    return ref, fingerprint, key.get_name() + " " + key.get_base64()


# Runs as the non-root target only. A restricted or commented matching key
# must never be turned into an unrestricted login by appending another copy.
KEY_PROGRAM = r"""
import os,sys,stat,fcntl
home,uid,public=sys.argv[1:]
def check(ok):
    if not ok: raise SystemExit(2)
def owned(fd,kind):
    s=os.fstat(fd)
    check(kind(s.st_mode) and s.st_uid==int(uid) and not s.st_mode&0o022)
    return s
check(os.getuid()==int(uid)>=1000 and os.geteuid()==int(uid))
os.umask(0o077)
flags=os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY
parent=os.open(home,flags)
owned(parent,stat.S_ISDIR)
try: os.mkdir('.ssh',0o700,dir_fd=parent)
except FileExistsError: pass
folder=os.open('.ssh',flags,dir_fd=parent)
owned(folder,stat.S_ISDIR)
fd=os.open('authorized_keys',os.O_RDWR|os.O_APPEND|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600,dir_fd=folder)
fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
s=owned(fd,stat.S_ISREG)
check(s.st_nlink==1 and s.st_size<=1048576)
data=os.read(fd,1048577)
check(len(data)==s.st_size)
line=public.encode('ascii')+b' alred-clab'
if line not in data.splitlines():
    check(public.split()[1].encode('ascii') not in data)
    chunk=(b'\n' if data and not data.endswith(b'\n') else b'')+line+b'\n'
    check(os.write(fd,chunk)==len(chunk))
    os.fsync(fd)
os.lseek(fd,0,0)
check(line in os.read(fd,1052672).splitlines())
print('verified')
"""


def privileged(run, login, plan, command, *, target=None, preview=False):
    options = {}
    if login["uid"] == 0:
        if preview:
            return True
        argv = (
            ("/usr/sbin/runuser", "-u", target, "--", *command) if target else command
        )
    else:
        args = ["/usr/bin/sudo", "-k"]
        if plan.get("sudo_login"):
            credentials = run.session.credentials
            password = credentials.password
            require(
                credentials.method == "runtime-password"
                and password
                and not any(c in password for c in "\r\n\0"),
                "sudo には今回の SSH パスワード認証が必要です。",
            )
            raw = (password + "\n").encode()
            options = dict(input_stream=io.BytesIO(raw), input_size=len(raw))
            args.extend(("-S", "-p", ""))
        else:
            args.append("-n")
        if target:
            args.extend(("-u", target))
        if preview:
            args.append("-l")
        argv = (*args, "--", *command)
    result = run._execute(argv, **options)
    return result["returncode"] == 0 and (
        preview or not target or result["stdout"].strip() == "verified"
    )


def group_record(run, name):
    from .clab_setup import read

    require(name in GROUPS)
    code, text = read(run, "getent", "group", name)
    if code == 2:
        return None, "グループなし"
    fields = text.split(":")
    if (
        code != 0
        or len(fields) != 4
        or fields[0] != name
        or not re.fullmatch(r"[0-9]{1,10}", fields[2])
    ):
        return None, "未確認"
    return int(fields[2]), None


def group_id(run, name, *, required=False):
    gid, issue = group_record(run, name)
    if required and issue == "グループなし":
        product = "Docker" if name == "docker" else "Containerlab"
        raise OperatorError(
            f"{name} グループがありません。{product} の導入状況を管理者に確認してください。"
            f"他の項目だけを準備する場合は、{name} を選択から外して再度確認してください。"
        )
    require(
        not required or not issue,
        f"{name} グループを照合できません。実行先で所属とグループ情報を確認してください。",
    )
    return gid


def operator_groups(run, account):
    """Read-only hints for the target account, independent of the login session."""
    missing = account["status"] in ("ユーザーなし", "新規作成予定")
    member = (
        groups(run, account["name"])
        if account["status"] == "対象ユーザーで再接続"
        else None
    )
    result = {}
    for name in GROUPS:
        gid, issue = group_record(run, name)
        if issue or not gid:
            result[name] = issue or "未確認"
        elif missing:
            result[name] = "ユーザー作成前"
        elif member is None:
            result[name] = "未確認"
        else:
            result[name] = "所属済み" if gid in member else "未所属"
    return result


def groups(run, name=None):
    from .clab_setup import read

    code, text = read(run, "id", "-G", *((name,) if name else ()))
    if (
        code
        or not text
        or not all(re.fullmatch(r"[0-9]{1,10}", n) for n in text.split())
    ):
        return None
    return sorted(set(map(int, text.split())))


def check_account(run, name, account):
    from .clab_setup import read, directory

    home = "/home/" + name
    parent = directory(run, "/home")
    require(
        parent and stat.S_ISDIR(parent[0]) and parent[1] == 0 and not parent[0] & 0o022,
        "/home の所有者と権限を確認してください。",
    )
    if account["status"] in ("ユーザーなし", "新規作成予定"):
        require(
            all(read(run, "test", op, home)[0] == 1 for op in ("-e", "-L")),
            "作成予定のホームが存在するか確認できません。手動で確認してください。",
        )
        return None
    info = directory(run, home)
    uid = account["uid"]
    require(
        account["status"] in ("対象ユーザーで再接続", "本人確認済み")
        and uid is not None
        and 1000 <= uid < 65534
        and account["home"] == home
        and info
        and stat.S_ISDIR(info[0])
        and info[1] == uid
        and not info[0] & 0o022,
        "同名・UID・専用ホームを確認してください。既存ユーザーは名前を指定して確認します。",
    )
    code, record = read(run, "getent", "-s", "files", "passwd", name)
    parts = record.split(":")
    require(
        code == 0
        and len(parts) == 7
        and parts[0] == name
        and parts[2] == str(uid)
        and parts[5] == home
        and parts[6] not in ("/bin/false", "/sbin/nologin", "/usr/sbin/nologin"),
        "ログイン可能なローカル専用アカウントを確認してください。",
    )
    return info


def command(action, name, uid, public=None):
    if action == "user":
        return ("/usr/sbin/useradd", "-m", "-d", "/home/" + name, "--", name)
    if action == "key":
        return (
            "/usr/bin/python3",
            "-I",
            "-S",
            "-c",
            KEY_PROGRAM,
            "/home/" + name,
            str(uid),
            public,
        )
    require(action in GROUPS)
    return ("/usr/sbin/usermod", "-a", "-G", action, "--", name)


def snapshot(run, server, report):
    from .clab_setup import read

    plan, login, user = report["plan"], report["login"], report["account"]
    name = user["name"]
    info = check_account(run, name, user)
    actions = [a for a in ACTIONS if a in plan["provision"]]
    require(
        info or "user" in actions,
        "運用ユーザーがありません。作成も選ぶか管理者が準備してください。",
    )
    selected = [a for a in actions if a in GROUPS]
    gids = {a: group_id(run, a, required=True) for a in selected}
    require(
        all(gids.values()) and len(set(gids.values())) == len(gids),
        "対象グループの GID が 0 または重複しています。Docker・Containerlab の標準導入を確認してください。",
    )
    member = groups(run, name) if info and selected else []
    require(member is not None, "グループ所属を確認できません。")
    pending = [
        a for a in actions if not (a == "user" and info) and gids.get(a) not in member
    ]
    previous = None
    if "key" in actions:
        require(
            read(run, "test", "-x", "/usr/bin/python3")[0] == 0,
            "公開鍵の登録には実行先の Python 3 が必要です。",
        )
        if info:
            _, previous, _ = key_info(run, server, name, user["uid"])
    return dict(
        home=info,
        account=user,
        login=login,
        groups=gids,
        member=member,
        pending=pending,
        fingerprint=previous,
        conflicts=report["conflicts"],
    )


def process(run, server, report, context, store, confirmation, audit):
    """An approval is origin-specific, short-lived and consumed before any mutation."""
    from .clab_setup import account, identity, exclusive

    plan = report["plan"]
    authorize(server, plan)
    name = plan["username"]
    login = report["login"]
    require(
        name == report["account"]["name"] and name != login["user"],
        "初回設定は運用ユーザーとは別の管理用 SSH ユーザーで実施してください。",
    )
    require(not report["conflicts"], "登録先の競合を解消してください。")
    report.pop("confirmation", None)
    report["creation_eligible"] = False
    with exclusive(store):
        state = snapshot(run, server, report)
        pending = state["pending"]
        binding = digest([server, plan, context, state, run.session.known_hosts_sha256])
        marker = Path(store).with_name(
            ".clab-operator-" + digest([server["id"], context[:2]])
        )
        detail = report["provisioning"] = dict(
            pending=pending,
            skipped=[a for a in plan["provision"] if a not in pending],
            fingerprint=state["fingerprint"],
            applied=[],
        )
        if not confirmation:
            require(confirmation is None)
            marker.unlink(missing_ok=True)
            detail["authority"] = "root" if login["uid"] == 0 else "sudo"
            for action in pending:
                if action == "key" and not state["home"]:
                    continue
                cmd = command(action, name, state["account"]["uid"], "preview")
                if not privileged(
                    run,
                    login,
                    plan,
                    cmd,
                    target=name if action == "key" else None,
                    preview=True,
                ):
                    detail["authority"] = "未確認"
                    return
            if pending:
                token = secrets.token_hex(32)
                atomic_private(
                    marker, json.dumps([time.time(), digest([binding, token])]).encode()
                )
                detail["confirmation"] = token
            return
        try:
            issued, proof = json.loads(read_private(marker, single_link=True))
        except (FileNotFoundError, ValueError, TypeError):
            raise OperatorError(
                "未確認または使用済みです。再診断してください。"
            ) from None
        require(
            pending
            and audit
            and isinstance(confirmation, str)
            and re.fullmatch("[a-f0-9]{64}", confirmation)
            and 0 <= time.time() - issued <= 600
            and secrets.compare_digest(proof, digest([binding, confirmation])),
            "設定条件が変わったか確認期限が切れました。再診断してください。",
        )
        marker.unlink()
        expected = state["account"]
        for action in pending:
            run.check()
            require(
                identity(run) == login and account(run, login, plan) == expected,
                "実行先のユーザーが変わりました。再診断してください。",
            )
            require(
                check_account(run, name, expected) == state["home"],
                "ホームが変わりました。再診断してください。",
            )
            if action in GROUPS:
                require(
                    group_id(run, action) == state["groups"][action],
                    "グループが変わりました。",
                )
            audit(action + ".started")
            public = None
            try:
                if action == "key":
                    ref, fp, public = key_info(
                        run, server, name, expected["uid"], create=True
                    )
                    require(public and state["fingerprint"] in (None, fp))
                    detail.update(credential_ref=ref, fingerprint=fp)
                success = privileged(
                    run,
                    login,
                    plan,
                    command(action, name, expected["uid"], public),
                    target=name if action == "key" else None,
                )
                if not success:
                    raise ServerError(
                        "設定結果を確認できません。sudo と対象の状態を再診断してください。",
                        "CLAB_SETUP_UNKNOWN",
                    )
                if action == "user":
                    plan_existing = dict(plan, account="existing")
                    expected = account(run, login, plan_existing)
                    state["home"] = check_account(run, name, expected)
                    require(state["home"], "作成したユーザーを再確認してください。")
                    plan = plan_existing
                if action in GROUPS:
                    require(
                        state["groups"][action] in (groups(run, name) or []),
                        "所属を再確認してください。",
                    )
                require(
                    account(run, login, plan) == expected,
                    "運用ユーザーの再照合に失敗しました。",
                )
            except (TimeoutError, ProbeError, OSError, EOFError, ServerError) as exc:
                audit(action + ".unknown")
                raise ServerError(
                    f"{name} の {action} は結果未確認です。確認済みは {', '.join(detail['applied']) or 'なし'} です。残りを停止しました。再送せずユーザー・公開鍵・所属を確認してください。",
                    "CLAB_SETUP_UNKNOWN",
                ) from exc
            audit(action + ".verified")
            detail["applied"].append(action)
        report["account"] = expected
        report["preparation"] = "account"


def launch_diagnosis(run, uid):
    """Check independent prerequisites even if the first one is missing."""
    from .clab_setup import output

    if uid == 0:
        return "ROOT", {}
    gid, issue = group_record(run, "clab_admins")
    member = groups(run) if gid else None
    group = issue or "未確認"
    if member is not None:
        group = "所属済み" if gid in member else "未所属"
    from .clab_environment import LocalProbeRunner

    binary = (
        (run.binaries["containerlab"] or "")
        if isinstance(run, LocalProbeRunner)
        else output(run, "which", "containerlab")
    )
    state, mount = "実行ファイル未確認", "未確認"
    if re.fullmatch(r"/[A-Za-z0-9_./+-]+", binary):
        match = re.fullmatch(
            r"([0-9]+) ([0-7]{3,4})", output(run, "stat", "-Lc", "%u %a", "--", binary)
        )
        if match:
            mode = int(match[2], 8)
            issues = []
            if match[1] != "0":
                issues.append("root 所有でない")
            if mode & 0o022:
                issues.append("グループまたは他者が書込可能")
            if not mode & stat.S_ISUID:
                issues.append("SUID なし")
            if not mode & 0o111:
                issues.append("実行権限なし")
            state = "・".join(issues) or "適合"
        options = output(
            run, "findmnt", "-n", "-o", "VFS-OPTIONS", "--target", binary
        ).split(",")
        if "nosuid" in options or "noexec" in options:
            mount = "・".join(k for k in ("nosuid", "noexec") if k in options)
        elif ("ro" in options or "rw" in options) and all(
            re.fullmatch(r"[a-zA-Z0-9_.=-]+", k) for k in options
        ):
            mount = "適合"
    checks = dict(group=group, binary=state, mount=mount)
    if group != "所属済み":
        return "GROUP_UNCONFIRMED", checks
    if state != "適合" or mount != "適合":
        return "SUID_UNCONFIRMED", checks
    return "GROUP_AND_SUID", checks


def launch_access(run, uid):
    return launch_diagnosis(run, uid)[0]


def launch_advice(checks):
    """Use only classified results. Never include raw SSH output in a message."""
    if not checks:
        return "運用ユーザーで再診断し、起動条件を確認してください。"
    notes = []
    group = checks["group"]
    if group == "グループなし":
        if checks["binary"] == "適合":
            notes.append(
                "SUID が有効で実行できる全員が root 相当になる恐れがあります。管理者が利用者の範囲を確認するまで起動を控えてください。"
            )
        notes.append(
            "clab_admins グループがありません。管理者が Containerlab の標準導入とグループ作成を確認してください。"
        )
    elif group == "未所属":
        notes.append(
            "現在のセッションは clab_admins に未所属です。管理者が所属を確認し、必要な場合のみ追加してください。"
        )
    elif group != "所属済み":
        notes.append("clab_admins の取得結果を管理者に確認してください。")
    if checks["binary"] != "適合":
        notes.append(
            f"実行ファイルは「{checks['binary']}」です。管理者が配布元、root 所有、書込権限と SUID を確認してください。"
        )
    if checks["mount"] != "適合":
        notes.append(
            f"マウント条件は「{checks['mount']}」です。管理者が findmnt で実行ファイルの配置先を確認してください。"
        )
    return " ".join(notes)
