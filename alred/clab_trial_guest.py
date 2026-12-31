"""Only fixed checks inside the isolated, identity-verified vrnetlab wrappers."""

import re
import time

from . import lab_lifecycle as life
from .clab_environment import ProbeError

# The default lab bootstrap identity is confined to the wrapper's loopback.
# TOFU lasts for the lifetime of this one disposable container. No host secrets.
GUEST = r"""
import os, pty, select, sys, time
pid, fd = pty.fork()
if not pid:
    os.execv("/usr/bin/ssh",["ssh","-F","/dev/null","-o","ConnectTimeout=3",
        "-o","StrictHostKeyChecking=accept-new","-o","UserKnownHostsFile=/tmp/alred-trial-host",
        "-o","PreferredAuthentications=password","-o","NumberOfPasswordPrompts=1",
        "admin@127.0.0.1",sys.argv[1]])
end=time.monotonic()+10
buf=b""
sent=False
while time.monotonic()<end:
    if not select.select([fd],[],[],0.2)[0]:continue
    try: data=os.read(fd,4096)
    except OSError: break
    if not data:break
    buf+=data
    if len(buf)>65536:sys.exit(2)
    if not sent and buf.lower().rstrip().endswith(b"password:"):
        os.write(fd,b"admin\n")
        sent=True
        buf=b""
else:sys.exit(2)
if not sent or os.waitpid(pid,0)[1]:sys.exit(1)
sys.stdout.buffer.write(buf)
"""


def guest(run, row, command):
    from .clab_smoke import SOCKET, setup

    run.check()
    code, text = setup.read(
        run,
        "docker",
        "--host",
        SOCKET,
        "exec",
        row["container_id"],
        *life.WRAPPER_PYTHON,
        "-I",
        "-S",
        "-c",
        GUEST,
        command,
    )
    return text.replace("\r", "") if code == 0 else ""


def valid(text, regex):
    return len(re.findall(regex, text, re.M | re.I)) == 1


def ready(run, row, pattern):
    version = guest(run, row, "show version")
    if not valid(version, r"^[ \t]*NXOS:[ \t]+version[ \t]+10\.[\w.()/-]+"):
        return False
    if pattern == "boot":
        return True
    ports = (1, 2) if pattern == "l2" else (1,)
    for i in ports:
        if not valid(
            guest(run, row, f"show interface ethernet1/{i}"), rf"^Ethernet1/{i} is up\b"
        ):
            return False
    if pattern == "link":
        peer = "nx2" if row["hostname"] == "nx1" else "nx1"
        return valid(
            guest(run, row, "show lldp neighbors"),
            rf"^[ \t]*{peer}(?:\([^)]*\))?[ \t]+Eth(?:ernet)?1/1[ \t]+[^\n]*[ \t]Eth(?:ernet)?1/1[ \t]*$",
        )
    return valid(
        guest(run, row, "show vlan id 100"), r"^[ \t]*100[ \t]+\S+[ \t]+active\b"
    )


def guest_ping(text):
    matches = re.findall(
        r"^(\d+) packets transmitted, (\d+) (?:packets )?received,", text, re.M
    )
    if len(matches) != 1:
        return {"status": "送信不明"}
    sent, received = map(int, matches[0])
    if not 0 <= received <= sent <= 3:
        return {"status": "欠測"}
    return dict(
        status="合格" if sent == received == 3 else "損失",
        sent=sent,
        received=received,
        lost=sent - received,
    )


def isolated_management(run, rows, pattern):
    """vrnetlab waits for an extra eth* when data ports exist."""
    from .clab_smoke import SOCKET, command

    if pattern not in ("link", "l2"):
        return
    for row in rows:
        if row["kind"] != "cisco_n9kv":
            continue
        cid = row["container_id"]
        prefix = ("docker", "--host", SOCKET)
        life.require(
            row["state"] == "running"
            and life.ID.fullmatch(cid)
            and command(
                run,
                *prefix,
                "inspect",
                "--format",
                "{{.HostConfig.NetworkMode}} {{len .HostConfig.PortBindings}}",
                cid,
            )
            == "none 0",
            "N9Kv の隔離を確認できません。",
        )
        ip = (*prefix, "exec", cid, "ip")
        links = command(run, *ip, "-o", "link", "show")
        names = set(re.findall(r"^\d+: (eth\d+)(?:@[^:]+)?:", links, re.M))
        life.require(
            names == ({"eth1"} if pattern == "link" else {"eth1", "eth2"}),
            "N9Kv のデータ用インターフェイスを確認できません。",
        )
        command(run, *ip, "link", "add", "eth0", "type", "dummy")
        check = command(run, *ip, "-o", "link", "show", "eth0")
        life.require(
            "state DOWN" in check
            and not command(run, *ip, "-o", "address", "show", "dev", "eth0"),
            "管理用ダミーの隔離を確認できません。",
        )


def wait(
    run, session, snapshot, pattern, report, *, clock=time.monotonic, sleep=time.sleep
):
    from .clab_smoke import SOCKET, command

    deadline = clock() + 1200
    while clock() < deadline:
        run.check()
        rows, _ = snapshot()
        guests = [n for n in rows if n["kind"] == "cisco_n9kv"]
        life.require(
            len(guests) == (2 if pattern == "link" else 1)
            and all(n["state"] == "running" for n in rows),
            "試験機器の稼働状態が変わりました。",
        )
        kvm = {
            n["container_id"]
            for n in life.observe_kvm(session, SOCKET, rows, run.check)
            if n["state"] == "OBSERVED"
        }
        status = {}
        for row in guests:
            cid = row["container_id"]
            life.require(
                command(
                    run,
                    "docker",
                    "--host",
                    SOCKET,
                    "inspect",
                    "--format",
                    "{{.HostConfig.NetworkMode}} {{len .HostConfig.PortBindings}}",
                    cid,
                )
                == "none 0",
                "N9Kv に管理接続または公開ポートがあります。",
            )
            # vrnetlab can replace guest SSH keys during first-boot provisioning.
            # Pin a key only after the wrapper has finished, never re-pin on mismatch.
            health = command(
                run,
                "docker",
                "--host",
                SOCKET,
                "inspect",
                "--format",
                "{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}",
                cid,
            )
            status[row["hostname"]] = (
                "KVM 起動待ち"
                if cid not in kvm
                else "N9Kv の起動完了待ち"
                if health != "healthy"
                else "確認済み"
                if ready(run, row, pattern)
                else "NX-OS 応答・設定待ち"
            )
        report(status)
        if clock() < deadline and all(v == "確認済み" for v in status.values()):
            return
        for _ in range(5):
            run.check()
            if clock() >= deadline:
                break
            sleep(1)
    raise ProbeError("20 分以内に KVM・NX-OS と試験条件を確認できませんでした。")
