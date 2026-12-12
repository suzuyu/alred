"""Local mode-separated Config Git publication; no shell, remote, or Web DB."""

import json
import os
from pathlib import Path
import shutil
import subprocess

from .collection_catalog import CatalogError, encoded, sha
from .config_body import project_config
from .runtime_locks import LockRoot


class ConfigGit:
    def __init__(self, catalog):
        self.catalog = catalog
        self.root = catalog.path("config-git")
        self.root.mkdir(mode=0o700, exist_ok=True)
        catalog.safe(self.root, directory=True)
        self.lock = LockRoot(self.root / ".locks")
        self.git = shutil.which("git", path=os.defpath)
        if not self.git:
            raise CatalogError(
                "CONFIG_GIT_UNAVAILABLE", "Git executable が見つかりません。"
            )

    def run(self, repo, *args, data=None, allow_missing=False, strip=True):
        env = dict(
            PATH=os.defpath,
            LANG="C",
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_SYSTEM=os.devnull,
            GIT_TERMINAL_PROMPT="0",
            GIT_NO_REPLACE_OBJECTS="1",
            GIT_AUTHOR_NAME="alred",
            GIT_AUTHOR_EMAIL="alred@localhost",
            GIT_COMMITTER_NAME="alred",
            GIT_COMMITTER_EMAIL="alred@localhost",
        )
        try:
            result = subprocess.run(
                [
                    self.git,
                    "-c",
                    "core.hooksPath=/dev/null",
                    "-c",
                    "commit.gpgsign=false",
                    "-c",
                    "gc.auto=0",
                    "--git-dir=" + str(repo),
                    *args,
                ],
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CatalogError(
                "CONFIG_GIT_FAILED", "Git 処理に失敗しました。再試行してください。"
            ) from exc
        if result.returncode and not (allow_missing and result.returncode == 1):
            # Never echo Git stderr: it can contain paths or Config values.
            raise CatalogError(
                "CONFIG_GIT_FAILED", "Git の整合性と容量を確認してください。"
            )
        return (result.stdout.strip() if strip else result.stdout) if not result.returncode else None

    def initialize(self, mode):
        if mode not in ("sanitized", "verbatim"):
            raise CatalogError("CONFIG_GIT_MODE", "保存 mode が不正です。")
        repo = self.catalog.path("config-git/" + mode)
        receipt_dir = self.catalog.path("config-git/receipts-" + mode)
        for directory in (repo, receipt_dir):
            directory.mkdir(mode=0o700, exist_ok=True)
            self.catalog.safe(directory, directory=True)
        marker = self.catalog.path("config-git/" + mode + ".json")
        expected = encoded(
            dict(schema_version=1, scope_id=self.catalog.scope_id, mode=mode)
        )
        if marker.exists():
            if self.catalog.read(marker, 4096) != expected:
                raise CatalogError(
                    "CONFIG_GIT_IDENTITY", "Git 保存先の mode・scope が一致しません。"
                )
        elif any(repo.iterdir()):
            raise CatalogError(
                "CONFIG_GIT_IDENTITY",
                "識別情報のない既存 repository は使用できません。",
            )
        else:
            # Marker first allows retry after interruption during git init.
            self.catalog.atomic(marker, expected)
        for path in repo.rglob("*"):
            if path.is_symlink():
                raise CatalogError(
                    "CONFIG_GIT_INTEGRITY", "Git 保存先の symlink は使用できません。"
                )
        if not (repo / "HEAD").exists():
            self.run(repo, "init", "--bare", "--object-format=sha1", "--template=")
            self.run(repo, "symbolic-ref", "HEAD", "refs/heads/config")
        if self.run(repo, "rev-parse", "--is-bare-repository") != b"true":
            raise CatalogError(
                "CONFIG_GIT_INTEGRITY", "bare repository ではありません。"
            )
        return repo, receipt_dir

    def publish(self, record_id, *, mode="sanitized"):
        # The publisher lock always precedes the catalog lock. Other catalog
        # callers never acquire the publisher lock while holding catalog lock.
        with self.lock.guard():
            with self.catalog.lock.guard(), self.catalog.db() as db:
                record = self.catalog.load(record_id)
                latest = self.catalog._latest(
                    db, record["device_id"], "config", True, None
                )
                if (
                    record["kind"] != "config"
                    or record["status"] != "success"
                    or latest is None
                    or latest["id"] != record_id
                ):
                    raise CatalogError(
                        "CONFIG_GIT_STALE", "最新成功 Config を指定してください。"
                    )
                raw = self.catalog.read(
                    self.catalog.object_path(record["object"]["sha256"]),
                    self.catalog.MAX_BYTES,
                )
                if sha(raw) != record["object"]["sha256"]:
                    raise CatalogError(
                        "COLLECTION_INDEX_INTEGRITY", "Config の hash が一致しません。"
                    )
            projection = project_config(
                raw, hostname=record["hostname"], mode=mode
            )
            self.catalog.capacity(len(raw) * 3 + 1024 * 1024)
            repo, receipt_dir = self.initialize(mode)
            head = self.run(
                repo,
                "rev-parse",
                "--verify",
                "--quiet",
                "refs/heads/config",
                allow_missing=True,
            )
            entries = {}
            if head:
                tree = self.run(repo, "ls-tree", "-z", head.decode())
                for entry in tree.split(b"\x00"):
                    if entry:
                        meta, path = entry.split(b"\t", 1)
                        if not meta.startswith(b"100644 blob ") or b"/" in path:
                            raise CatalogError(
                                "CONFIG_GIT_INTEGRITY",
                                "Config tree に未対応の entry があります。",
                            )
                        entries[path] = meta
            filename = (record["device_id"] + ".cfg").encode()
            blob = self.run(
                repo, "hash-object", "-w", "--stdin", data=projection.content
            )
            metadata = b"100644 blob " + blob
            changed = entries.get(filename) != metadata
            if changed:
                entries[filename] = metadata
                tree = self.run(
                    repo,
                    "mktree",
                    "-z",
                    data=b"".join(
                        meta + b"\t" + path + b"\x00"
                        for path, meta in sorted(entries.items())
                    ),
                )
                args = ["commit-tree", tree.decode()]
                if head:
                    args += ["-p", head.decode()]
                commit = self.run(repo, *args, data=b"Update Config snapshot\n")
            else:
                commit = head
            receipt = dict(
                schema_version=1,
                scope_id=self.catalog.scope_id,
                mode=mode,
                record_id=record_id,
                device_id=record["device_id"],
                collected_at=record["collected_at"],
                commit_id=commit.decode(),
                raw_sha256=projection.raw_sha256,
                body_sha256=projection.body_sha256,
                content_sha256=projection.content_sha256,
                normalizer_version=projection.normalizer_version,
                scanner_version=projection.scanner_version,
                finding_rule_ids=list(projection.finding_rule_ids),
            )
            target = receipt_dir / (record["device_id"] + ".json")
            with self.catalog.lock.guard(), self.catalog.db() as db:
                latest = self.catalog._latest(
                    db, record["device_id"], "config", True, None
                )
                if latest is None or latest["id"] != record_id:
                    raise CatalogError(
                        "CONFIG_GIT_STALE",
                        "処理中に最新 Config が更新されました。再実行してください。",
                    )
                if changed:
                    self.run(
                        repo,
                        "update-ref",
                        "refs/heads/config",
                        commit.decode(),
                        head.decode() if head else "0" * 40,
                    )
                self.catalog.atomic(target, encoded(receipt))
            return dict(receipt, commit_created=changed)

    def receipt(self, device_id, *, mode="sanitized"):
        from .collection_catalog import name

        name(device_id)
        if mode not in ("sanitized", "verbatim"):
            raise CatalogError("CONFIG_GIT_MODE", "保存 mode が不正です。")
        path = self.catalog.path(
            "config-git/receipts-" + mode + "/" + device_id + ".json"
        )
        return json.loads(self.catalog.read(path, 16384)) if path.exists() else None

    def history(self, device_id, *, mode="sanitized", limit=50):
        from .collection_catalog import name

        name(device_id)
        if type(limit) is not int or not 1 <= limit <= 200:
            raise CatalogError(
                "CONFIG_GIT_INPUT", "履歴件数は 1〜200 を指定してください。"
            )
        with self.lock.guard():
            repo, _ = self.initialize(mode)
            head = self.run(
                repo,
                "rev-parse",
                "--verify",
                "--quiet",
                "refs/heads/config",
                allow_missing=True,
            )
            if head is None:
                return []
            output = self.run(
                repo,
                "log",
                f"-{limit}",
                "--format=%H %ct",
                head.decode(),
                "--",
                device_id + ".cfg",
                strip=False,
            )
            return [
                dict(
                    commit_id=commit,
                    committed_at_unix=int(stamp),
                    device_id=device_id,
                    mode=mode,
                )
                for commit, stamp in (
                    line.split() for line in output.decode().splitlines()
                )
            ]

    def diff(self, device_id, before, after, *, mode="sanitized", sanitize=False):
        import re
        from .collection_catalog import name

        name(device_id)
        if any(
            not isinstance(commit, str) or not re.fullmatch("[a-f0-9]{40}", commit)
            for commit in (before, after)
        ):
            raise CatalogError(
                "CONFIG_GIT_INPUT", "比較対象は履歴の commit ID を指定してください。"
            )
        with self.lock.guard():
            repo, _ = self.initialize(mode)
            for commit in (before, after):
                reachable = self.run(
                    repo,
                    "merge-base",
                    "--is-ancestor",
                    commit,
                    "refs/heads/config",
                    allow_missing=True,
                )
                if reachable is None:
                    raise CatalogError(
                        "CONFIG_GIT_INPUT", "公開履歴にない commit は比較できません。"
                    )
                self.run(repo, "cat-file", "-e", commit + ":" + device_id + ".cfg")
            if sanitize:
                from .collection_export import sanitize_log
                from .config_history import text_diff

                inputs = []
                for commit in (before, after):
                    path = commit + ":" + device_id + ".cfg"
                    size = int(self.run(repo, "cat-file", "-s", path))
                    if size > 16 * 1024**2:
                        raise CatalogError("CONFIG_DIFF_LIMIT", "比較入力が 16 MiB を超えています。Config を個別に取得してください。")
                    raw = self.run(repo, "cat-file", "blob", path, strip=False)
                    inputs.append(sanitize_log(raw, commit).decode("utf-8"))
                return text_diff(inputs, before, after).encode("utf-8")
            return self.run(
                repo,
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--no-color",
                "--no-renames",
                before,
                after,
                "--",
                device_id + ".cfg",
                strip=False,
            )
