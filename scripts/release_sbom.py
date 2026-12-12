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


# CentOS 7 files reviewed for the standard binary. Bind file-specific notices
# to the exact bytes as well as the RPM identity.
STANDARD_RPMS = {
    "libffi.so.6": (
        "libffi-3.0.13-19.el7",
        "af4ed7088fc6c9dd07628ba47534746412c051a4864189fb9308be5b8c1b2308",
        "MIT and public domain",
    ),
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
    "libz.so.1": (
        "zlib-1.2.7-21.el7_9",
        "4e3ca1c7bba1a94c25710fd51a3c4f219f459768cc948dcada941ad1431c0fbb",
        "Zlib",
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
            if path.is_relative_to("/opt/compression/lib"):
                if path.name.startswith("liblzma.so."):
                    version_fn = ctypes.CDLL(str(path)).lzma_version_string
                    license_id = "0BSD"
                elif path.name.startswith("libbz2.so."):
                    version_fn = ctypes.CDLL(str(path)).BZ2_bzlibVersion
                    license_id = "bzip2-1.0.6"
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
            if path.name.startswith(
                ("libssl.so", "libcrypto.so")
            ) and path.is_relative_to("/opt/openssl"):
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


def verify_linux_abi(binary, archive):
    suffix = re.fullmatch(r"alred-linux-x86_64-glibc(2)(17|28|34)", binary.name)
    if not suffix:
        raise ValueError("unrecognized Linux artifact target")
    baseline = tuple(map(int, suffix.groups()))

    def inspect(path, name):
        with path.open("rb") as stream:
            header = stream.read(20)
        if header[:6] != b"\x7fELF\x02\x01" or header[18:20] != b"\x3e\x00":
            raise ValueError("wrong ELF architecture: " + name)
        report = subprocess.check_output(
            ["readelf", "--version-info", "--wide", str(path)],
            env={**os.environ, "LC_ALL": "C"},
        )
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
    for library in ("libssl.so.", "libcrypto.so.", "libexpat.so."):
        if not any(
            name.startswith(library) and item.get("version")
            for name, item in native.items()
        ):
            raise ValueError("missing native runtime version: " + library)
    for name, version in (("libbz2.so.1", "1.0.8"), ("liblzma.so.5", "5.8.5")):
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
            p["name"] == "alred:bundled-openssl-version" and p["value"]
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
            "native:libsqlite3.so",
        }:
            expected.add(f"{ref} {item['version']}")
        for prop in item.get("properties", []):
            if prop["name"] == "alred:bundled-openssl-version":
                expected.add("embedded:openssl " + prop["value"])
    reviewed = set(re.findall(r"^Component: (.+)$", contents, re.MULTILINE))
    if reviewed != expected:
        raise ValueError(
            "runtime notices need review: " + ", ".join(sorted(reviewed ^ expected))
        )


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
        "npm:swagger-ui-dist",
        "web:assets/swagger/swagger-ui-bundle.js",
        "web:THIRD_PARTY_LICENSES.txt",
    }
    if required.difference(refs) or len(set(refs)) != len(refs):
        raise ValueError("missing or duplicate shipped components")
    if binary.name.endswith("-glibc217"):
        verify_standard_runtime(document["components"])
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(binary))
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
    web = read(evidence / "web.json")["files"]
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
