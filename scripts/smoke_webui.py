"""Offline packaged WebUI HTTPS smoke. Only a private temporary loopback server."""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import signal
import socket
import ssl
import subprocess
import tempfile
import time
from urllib.request import HTTPCookieProcessor, HTTPSHandler, Request, build_opener


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--command", required=True, help="Executable command to smoke-test"
    )
    args = parser.parse_args()
    command = shlex.split(args.command)
    if "/" in command[0] or "\\" in command[0]:
        command[0] = str(Path(command[0]).resolve())
    with tempfile.TemporaryDirectory(prefix="alred-webui-smoke-") as folder:
        root = Path(folder) / "project"
        subprocess.run(
            [
                *command,
                "project",
                "init",
                "--directory",
                str(root),
                "--name",
                "release-smoke",
                "--environment",
                "lab",
            ],
            cwd=folder,
            stdin=subprocess.DEVNULL,
            check=True,
        )
        password = "Smoke-9!" + secrets.token_urlsafe(24)
        secret = root / "initial"
        secret.write_text(password)
        secret.chmod(0o600)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        url = f"https://127.0.0.1:{port}"
        with (root / "output.log").open("w+") as output:
            proc = subprocess.Popen(
                [
                    *command,
                    "webui",
                    "--port",
                    str(port),
                    "--open-browser=false",
                    "--tls-mode",
                    "self-signed",
                    "--initial-admin-password-file",
                    str(secret),
                ],
                cwd=root,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=os.name == "posix",
            )
            try:
                start = time.monotonic()
                end = start + 180
                while time.monotonic() < end:
                    if proc.poll() is not None:
                        raise RuntimeError((root / "output.log").read_text())
                    try:
                        context = ssl.create_default_context(
                            cafile=str(root / ".alred/webui/tls/server.crt")
                        )
                        opener = build_opener(
                            HTTPSHandler(context=context),
                            HTTPCookieProcessor(http.cookiejar.CookieJar()),
                        )
                        with opener.open(url, timeout=1) as response:
                            html = response.read().decode()
                        break
                    except OSError:
                        time.sleep(0.05)
                else:
                    raise RuntimeError(
                        "WebUI readiness timeout: "
                        + (root / "output.log")
                        .read_text()[-1200:]
                        .replace(password, "[redacted]")
                    )
                print(f"HTTPS ready in {time.monotonic() - start:.1f}s", flush=True)
                secret.unlink()
                for asset in re.findall(r'(?:src|href)="(/assets/[^\"]+)"', html):
                    with opener.open(url + asset, timeout=30) as response:
                        assert response.status == 200 and response.read()
                with opener.open(url + "/api/v1/auth/csrf", timeout=30) as response:
                    challenge = json.load(response)["csrf_token"]
                request = Request(
                    url + "/api/v1/auth/login",
                    data=json.dumps(
                        {"username": "admin", "password": password}
                    ).encode(),
                    headers={
                        "Content-Type": "application/json",
                        "Origin": url,
                        "X-CSRF-Token": challenge,
                    },
                )
                with opener.open(request, timeout=30) as response:
                    session = json.load(response)
                assert (
                    session["user"]["username"] == "admin"
                    and not session["user"]["must_change_password"]
                )
                with opener.open(url + "/api/v1/scopes", timeout=30) as response:
                    assert json.load(response) == {"items": []}
                # The first request generates the complete schema in the frozen worker.
                with opener.open(url + "/api/v1/openapi.json", timeout=180) as response:
                    assert "/api/v1/auth/password" in json.load(response)["paths"]
                request = Request(
                    url + "/api/v1/auth/logout",
                    data=b"{}",
                    headers={
                        "Content-Type": "application/json",
                        "Origin": url,
                        "X-CSRF-Token": session["csrf_token"],
                    },
                )
                with opener.open(request, timeout=30) as response:
                    assert json.load(response)["logged_out"]
                print(
                    "WebUI HTTPS, bundled assets, login, scopes, OpenAPI and logout: PASS"
                )
                if os.name == "posix":
                    os.killpg(proc.pid, signal.SIGINT)
                    if proc.wait(timeout=15) != 0:
                        raise RuntimeError("WebUI did not exit cleanly after Ctrl+C")
                    print("WebUI foreground shutdown: PASS")
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
            assert password not in (root / "output.log").read_text()


if __name__ == "__main__":
    main()
