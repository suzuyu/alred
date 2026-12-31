"""Build and independently verify a Linux binary SBOM against private build evidence."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
from importlib import metadata
import json
from pathlib import Path
import platform
import pyexpat
import os
import re
import subprocess
import tempfile
from types import CodeType
import ssl
import sqlite3
import sys
import sysconfig
import uuid


STANDARD_OPENSSL = "3.5.10+alred.20261229"
STANDARD_FFI = "3.8.3"

# CentOS 7 files reviewed for the standard binary. Bind file-specific notices
# to the exact bytes as well as the RPM identity.
STANDARD_RPMS = {
    "libgcc_s.so.1": (
        "libgcc-4.8.5-44.el7",
        "8f148d8b7ed050f93064fafca6df434706844cf8346d5feed8ecce8c67f39c68",
        "GPL-3.0-or-later WITH GCC-exception-3.1",
    ),
    "libuuid.so.1": (
        "libuuid-2.23.2-65.el7_9.1",
        "f64cda11e1ee1edff303fb180a894f30de1944991a60d7234f88ae6918c062eb",
        "BSD-3-Clause and LGPL (randutils.c)",
    ),
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    Path(path).write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def declared_license(dist):
    value = dist.metadata.get("License-Expression") or dist.metadata.get("License")
    if value and len(value) <= 160 and value.strip().upper() != "UNKNOWN":
        return value
    classifiers = [
        s.split(" :: ")[-1]
        for s in dist.metadata.get_all("Classifier", [])
        if s.startswith("License ::") and len(s.split(" :: ")) >= 3
    ]
    # Multiple declared licenses do not say which license applies to the shipped code.
    return classifiers[0] if len(classifiers) == 1 else None


def python_inventory(analysis):
    """Run in the same interpreter and Analysis as the packaged application."""
    owners = {}
    binaries = set(analysis.binaries)
    for dist in metadata.distributions():
        for item in dist.files or ():
            owners[dist.locate_file(item).resolve()] = dist
    components = {}
    shipped_hook_licenses = set()

    def add(key, name, version=None, license_text=None, kind="library"):
        if key not in components:
            entry = {"type": kind, "bom-ref": key, "name": name}
            if version:
                entry["version"] = version
            if license_text:
                entry["licenses"] = [{"license": {"name": license_text}}]
            components[key] = entry
        return components[key]

    add(
        "runtime:python",
        "CPython",
        platform.python_version(),
        "Python Software Foundation License",
        "platform",
    )
    pyinstaller = metadata.distribution("pyinstaller")
    add(
        "tool:bootloader",
        "PyInstaller bootloader",
        pyinstaller.version,
        declared_license(pyinstaller),
    )
    dynload = Path(sysconfig.get_config_var("DESTSHARED")).resolve()
    libpython = Path(
        sysconfig.get_config_var("LIBDIR"), sysconfig.get_config_var("LDLIBRARY")
    ).resolve()
    python_version = platform.python_version()
    python_license_url = (
        f"https://github.com/python/cpython/blob/v{python_version}/LICENSE"
    )
    extension_suffix = sysconfig.get_config_var("EXT_SUFFIX")
    for dest, source, entry_type in [
        *analysis.pure,
        *analysis.binaries,
        *analysis.datas,
        *analysis.scripts,
    ]:
        if not source:
            continue
        path = Path(source).resolve()
        dist = owners.get(path)
        is_crypto_binding = False
        if dist:
            name = dist.metadata["Name"]
            dist_name = name.lower().replace("_", "-")
            add(
                "python:" + dist_name,
                name,
                dist.version,
                None
                if dist_name == "pyinstaller-hooks-contrib"
                else declared_license(dist),
            )
            if dist_name == "pyinstaller-hooks-contrib":
                hook_dir = dist.locate_file(
                    "_pyinstaller_hooks_contrib/rthooks"
                ).resolve()
                is_runtime_hook = (
                    path.parent == hook_dir
                    and path.suffix == ".py"
                    and entry_type == "PYSOURCE"
                    and "# SPDX-License-Identifier: Apache-2.0"
                    in path.read_text().splitlines()
                )
                shipped_hook_licenses.add("Apache-2.0" if is_runtime_hook else None)
            is_crypto_binding = (
                name.lower() == "cryptography"
                and path.name.startswith("_rust.")
                and path.suffix == ".so"
            )
        if (dest, source, entry_type) in binaries and (not dist or is_crypto_binding):
            item = add("native:" + dest, dest, kind="file")
            item["hashes"] = [{"alg": "SHA-256", "content": digest(path.read_bytes())}]
            if is_crypto_binding:
                from cryptography.hazmat.backends.openssl.backend import backend

                item["version"] = dist.version
                openssl_version = backend.openssl_version_text().split()[1]
                item["properties"] = [
                    {
                        "name": "alred:bundled-openssl-version",
                        "value": openssl_version,
                    }
                ]
                expression = dist.metadata.get("License-Expression")
                if expression:
                    item["licenses"] = [
                        {"expression": expression, "acknowledgement": "declared"}
                    ]
                if openssl_version.split(".")[0] in {"3", "4"}:
                    item["properties"].append(
                        {"name": "alred:bundled-openssl-license", "value": "Apache-2.0"}
                    )
            if path.name.startswith("libffi.so.") and path.is_relative_to(
                "/opt/libffi"
            ):
                get_version = ctypes.CDLL(str(path)).ffi_get_version
                get_version.restype = ctypes.c_char_p
                item["version"] = get_version().decode("ascii")
                item["licenses"] = [{"license": {"id": "MIT"}}]
            if path.is_relative_to("/opt/compression/lib"):
                if path.name.startswith("liblzma.so."):
                    version_fn = ctypes.CDLL(str(path)).lzma_version_string
                    license_id = "0BSD"
                elif path.name.startswith("libbz2.so."):
                    version_fn = ctypes.CDLL(str(path)).BZ2_bzlibVersion
                    license_id = "bzip2-1.0.6"
                elif path.name.startswith("libz.so."):
                    version_fn = ctypes.CDLL(str(path)).zlibVersion
                    license_id = "Zlib"
                else:
                    raise ValueError("unknown bundled compression library: " + dest)
                version_fn.restype = ctypes.c_char_p
                item["version"] = version_fn().decode("ascii").split(",")[0]
                item["licenses"] = [{"license": {"id": license_id}}]
            if path.name.startswith("libexpat.so") and path.is_relative_to(
                "/opt/expat"
            ):
                item["version"] = ".".join(map(str, pyexpat.version_info))
                item["licenses"] = [{"license": {"id": "MIT"}}]
            if path.name.startswith("libsqlite3.so") and path.is_relative_to(
                "/opt/sqlite"
            ):
                item["version"] = sqlite3.sqlite_version
                item["licenses"] = [
                    {
                        "license": {
                            "name": "Public domain",
                            "acknowledgement": "declared",
                            "url": "https://www.sqlite.org/copyright.html",
                        }
                    }
                ]
            if (
                path.name.startswith(("libssl.so", "libcrypto.so"))
                and path.is_relative_to("/opt/openssl")
            ) or path == Path("/opt/openssl/lib64/ossl-modules/legacy.so"):
                item["version"] = ssl.OPENSSL_VERSION.split()[1]
                if item["version"].split(".")[0] in {"3", "4"}:
                    item["licenses"] = [
                        {"license": {"id": "Apache-2.0", "acknowledgement": "declared"}}
                    ]
            is_standard_extension = (
                path.parent == dynload
                and extension_suffix
                and path.name.endswith(extension_suffix)
                and path.name.removesuffix(extension_suffix) in sys.stdlib_module_names
            )
            if platform.python_implementation() == "CPython" and (
                is_standard_extension or path == libpython
            ):
                item["version"] = python_version
                item["licenses"] = [
                    {
                        "license": {
                            "id": "PSF-2.0",
                            "acknowledgement": "declared",
                            "url": python_license_url,
                        }
                    }
                ]
                item["properties"] = [
                    {
                        "name": "alred:built-with-runtime",
                        "value": "CPython " + python_version,
                    }
                ]
            if path.is_relative_to("/usr") or path.is_relative_to("/lib64"):
                # Use the owner of the exact input file in the build image.
                owner = subprocess.run(
                    [
                        "rpm",
                        "-qf",
                        "--qf",
                        "%{NAME}\t%{VERSION}-%{RELEASE}\t%{LICENSE}",
                        str(path),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                fields = owner.stdout.split("\t")
                if owner.returncode == 0 and len(fields) == 3 and all(fields):
                    package, version, license_name = fields
                    item["properties"] = [
                        {"name": "alred:rpm-owner", "value": package + "-" + version},
                        {"name": "alred:rpm-owner-license", "value": license_name},
                    ]
                    reviewed = STANDARD_RPMS.get(dest)
                    if reviewed and reviewed[:2] == (
                        package + "-" + version,
                        item["hashes"][0]["content"],
                    ):
                        item["version"] = version
                        item["licenses"] = [{"license": {"name": reviewed[2]}}]
    if shipped_hook_licenses == {"Apache-2.0"}:
        hooks = components["python:pyinstaller-hooks-contrib"]
        hooks["licenses"] = [
            {"license": {"id": "Apache-2.0", "acknowledgement": "declared"}}
        ]
        hooks["properties"] = [
            {"name": "alred:shipped-scope", "value": "runtime hooks only"}
        ]
    return list(components.values())


def bom(binary, evidence, version):
    web = read(evidence / "web.json")
    components = read(evidence / "python.json")
    for package in web["components"]:
        item = {
            "type": "library",
            "bom-ref": "npm:" + package["name"],
            "name": package["name"],
            "version": package["version"],
        }
        if isinstance(package.get("license"), str):
            item["licenses"] = [{"license": {"name": package["license"]}}]
        components.append(item)
    for name, value in web["files"].items():
        components.append(
            {
                "type": "file",
                "bom-ref": "web:" + name,
                "name": name,
                "hashes": [{"alg": "SHA-256", "content": value}],
            }
        )
    for item in components:
        missing = [field for field in ("version", "licenses") if not item.get(field)]
        if missing and (
            item["type"] != "file" or item["bom-ref"].startswith("native:")
        ):
            item.setdefault("properties", []).append(
                {"name": "alred:unresolved", "value": ", ".join(missing)}
            )
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 1,
        "serialNumber": "urn:uuid:" + str(uuid.uuid4()),
        "metadata": {
            "component": {
                "type": "application",
                "name": binary.name,
                "version": version,
                "hashes": [{"alg": "SHA-256", "content": digest(binary.read_bytes())}],
            }
        },
        "components": sorted(components, key=lambda c: c["bom-ref"]),
    }


def verify_standard_links(links):
    # DT_NEEDED must refer to the shipped SONAMEs, including in the Rust binding.
    expected = {"libffi.so.8", "libcrypto.so.3", "libssl.so.3"}
    for name, needed in links.items():
        for library in {name, *needed}:
            if (
                library.startswith(("libffi.so.", "libcrypto.so.", "libssl.so."))
                and library not in expected
            ):
                raise ValueError("unexpected native library: " + library)
    if expected.difference(links):
        raise ValueError("missing shared runtime library")
    for prefix, required in (
        ("_ctypes.", {"libffi.so.8"}),
        ("_cffi_backend.", {"libffi.so.8"}),
        ("_ssl.", {"libssl.so.3", "libcrypto.so.3"}),
        ("_hashlib.", {"libcrypto.so.3"}),
        ("_rust.", {"libcrypto.so.3"}),
        ("legacy.so", {"libcrypto.so.3"}),
    ):
        matches = [needed for name, needed in links.items() if name.startswith(prefix)]
        if len(matches) != 1 or not required.issubset(matches[0]):
            raise ValueError("missing dynamic dependency: " + prefix)


def verify_search_paths(report, name):
    for paths in re.findall(rb"\(R(?:UN)?PATH\).*?\[([^\]]+)\]", report):
        if any(path.startswith(b"/opt/") for path in paths.split(b":")):
            raise ValueError("builder library path in " + name)


def verify_linux_abi(binary, archive):
    suffix = re.fullmatch(r"alred-linux-x86_64-glibc(2)(17|28|34)", binary.name)
    if not suffix:
        raise ValueError("unrecognized Linux artifact target")
    baseline = tuple(map(int, suffix.groups()))
    links = {}

    def inspect(path, name):
        with path.open("rb") as stream:
            header = stream.read(20)
        if header[:6] != b"\x7fELF\x02\x01" or header[18:20] != b"\x3e\x00":
            raise ValueError("wrong ELF architecture: " + name)
        report = subprocess.check_output(
            ["readelf", "--version-info", "--dynamic", "--wide", str(path)],
            env={**os.environ, "LC_ALL": "C"},
        )
        if baseline == (2, 17):
            verify_search_paths(report, name)
            base = Path(name).name
            if base == "legacy.so" and (
                name != "ossl-modules/legacy.so"
                or STANDARD_OPENSSL.encode("ascii") + b"\0" not in path.read_bytes()
            ):
                raise ValueError("unexpected OpenSSL provider: " + name)
            if base in links and base.startswith(
                (
                    "_rust.",
                    "_ctypes.",
                    "_cffi_backend.",
                    "_ssl.",
                    "_hashlib.",
                    "libssl.",
                    "libcrypto.",
                    "libffi.",
                )
            ):
                raise ValueError("duplicate runtime library: " + base)
            links[base] = {
                lib.decode("ascii")
                for lib in re.findall(rb"\(NEEDED\).*?\[([^\]]+)\]", report)
            }
        for version in re.findall(rb"Name: GLIBC_(\d+)\.(\d+)", report):
            if tuple(map(int, version)) > baseline:
                raise ValueError("glibc requirement exceeds target: " + name)

    inspect(binary, binary.name)
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "object"
        for name, entry in archive.toc.items():
            if entry[-1] == "b":
                contents = archive.extract(name)
                if contents.startswith(b"\x7fELF"):
                    path.write_bytes(contents)
                    inspect(path, name)
    if baseline == (2, 17):
        verify_standard_links(links)


def verify_application_modules(archive, root):
    """Check the packaged application against the reviewed module list and adapters."""
    names = (root / "packaging/public/public-source.txt").read_text().splitlines()
    sources = {
        path[:-3].replace("/", ".").removesuffix(".__init__"): root / path
        for path in names
        if path.startswith("alred/") and path.endswith(".py")
    }

    def instructions(code):
        # Build paths and line-number tables differ across workspaces.
        return (
            code.co_code,
            code.co_names,
            code.co_varnames,
            code.co_freevars,
            code.co_cellvars,
            code.co_argcount,
            code.co_kwonlyargcount,
            code.co_posonlyargcount,
            code.co_flags,
            code.co_exceptiontable,
            tuple(
                instructions(c) if isinstance(c, CodeType) else c
                for c in code.co_consts
            ),
        )

    for name in archive.toc:
        if name != "alred" and not name.startswith("alred."):
            continue
        if name not in sources:
            raise ValueError("unreviewed application module: " + name)
        source = sources[name].read_bytes()
        if b"if not load_private(__name__):" in source:
            expected = compile(source, name, "exec", dont_inherit=True)
            actual = archive.extract(name)
            if not isinstance(actual, CodeType) or instructions(actual) != instructions(
                expected
            ):
                raise ValueError(
                    "packaged acceptance adapter differs from public source: " + name
                )


def verify_standard_runtime(components):
    native = {
        Path(item["name"]).name: item
        for item in components
        if item["bom-ref"].startswith("native:")
    }
    if not any(
        name.startswith("libexpat.so.") and item.get("version")
        for name, item in native.items()
    ):
        raise ValueError("missing native runtime version: libexpat")
    for name, version in (
        ("libssl.so.3", STANDARD_OPENSSL),
        ("libcrypto.so.3", STANDARD_OPENSSL),
        ("legacy.so", STANDARD_OPENSSL),
        ("libffi.so.8", STANDARD_FFI),
    ):
        if native.get(name, {}).get("version") != version:
            raise ValueError("missing or incorrect native runtime version: " + name)
    for name, version in (
        ("libbz2.so.1", "1.0.8"),
        ("liblzma.so.5", "5.8.5"),
        ("libz.so.1", "1.4"),
    ):
        if native.get(name, {}).get("version") != version:
            raise ValueError("incorrect compression library version: " + name)
    shipped = {
        name: (prop["value"], item["hashes"][0]["content"])
        for name, item in native.items()
        for prop in item.get("properties", [])
        if prop["name"] == "alred:rpm-owner"
    }
    if shipped != {name: details[:2] for name, details in STANDARD_RPMS.items()}:
        raise ValueError("RPM file or corresponding source mismatch")
    if not any(
        name.startswith("_rust.")
        and name.endswith(".so")
        and any(
            p["name"] == "alred:bundled-openssl-version"
            and p["value"] == STANDARD_OPENSSL
            for p in item.get("properties", [])
        )
        for name, item in native.items()
    ):
        raise ValueError("missing cryptography OpenSSL measurement")
    incomplete = [
        item["bom-ref"]
        for item in components
        if not item["bom-ref"].startswith("web:")
        and not (item.get("version") and item.get("licenses"))
    ]
    if incomplete:
        raise ValueError(
            "unresolved component version or license: " + ", ".join(incomplete)
        )


def verify_runtime_notices(components, contents):
    expected = set()
    for item in components:
        ref = item["bom-ref"]
        if ref.startswith("python:") or ref in {
            "runtime:python",
            "tool:bootloader",
            "native:libssl.so.3",
            "native:libcrypto.so.3",
            "native:ossl-modules/legacy.so",
            "native:libsqlite3.so",
        }:
            expected.add(f"{ref} {item['version']}")
        for prop in item.get("properties", []):
            if prop["name"] == "alred:bundled-openssl-version":
                expected.add("cryptography:openssl " + prop["value"])
    reviewed = set(re.findall(r"^Component: (.+)$", contents, re.MULTILINE))
    if reviewed != expected:
        raise ValueError(
            "runtime notices need review: " + ", ".join(sorted(reviewed ^ expected))
        )


def verify_redistribution(archive, root):
    for name in ("LICENSE", "THIRD_PARTY_LICENSES.txt"):
        if (
            name not in archive.toc
            or archive.extract(name) != (root / name).read_bytes()
        ):
            raise ValueError("redistribution notices mismatch: " + name)
    ui = "alred/webui/static/"
    notices = archive.extract(ui + "THIRD_PARTY_LICENSES.txt")
    if not notices or archive.extract(ui + "assets/LICENSE.txt") != (
        (root / "LICENSE").read_bytes() + b"\n" + notices
    ):
        raise ValueError("missing or inconsistent WebUI license text")


def verify_swagger_inventory(web, lock):
    """Trace the shipped reference page to the exact locked browser inputs."""
    bundle = "../alred/webui/static/assets/swagger/swagger-ui-bundle.js"
    inputs = web.get("outputs", {}).get(bundle, {}).get("inputs", {})
    for name in ("swagger-ui", "js-yaml", "dompurify"):
        packages = {
            path.rpartition("node_modules/")[0] + "node_modules/" + name
            for path, use in inputs.items()
            if use["bytesInOutput"]
            and path.rpartition("node_modules/")[2].startswith(name + "/")
            and "node_modules/" in path
        }
        versions = [p["version"] for p in web["components"] if p["name"] == name]
        if len(packages) != 1 or len(versions) != 1:
            raise ValueError(f"missing or ambiguous Swagger UI dependency: {name}")
        if lock["packages"].get(packages.pop(), {}).get("version") != versions[0]:
            raise ValueError(f"Swagger UI dependency version mismatch: {name}")


def verify(binary, evidence, version, document):
    expected = bom(binary, evidence, version)
    if document["metadata"]["component"] != expected["metadata"]["component"]:
        raise ValueError("binary name, version or SHA-256 mismatch")
    if document["components"] != expected["components"]:
        raise ValueError("component inventory mismatch")
    refs = [item["bom-ref"] for item in document["components"]]
    required = {
        "runtime:python",
        "python:fastapi",
        "python:netmiko",
        "python:ntc-templates",
        "python:cryptography",
        "npm:react",
        "npm:@patternfly/react-core",
        "npm:swagger-ui",
        "npm:dompurify",
        "npm:js-yaml",
        "web:assets/swagger/swagger-ui-bundle.js",
        "web:THIRD_PARTY_LICENSES.txt",
        "web:assets/LICENSE.txt",
    }
    if required.difference(refs) or len(set(refs)) != len(refs):
        raise ValueError("missing or duplicate shipped components")
    if binary.name.endswith("-glibc217"):
        verify_standard_runtime(document["components"])
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(binary))
    verify_redistribution(archive, Path(__file__).resolve().parents[1])
    if binary.name.endswith("-glibc217"):
        for member in archive.toc:
            if Path(member).name.startswith(
                ("readline.", "libreadline.so", "libtinfo.so")
            ):
                raise ValueError(
                    "unexpected terminal library in standard binary: " + member
                )
        for name in ("NATIVE_LICENSES.txt", "RUNTIME_NOTICES.txt"):
            contents = (
                Path(__file__).resolve().parents[1] / "packaging/linux" / name
            ).read_bytes()
            if name not in archive.toc or archive.extract(name) != contents:
                raise ValueError("redistribution notices mismatch: " + name)
            if name == "RUNTIME_NOTICES.txt":
                verify_runtime_notices(document["components"], contents.decode("utf-8"))
    verify_linux_abi(binary, archive)
    for name in archive.toc:
        parts = Path(name).parts
        if (
            {
                "projects",
                ".alred",
                ".aws",
                ".git",
                "operations",
                "raw",
                "support-bundles",
                "private-extensions",
            }
            & set(parts)
            or Path(name).name in {".env", "hosts.lab.yaml"}
            or Path(name).suffix in {".sqlite3", ".sqlite", ".db", ".key", ".bak"}
            or (Path(name).stem == "core" and Path(name).suffix[1:].isdigit())
        ):
            raise ValueError("private item in binary archive: " + name)
    pyz = archive.open_embedded_archive("PYZ.pyz")
    verify_application_modules(pyz, Path(__file__).resolve().parents[1])
    modules = pyz.toc
    required_modules = {
        "alred",
        "ntc_templates",
        "netmiko",
        "fastapi",
        "uvicorn",
        "jsonschema",
        "argon2",
        "Cryptodome",
        "ijson",
        "pydantic",
    }
    if required_modules.difference(modules):
        raise ValueError("missing module in packaged Python archive")
    for component in expected["components"]:
        if component["bom-ref"].startswith("native:"):
            name = component["name"]
            if (
                name not in archive.toc
                or digest(archive.extract(name)) != component["hashes"][0]["content"]
            ):
                raise ValueError("embedded native library mismatch: " + name)
    inventory = read(evidence / "web.json")
    verify_swagger_inventory(
        inventory,
        read(Path(__file__).resolve().parents[1] / "frontend/package-lock.json"),
    )
    web = inventory["files"]
    prefix = "alred/webui/static/"
    if {name[len(prefix) :] for name in archive.toc if name.startswith(prefix)} != set(
        web
    ):
        raise ValueError("embedded WebUI file list mismatch")
    for name, value in web.items():
        if digest(archive.extract(prefix + name)) != value:
            raise ValueError("embedded WebUI digest mismatch: " + name)
    from cyclonedx.schema import SchemaVersion
    from cyclonedx.validation.json import JsonStrictValidator

    error = JsonStrictValidator(SchemaVersion.V1_6).validate_str(json.dumps(document))
    if error:
        raise ValueError(str(error))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create", "verify"))
    parser.add_argument("binary", type=Path)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("version")
    args = parser.parse_args()
    output = args.binary.with_suffix(".cdx.json")
    if args.action == "create":
        write(output, bom(args.binary, args.evidence, args.version))
    else:
        verify(args.binary, args.evidence, args.version, read(output))
