"""Check the recommended binary and the newest public evaluation build."""

import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

REPO = "suzuyu/alred"
ASSET = "alred-linux-x86_64-glibc217"


def targets(latest, pages):
    tags = [latest]
    previews = [
        item
        for page in pages
        for item in page
        if not item["draft"] and item["prerelease"]
    ]
    if previews:
        newest = max(previews, key=lambda item: item["published_at"])
        if newest["tag_name"] != latest:
            tags.append(newest["tag_name"])
    for tag in tags:
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:(?:a|b|rc)[0-9]+)?", tag):
            raise ValueError("unexpected public release tag")
    return tags


def main():
    api = f"repos/{REPO}/releases"
    latest = json.loads(subprocess.check_output(["gh", "api", api + "/latest"]))
    pages = json.loads(
        subprocess.check_output(
            ["gh", "api", "--paginate", "--slurp", api + "?per_page=100"]
        )
    )
    tags = targets(latest["tag_name"], pages)
    print("Published releases to check", *tags, flush=True)
    failures = []
    for tag in tags:
        with TemporaryDirectory() as folder:
            try:
                subprocess.run(
                    [
                        "gh",
                        "release",
                        "download",
                        tag,
                        "--repo",
                        REPO,
                        "--pattern",
                        ASSET,
                        "--pattern",
                        ASSET + ".cdx.json",
                        "--dir",
                        folder,
                    ],
                    check=True,
                )
                subprocess.run(
                    [
                        sys.executable,
                        str(Path(__file__).with_name("audit_release.py")),
                        str(Path(folder) / ASSET),
                        "--tag",
                        tag,
                    ],
                    check=True,
                )
            except subprocess.CalledProcessError:
                failures.append(tag)
    if failures:
        raise SystemExit("Release audit failed for " + ", ".join(failures))


if __name__ == "__main__":
    main()
