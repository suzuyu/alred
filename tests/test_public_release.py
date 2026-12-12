from pathlib import Path
import runpy
import tomllib

import pytest

ROOT = Path(__file__).resolve().parents[1]
sbom = runpy.run_path(str(ROOT / "scripts/release_sbom.py"))
stage = runpy.run_path(str(ROOT / "scripts/stage_release.py"))


@pytest.fixture
def inventory(tmp_path):
    binary = tmp_path / "alred-linux-x86_64-glibc217"
    binary.write_bytes(b"binary-A")
    sbom["write"](
        tmp_path / "python.json",
        [{"type": "library", "name": "netmiko", "bom-ref": "python:netmiko"}],
    )
    sbom["write"](tmp_path / "web.json", {"components": [], "files": {}})
    return binary, tmp_path, "0.3.0a1"


def test_wrong_release_binary_rejected(inventory):
    doc = sbom["bom"](*inventory)
    inventory[0].write_bytes(b"binary-B")
    with pytest.raises(ValueError, match="SHA-256"):
        sbom["verify"](*inventory, doc)


def test_runtime_notice_review_covers_packaged_and_statically_linked_versions():
    components = [
        {"bom-ref": "python:cryptography", "version": "51.0.1"},
        {
            "bom-ref": "native:binding",
            "properties": [
                {"name": "alred:bundled-openssl-version", "value": "4.1.1"},
            ],
        },
    ]
    text = "Component: python:cryptography 51.0.1\nComponent: embedded:openssl 4.1.1"
    sbom["verify_runtime_notices"](components, text)
    with pytest.raises(ValueError, match="embedded:openssl"):
        sbom["verify_runtime_notices"](components, text.replace("4.1.1", "4.0.0"))
    with pytest.raises(ValueError, match="python:cryptography"):
        sbom["verify_runtime_notices"](components[1:], text)


def test_missing_component_rejected(inventory):
    doc = sbom["bom"](*inventory)
    doc["components"].clear()
    with pytest.raises(ValueError, match="inventory mismatch"):
        sbom["verify"](*inventory, doc)


@pytest.mark.parametrize(
    "name,data",
    [
        ("core.17", b"memory"),
        ("private-extensions/rule.py", b"private rule"),
        ("project.db", b"db"),
        ("raw/config", b"device"),
        ("data.json", b"SQLite format 3\0rest"),
        ("data.py", b"-----BEGIN PRIVATE KEY-----\n" + b"A" * 32),
    ],
)
def test_private_input_rejected(tmp_path, name, data):
    target = tmp_path / name
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(data)
    with pytest.raises(ValueError):
        stage["checked_bytes"](tmp_path, name)


def test_link_to_private_input_rejected(tmp_path):
    secret = tmp_path / ".env"
    secret.write_bytes(b"test")
    (tmp_path / "public.py").symlink_to(secret)
    with pytest.raises(ValueError):
        stage["checked_bytes"](tmp_path, "public.py")


@pytest.mark.parametrize("marker_count", [0, 1, 2])
def test_public_manual_stops_at_reviewed_boundary(tmp_path, marker_count):
    manual = Path("docs/manual/network-ops/README.md")
    manifest = tmp_path / stage["LIST"]
    manifest.parent.mkdir(parents=True)
    manifest.write_text(f"{manual.as_posix()}\n")
    source = tmp_path / manual
    source.parent.mkdir(parents=True)
    source.write_text(
        "# Guide\n"
        + "\n<!-- end-public-manual -->\n" * marker_count
        + "internal notes\n"
    )
    destination = tmp_path / "release"
    if marker_count == 1:
        stage["stage"](tmp_path, destination)
        assert "internal notes" not in (destination / manual).read_text()
    else:
        with pytest.raises(ValueError, match="public manual boundary"):
            stage["stage"](tmp_path, destination)


def test_public_package_description_matches_cli():
    from alred.cli import build_parser

    with (ROOT / "pyproject.toml").open("rb") as stream:
        project = tomllib.load(stream)["project"]
    assert build_parser().description == project["description"]


def test_public_build_guide_uses_only_staged_inputs(tmp_path):
    import re

    source = tmp_path / "source"
    stage["stage"](ROOT, source)
    guide = (source / "BUILD.md").read_text()
    assert guide == (ROOT / "BUILD.md").read_text()
    assert "gh release " not in guide and "private-extensions/" not in guide
    assert "RELEASE_RUNBOOK" not in guide
    assert guide.index("npm run build") < guide.index(" -m PyInstaller ")
    for name in re.findall(r"(?<![\w-])(?:scripts|packaging|docs)/[\w./-]+", guide):
        assert (source / name).is_file(), name


def test_staged_public_documents_link_only_to_available_files(tmp_path):
    import re
    from urllib.parse import unquote, urlsplit

    directory = tmp_path / "source"
    stage["stage"](ROOT, directory)
    readme = (directory / "README.md").read_bytes()
    assert readme == (ROOT / "README.md").read_bytes()
    manual = Path("docs/manual/common/WEBUI_GUIDE.md")
    assert (directory / manual).read_bytes() == (ROOT / manual).read_bytes()
    review = Path("docs/design/common/examples/webui-review")
    if (ROOT / "docs/design").is_dir():
        assert (ROOT / review / "WEBUI_MOCK_REVIEW.md").is_file()
    assert not (directory / review).exists()
    guide = directory / "docs/manual/common/GETTING_STARTED.md"
    guide_sections_from_readme = set()
    links = {}
    for path in directory.rglob("*.md"):
        links[path] = set()
        for target in re.findall(r"\[[^\]]*\]\(([^ )]+)\)", path.read_text()):
            url = urlsplit(target)
            if not url.scheme and not url.netloc:
                resolved = (
                    (path.parent / unquote(url.path)).resolve() if url.path else path
                )
                assert resolved.is_relative_to(directory) and resolved.is_file(), (
                    path,
                    target,
                )
                if resolved.suffix == ".md":
                    links[path].add(resolved)
                if path == directory / "README.md" and resolved == guide:
                    guide_sections_from_readme.add(unquote(url.fragment))
                if url.fragment and resolved.suffix == ".md":
                    headings = re.findall(r"^#{1,6} (.+)$", resolved.read_text(), re.M)
                    anchors = {
                        re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-")
                        for heading in headings
                    }
                    assert unquote(url.fragment) in anchors, (path, target)
    assert {"cli", "webui"} <= guide_sections_from_readme
    manual_index = directory / "docs/manual/README.md"
    with (directory / "pyproject.toml").open("rb") as stream:
        urls = tomllib.load(stream)["project"]["urls"]
    assert urls["Documentation"] == (
        f"{urls['Repository']}/blob/main/{manual_index.relative_to(directory).as_posix()}"
    )
    assert "Issues" not in urls
    network_index = manual_index.parent / "network-ops/README.md"
    lab = manual_index.parent / "containerlab/10_WEBUI_AND_CLI_WORKFLOW.md"
    for entry in (manual_index, directory / manual, lab.with_name("README.md")):
        assert lab in links[entry], entry
    assert "モック" not in lab.read_text()
    assert manual_index in links[directory / "README.md"]
    assert network_index in links[manual_index]
    assert {
        directory / manual,
        network_index.with_name("13_ROUTE_DIFF_GUIDE.md"),
    } <= links[network_index]
    reachable = set()
    pending = [directory / "README.md"]
    while pending:
        path = pending.pop()
        if path not in reachable:
            reachable.add(path)
            pending.extend(links[path])
    manuals = set((directory / "docs/manual").rglob("*.md"))
    assert not manuals - reachable


def test_incomplete_build_evidence_cannot_validate_its_own_sbom(inventory):
    doc = sbom["bom"](*inventory)
    with pytest.raises(ValueError, match="missing or duplicate"):
        sbom["verify"](*inventory, doc)


@pytest.mark.parametrize("missing", [None, "libssl", "libcrypto", "libexpat", "_rust"])
def test_standard_release_requires_both_openssl_measurements_and_expat(missing):
    components = []
    for library in ("libssl", "libcrypto", "libexpat", "_rust"):
        name = library + (".abi3.so" if library == "_rust" else ".so.1")
        item = {"bom-ref": "native:" + name, "name": name}
        if library != missing:
            item["version"] = "1.0"
            if library == "_rust":
                item["properties"] = [
                    {"name": "alred:bundled-openssl-version", "value": "4.1.1"}
                ]
        components.append(item)
    for name, version in (("libbz2.so.1", "1.0.8"), ("liblzma.so.5", "5.8.5")):
        components.append(
            {"bom-ref": "native:" + name, "name": name, "version": version}
        )
    for name, (owner, sha, _) in sbom["STANDARD_RPMS"].items():
        components.append(
            {
                "bom-ref": "native:" + name,
                "name": name,
                "version": owner,
                "hashes": [{"alg": "SHA-256", "content": sha}],
                "properties": [{"name": "alred:rpm-owner", "value": owner}],
            }
        )
    for item in components:
        item["licenses"] = [{"license": {"name": "test fixture"}}]
    if missing:
        with pytest.raises(ValueError, match="missing"):
            sbom["verify_standard_runtime"](components)
    else:
        sbom["verify_standard_runtime"](components)
        for field in ("version", "licenses"):
            incomplete = dict(components[-1], **{field: None})
            with pytest.raises(ValueError, match="unresolved component.*libz"):
                sbom["verify_standard_runtime"]([*components[:-1], incomplete])
        components[-1]["properties"].clear()
        with pytest.raises(ValueError, match="RPM"):
            sbom["verify_standard_runtime"](components)
        next(c for c in components if c["name"] == "liblzma.so.5")["version"] = "5.2.2"
        with pytest.raises(ValueError, match="compression"):
            sbom["verify_standard_runtime"](components)


def test_standard_extension_version_requires_runtime_path_and_module(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace
    import sysconfig

    variables = {
        "LIBDIR": str(tmp_path),
        "LDLIBRARY": "libpython.so",
        "DESTSHARED": str(tmp_path / "lib-dynload"),
        "EXT_SUFFIX": ".test.so",
    }
    dynload = Path(variables["DESTSHARED"])
    dynload.mkdir()
    paths = [
        dynload / "_bz2.test.so",
        dynload / "_vendor.test.so",
        tmp_path / "_ssl.test.so",
    ]
    for path in paths:
        path.write_bytes(b"fixture")
    monkeypatch.setattr(sysconfig, "get_config_var", variables.get)
    metadata = sbom["metadata"]
    monkeypatch.setattr(metadata, "distributions", lambda: [])
    dist = SimpleNamespace(version="1", metadata={"License": "MIT"})
    monkeypatch.setattr(metadata, "distribution", lambda name: dist)
    analysis = SimpleNamespace(
        pure=[],
        scripts=[],
        datas=[],
        binaries=[(path.name, str(path), "BINARY") for path in paths],
    )
    items = {c["name"]: c for c in sbom["python_inventory"](analysis)}
    assert items[paths[0].name]["version"] == items["CPython"]["version"]
    assert (
        items[paths[0].name]["licenses"][0]["license"]["acknowledgement"] == "declared"
    )
    for path in paths[1:]:
        assert "licenses" not in items[path.name]
        assert "version" not in items[path.name]


@pytest.mark.parametrize("include_build_hook", [False, True])
def test_hook_license_applies_only_to_shipped_runtime_hooks(
    tmp_path, monkeypatch, include_build_hook
):
    from types import SimpleNamespace

    runtime = Path("_pyinstaller_hooks_contrib/rthooks/runtime.py")
    build_hook = Path("_pyinstaller_hooks_contrib/stdhooks/build.py")
    sources = [runtime, build_hook] if include_build_hook else [runtime]
    for source in sources:
        (tmp_path / source).parent.mkdir(parents=True)
        (tmp_path / source).write_text("# SPDX-License-Identifier: Apache-2.0\n")
    dist = SimpleNamespace(
        metadata={
            "Name": "pyinstaller_hooks_contrib",
            "License": "Package-wide license",
        },
        version="1",
        files=sources,
        locate_file=tmp_path.joinpath,
    )
    monkeypatch.setattr(sbom["metadata"], "distributions", lambda: [dist])
    monkeypatch.setattr(sbom["metadata"], "distribution", lambda name: dist)
    analysis = SimpleNamespace(
        pure=[],
        binaries=[],
        datas=[],
        scripts=[
            (source.stem, str(tmp_path / source), "PYSOURCE") for source in sources
        ],
    )
    component = next(
        c
        for c in sbom["python_inventory"](analysis)
        if c["bom-ref"] == "python:pyinstaller-hooks-contrib"
    )
    if include_build_hook:
        assert "licenses" not in component
    else:
        assert component["licenses"][0]["license"]["id"] == "Apache-2.0"


def test_public_operation_guards_use_only_installed_rules(tmp_path):
    import os
    import subprocess
    import sys

    directory = tmp_path / "source"
    stage["stage"](ROOT, directory)
    # Simulate a Project which happens to contain an extension. It cannot opt
    # the installed application into a relaxed acceptance policy.
    project = tmp_path / "project"
    marker = project / "private-extensions" / "acceptance" / "extension-v1"
    marker.parent.mkdir(parents=True)
    marker.touch()
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
from pathlib import Path
from types import SimpleNamespace
from alred.acceptance_extension import installed
from alred.approval import ApprovalError, _plan_approval_artifact_paths
from alred.desired_state import DesiredError
from alred.lab_route_closure import after_proof
from alred.lab_src_foundation import assess_attempt

assert not installed()
work = SimpleNamespace(operation_root=Path.cwd())
assert after_proof(work) is None
assert assess_attempt(work, {}, {}, verify=None, lock=None) is None
for name in ("ds05a_rs_before", "ds07_src_foundation", "residual_fixture"):
    try:
        _plan_approval_artifact_paths({"artifacts": {"approval_artifacts": {name: "old.json"}}})
    except ApprovalError:
        pass
    else:
        raise AssertionError(name)
(work.operation_root / "lab-stage").mkdir()
try:
    after_proof(work)
except DesiredError as error:
    assert error.code == "DESIRED_INCOMPLETE"
else:
    raise AssertionError("legacy work accepted without its extension")
""",
        ],
        cwd=project,
        env={**os.environ, "PYTHONPATH": str(directory)},
        check=True,
    )


def test_embedded_site_implementation_cannot_replace_public_adapter():
    class PrivateArchive:
        toc = {"alred.lab_src_foundation": (0, 0, 0)}

        def extract(self, name):
            return compile(
                "def requires_stage_assessment(work): return True", name, "exec"
            )

    with pytest.raises(ValueError, match="acceptance adapter differs"):
        sbom["verify_application_modules"](PrivateArchive(), ROOT)


def test_build_refuses_unlisted_directory_link_before_compiling(tmp_path):
    import subprocess

    source = tmp_path / "source"
    stage["stage"](ROOT, source)
    (source / "unexpected").symlink_to(tmp_path, target_is_directory=True)
    result = subprocess.run(
        ["bash", str(source / "scripts/build_public_candidate.sh")],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0 and "newly staged" in result.stderr
    assert not (source / "evidence").exists()


@pytest.fixture
def release_tree(tmp_path):
    tree = tmp_path / "private"
    (tree / stage["TEMPLATES"]).mkdir(parents=True)
    files = ["README.md", stage["LIST"], stage["REPOSITORY_LIST"]]
    (tree / stage["LIST"]).write_text("\n".join(files) + "\n")
    (tree / stage["REPOSITORY_LIST"]).write_text(".gitignore\n")
    (tree / ".gitignore").write_text("internal\n")
    (tree / stage["TEMPLATES"] / ".gitignore").write_text("public\n")
    (tree / "README.md").write_text("test\n")
    return tree


def test_public_repository_uses_templates_and_build_has_no_git_files(
    release_tree, tmp_path
):
    public = tmp_path / "public"
    stage["stage"](release_tree, public, repository=True)
    assert (public / ".gitignore").read_text() == "public\n"
    assert not (public / "source-manifest.json").exists()
    assert not (public / stage["TEMPLATES"]).exists()
    source = tmp_path / "build"
    stage["stage"](public, source)
    assert (source / "source-manifest.json").is_file()
    assert not (source / ".gitignore").exists()
    with pytest.raises(FileExistsError):
        stage["stage"](release_tree, public, repository=True)


@pytest.mark.parametrize(
    "name",
    [
        "README.md",
        ".github/../README.md",
        ".github/absent.yml",
        ".gitignore\n.gitignore",
        "",
    ],
)
def test_unsafe_or_missing_repository_inputs_leave_no_tree(
    release_tree, tmp_path, name
):
    (release_tree / stage["REPOSITORY_LIST"]).write_text(name + "\n")
    target = tmp_path / "public"
    with pytest.raises(ValueError):
        stage["stage"](release_tree, target, repository=True)
    assert not target.exists()


def test_repository_never_falls_back_to_internal_file(release_tree, tmp_path):
    template = release_tree / stage["TEMPLATES"] / ".gitignore"
    template.unlink()
    with pytest.raises(ValueError):
        stage["stage"](release_tree, tmp_path / "missing", repository=True)
    template.symlink_to(release_tree / ".gitignore")
    with pytest.raises(ValueError):
        stage["stage"](release_tree, tmp_path / "linked", repository=True)


@pytest.mark.parametrize(
    "name",
    [
        ".github/workflows/quality.yml",
        "docs/design/private.md",
        "packaging/public/repository/.gitignore",
    ],
)
def test_internal_or_repository_files_cannot_be_build_inputs(
    release_tree, tmp_path, name
):
    (release_tree / stage["LIST"]).write_text(name + "\n")
    with pytest.raises(ValueError, match="not a build input"):
        stage["stage"](release_tree, tmp_path / "build")


def test_builtin_health_profiles_in_guide():
    import yaml

    docs = ROOT / "docs/manual/network-ops"
    guide = (docs / "03_PROFILE_GUIDE.md").read_text()
    for path in (ROOT / "alred/health/profiles").glob("*.yaml"):
        assert f"| `{path.stem}` |" in guide
        if path.stem == "network-baseline-nxos":
            profile = yaml.safe_load(path.read_text())
            baseline = (docs / "profiles/network-baseline-nxos.md").read_text()
            assert f"version `{profile['metadata']['version']}`" in baseline
            for check in profile["spec"]["checks"]:
                assert f"| `{check['id']}` |" in baseline


def test_check_public_checkout_detects_extra_files_and_private_tail(
    release_tree, tmp_path, monkeypatch
):
    import subprocess

    public = tmp_path / "public"
    stage["stage"](release_tree, public, repository=True)
    (public / ".git").mkdir()
    tracked = [*stage["paths"](public, stage["LIST"]), ".gitignore"]

    def files(command, cwd):
        assert cwd == public and command[:2] == ["git", "ls-files"]
        return ("\0".join(tracked) + "\0").encode()

    monkeypatch.setattr(subprocess, "check_output", files)
    stage["stage"](public, tmp_path / "source", check_repository=True)
    tracked.append("internal.txt")
    with pytest.raises(ValueError, match="review public paths"):
        stage["stage"](public, tmp_path / "unexpected", check_repository=True)
    tracked.remove("internal.txt")
    name = "docs/manual/common/TARGET_HOSTS.md"
    tracked.append(name)
    manual = public / name
    manual.parent.mkdir(parents=True)
    manual.write_text("# Hosts\n\n<!-- end-public-manual -->\ninternal\n")
    listing = public / stage["LIST"]
    listing.write_text(
        "".join(sorted(listing.read_text().splitlines(True) + [name + "\n"]))
    )
    with pytest.raises(ValueError, match="unstaged content"):
        stage["stage"](public, tmp_path / "private-tail", check_repository=True)


def test_public_manual_cli_syntax(tmp_path):
    """Parse standalone examples without dispatching any device operations."""
    import re
    import shlex
    from alred.cli import build_parser

    parser = build_parser()
    revisions = {"$ALRED_ALLOCATION_REVISION", "$ALRED_LAB_SERVER_REVISION"}
    directory = tmp_path / "source"
    stage["stage"](ROOT, directory)
    commands = set()
    for path in (directory / "docs/manual").rglob("*.md"):
        blocks = re.findall(
            r"^```(?:bash|sh|shell)\n(.*?)^```", path.read_text(), re.M | re.S
        )
        for block in blocks:
            for line in block.replace("\\\n", " ").splitlines():
                if not line.startswith("alred "):
                    continue
                args = shlex.split(line.split(" >")[0].split(" |")[0], comments=True)[
                    1:
                ]
                args = ["1" if arg in revisions else arg for arg in args]
                try:
                    parser.parse_args(args)
                except SystemExit as error:
                    assert error.code == 0, (path, line)
                commands.add(args[0])
    assert {
        "health-check",
        "webui",
        "project",
        "route-diff-nxos",
        "clab-server",
        "clab-set-cmds",
        "clab-apply-config",
        "check-clab-startup-config",
    } <= commands
