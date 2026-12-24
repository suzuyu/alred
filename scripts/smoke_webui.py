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
import sqlite3
import ssl
import subprocess
import tempfile
import time
from urllib.request import (
    HTTPCookieProcessor,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)


def check_ai_policy(opener, url, session, password, scopes):
    """Only the temporary installation. No endpoint or model registration."""

    def get(path):
        with opener.open(url + "/api/v1/" + path, timeout=30) as response:
            return json.load(response)

    policy = get("ai/policy")
    for step, enabled in enumerate((False, True, False)):
        if step:
            request = Request(
                url + "/api/v1/ai/policy",
                data=json.dumps(
                    dict(
                        current_password=password,
                        chat=enabled,
                        mcp=False,
                        pat_days=30,
                        limits={},
                        budget=0,
                    )
                ).encode(),
                headers={
                    "Content-Type": "application/json",
                    "Origin": url,
                    "X-CSRF-Token": session["csrf_token"],
                    "If-Match": str(policy["revision"]),
                },
            )
            with opener.open(request, timeout=30) as response:
                session = json.load(response)
            updated = get("ai/policy")
            assert updated["revision"] == policy["revision"] + 1
            policy = updated
        assert policy["chat"] == enabled and not policy["mcp"]
        assert policy["budget"] == 0 and not policy["active_tokens"]
        assert get("ai/providers") == {"items": []}
        assert get("scopes") == scopes
    print("AI Chat disabled / enabled / disabled, no providers, unchanged scopes: PASS")
    return session


def executable(value):
    command = shlex.split(value)
    if "/" in command[0] or "\\" in command[0]:
        command[0] = str(Path(command[0]).absolute())
    return command


def verify_installation(root, version):
    state = root / ".alred/webui"
    marker = json.loads((state / "initialized.json").read_text())
    assert marker["schema_version"] == version

    def check_database(path, expected):
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        try:
            assert db.execute("PRAGMA quick_check").fetchall() == [("ok",)]
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            metadata = dict(db.execute("SELECT key, value FROM metadata"))
            assert metadata["database_id"] == marker["database_id"]
            assert int(metadata["schema_version"]) == expected
        finally:
            db.close()

    check_database(state / "accounts.sqlite3", version)
    backups = sorted((state / "schema-backups").glob("schema-*.sqlite3"))
    for schema, path in zip(range(10, version), backups, strict=True):
        assert path.name.startswith(f"schema-{schema}-")
        check_database(path, schema)
    return marker["database_id"], backups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ai-policy",
        action="store_true",
        help="Check AI Chat policy transitions in the temporary installation",
    )
    parser.add_argument(
        "--command", required=True, help="Executable command to smoke-test"
    )
    parser.add_argument(
        "--upgrade-from",
        help="Initialize with an isolated 0.3.0a1 executable and test upgrade and restart",
    )
    args = parser.parse_args()
    command = executable(args.command)
    previous = executable(args.upgrade_from) if args.upgrade_from else None
    if previous:
        version = subprocess.check_output([*previous, "--version"], text=True)
        if not version.strip() or version.split()[-1] != "0.3.0a1":
            parser.error("--upgrade-from requires 0.3.0a1")
    with tempfile.TemporaryDirectory(prefix="alred-webui-smoke-") as folder:
        root = Path(folder)
        project_dir = root / "project"
        initialized = subprocess.run(
            [
                *(previous or command),
                "project",
                "init",
                "--directory",
                str(project_dir),
                "--name",
                "release-smoke",
                "--environment",
                "lab",
            ],
            cwd=folder,
            stdout=subprocess.PIPE if previous else None,
            stdin=subprocess.DEVNULL,
            check=True,
        )
        password = "Smoke-9!" + secrets.token_urlsafe(24)
        secret = root / "initial"
        secret.write_text(password)
        secret.chmod(0o600)
        if previous:
            project = json.loads(initialized.stdout)["project"]
            serve(previous, root, password, secret, False, project)
            db_id, _ = verify_installation(root, 10)
            serve(command, root, password, None, args.ai_policy, project)
            upgraded = verify_installation(root, 13)
            assert upgraded[0] == db_id
            serve(command, root, password, None, args.ai_policy, project)
            assert verify_installation(root, 13) == upgraded
            inspected = subprocess.check_output(
                [*command, "project", "inspect", "--project-dir", str(project_dir)], cwd=folder
            )
            assert json.loads(inspected)["project"] == project
            print(
                "0.3.0a1 upgrade, Project, DB identity, schema backups and restart: PASS"
            )
        else:
            serve(command, project_dir, password, secret, args.ai_policy)


def serve(command, root, password, secret, ai_policy, project=None):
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
                *(["--initial-admin-password-file", str(secret)] if secret else []),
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
                        ProxyHandler({}),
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
            if secret:
                secret.unlink()
            for asset in re.findall(r'(?:src|href)="(/assets/[^\"]+)"', html):
                with opener.open(url + asset, timeout=30) as response:
                    assert response.status == 200 and response.read()
            with opener.open(url + "/api/v1/auth/csrf", timeout=30) as response:
                challenge = json.load(response)["csrf_token"]
            request = Request(
                url + "/api/v1/auth/login",
                data=json.dumps({"username": "admin", "password": password}).encode(),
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
            if project and secret:
                request = Request(
                    url + "/api/v1/admin/projects",
                    data=json.dumps(
                        dict(
                            directory="project",
                            name=project["name"],
                            environment=project["environment"],
                            owner_username="admin",
                            current_password=password,
                            reason="Synthetic upgrade test",
                        )
                    ).encode(),
                    headers={
                        "Content-Type": "application/json",
                        "Origin": url,
                        "X-CSRF-Token": session["csrf_token"],
                    },
                )
                with opener.open(request, timeout=30) as response:
                    session = json.load(response)
                assert session["result"]["id"] == project["id"]
            with opener.open(url + "/api/v1/scopes", timeout=30) as response:
                scopes = json.load(response)
            if project:
                assert [s["id"] for s in scopes["items"]] == [project["id"]]
                inventory = url + "/api/v1/projects/" + project["id"] + "/inventory"
                with opener.open(inventory, timeout=30) as response:
                    assert json.load(response)["rows"] == []
            else:
                assert scopes == {"items": []}
            if project and not secret:
                with opener.open(url + "/api/v1/help/reader", timeout=30) as response:
                    chapters = json.load(response)["chapters"]
                assert any(
                    chapter["heading"] == "0.3.0a1 から 0.4.0a1 への更新"
                    and chapter["blocks"]
                    for chapter in chapters
                )
                print("Upgrade instructions in bundled help: PASS")
            # The first request generates the complete schema in the frozen worker.
            with opener.open(url + "/api/v1/openapi.json", timeout=180) as response:
                assert "/api/v1/auth/password" in json.load(response)["paths"]
            if ai_policy:
                session = check_ai_policy(opener, url, session, password, scopes)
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
