"""Create a new, private build directory from reviewed relative paths."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

LIST = "packaging/public/public-source.txt"
REPOSITORY_LIST = "packaging/public/repository-files.txt"
TEMPLATES = "packaging/public/repository"
INTERNAL = (
    "docs/design/",
    "docs/proposal/",
    "docs/proposals/",
    "docs/adr/",
    "docs/implementation/",
    "docs/as-is/",
    ".agents/",
    TEMPLATES + "/",
)
PRODUCT = ("alred/", "frontend/src/", "frontend/licenses/")
# Match actual PEM payloads, not detection code that mentions the header.
SECRET = re.compile(
    rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----\s+[A-Za-z0-9+/=]{24,}"
)
PRIVATE = re.compile(
    r"(?:^|/)(?:core(?:\.\d+)?|\.git|\.aws|\.env|private-extensions|node_modules|operations|projects|\.alred|raw|logs|support-bundles)(?:/|$)|\.(?:db|sqlite3?|pem|key|bak|pyc)(?:-(?:shm|wal))?$"
)


def checked_bytes(root, name):
    path = root / name
    if (
        not name
        or "\\" in name
        or name.strip() != name
        or Path(name).is_absolute()
        or Path(name).as_posix() != name
        or ".." in Path(name).parts
        or PRIVATE.search(name)
        or path.resolve() != path
        or not path.is_file()
    ):
        raise ValueError(f"unsafe or missing release input: {name}")
    data = path.read_bytes()
    if SECRET.search(data) or data.startswith((b"SQLite format 3\0", b"\x7fELF")):
        raise ValueError(f"private or binary input: {name}")
    return data


def paths(root, manifest):
    names = checked_bytes(root, manifest).decode().splitlines()
    if not names or sorted(set(names)) != names or "" in names:
        raise ValueError(f"{manifest} must be nonempty, sorted and unique")
    return names


def repository_file(name):
    return name.startswith(".github/") or name in {
        ".gitattributes",
        ".gitignore",
        ".gitleaksignore",
    }


def stage(root, destination, *, repository=False, check_repository=False):
    root = root.resolve()
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    names = paths(root, LIST)
    extra = []
    if repository or check_repository:
        if not {LIST, REPOSITORY_LIST}.issubset(names):
            raise ValueError("public repository requires both manifests")
        extra = paths(root, REPOSITORY_LIST)
        if set(names).intersection(extra) or not all(map(repository_file, extra)):
            raise ValueError("invalid or overlapping repository files")
    for name in names:
        if (
            repository_file(name)
            or name.startswith(INTERNAL)
            or Path(name).name.casefold() == "agents.md"
            or name == "source-manifest.json"
        ):
            raise ValueError(f"not a build input: {name}")
    if check_repository:
        if not (root / ".git").exists():
            raise ValueError("expected a public Git checkout")
        tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=root)
        unexpected = set(tracked.decode().split("\0")[:-1]) ^ (set(names) | set(extra))
        if unexpected:
            raise ValueError(f"review public paths: {sorted(unexpected)}")
        for name in extra:
            checked_bytes(root, name)
    # Include tracked and new product code. Generated UI assets are rebuilt.
    if (root / ".git").exists():
        raw = subprocess.check_output(
            ["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=root
        )
        for name in raw.decode().split("\0"):
            if name.startswith(PRODUCT) and not name.startswith("alred/webui/static/"):
                if (root / name).exists() and name not in names:
                    raise ValueError(f"product input needs review: {name}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as tmp:
        tree = Path(tmp) / "source"
        tree.mkdir(mode=0o700)
        write_tree(root, tree, names, extra if repository else [], check_repository)
        tree.rename(destination)


def public_document(name, data):
    if name in {
        "docs/manual/common/PROJECT_WORKSPACE.md",
        "docs/manual/common/TARGET_HOSTS.md",
        "docs/manual/common/WEBUI_STARTUP.md",
        "docs/manual/containerlab/01_QUICK_START.md",
        "docs/manual/containerlab/examples/single-site-fabric/README.md",
        "docs/manual/network-ops/06_NXOS_OVERLAY_HEALTH_CHECK.md",
        "docs/manual/network-ops/13_ROUTE_DIFF_GUIDE.md",
        "docs/manual/network-ops/README.md",
        "docs/manual/topology/01_QUICK_START.md",
        "docs/manual/topology/06_NETWORK_DIAGRAM_GENERATION.md",
        "docs/manual/topology/examples/single-site-fabric/README.md",
        "docs/releases/README.md",
    }:
        # Later sections reference files outside the public source manifest.
        boundary = b"\n<!-- end-public-manual -->\n"
        if data.splitlines().count(boundary.strip()) != 1 or boundary not in data:
            raise ValueError(f"missing or duplicate public manual boundary: {name}")
        data = data[: data.index(boundary) + len(boundary)]
    return data


def write_tree(root, destination, names, templates, check_repository):
    hashes = {}
    for name in names:
        original = data = checked_bytes(root, name)
        data = public_document(name, original)
        if check_repository and original != data:
            raise ValueError(f"unstaged content in public source: {name}")
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        if (root / name).stat().st_mode & 0o111:
            target.chmod(0o755)
        hashes[name] = hashlib.sha256(data).hexdigest()
    if templates:
        for name in templates:
            source = f"{TEMPLATES}/{name}"
            data = checked_bytes(root, source)
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            if (root / source).stat().st_mode & 0o111:
                target.chmod(0o755)
        return
    (destination / "source-manifest.json").write_text(
        json.dumps(hashes, indent=2, sort_keys=True) + "\n"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--repository",
        action="store_true",
        help="add reviewed Git files from the private templates",
    )
    mode.add_argument(
        "--check-repository",
        action="store_true",
        help="check tracked public paths and source contents",
    )
    args = parser.parse_args()
    stage(
        Path(__file__).resolve().parents[1],
        args.destination,
        repository=args.repository,
        check_repository=args.check_repository,
    )
