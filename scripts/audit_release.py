"""Check the exact Python and npm packages in an alred release against OSV."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import quote


def package_key(ecosystem, name, version):
    if ecosystem == "PyPI":
        name = re.sub(r"[-_.]+", "-", name).lower()
    return ecosystem, name, version


def scan_input(binary, document, *, tag=None):
    subject = document["metadata"]["component"]
    if tag is not None and (
        not re.fullmatch(r"\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?", tag)
        or subject.get("version") != tag
    ):
        raise ValueError("Release tag does not match the published SBOM version")
    with binary.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if (
        subject["name"] != binary.name
        or {"alg": "SHA-256", "content": digest} not in subject["hashes"]
    ):
        raise ValueError("SBOM subject does not match the binary")
    components = []
    expected = set()
    for item in document["components"]:
        ref = item["bom-ref"]
        if ref.startswith("python:") or ref == "tool:bootloader":
            kind, ecosystem = "pypi", "PyPI"
            name = "pyinstaller" if ref == "tool:bootloader" else item["name"]
        elif ref.startswith("npm:"):
            kind, ecosystem, name = "npm", "npm", item["name"]
        elif ref.startswith(("native:", "web:")) or ref == "runtime:python":
            continue  # Reviewed separately with the native/build evidence.
        else:
            raise ValueError(f"unclassified release component: {ref}")
        version = item.get("version")
        if not version:
            raise ValueError(f"missing package version: {ref}")
        purl = f"pkg:{kind}/{quote(name, safe='/')}@{quote(version, safe='')}"
        components.append({**item, "name": name, "purl": purl})
        expected.add(package_key(ecosystem, name, version))
    if {key[0] for key in expected} != {"PyPI", "npm"}:
        raise ValueError("missing Python or WebUI inventory")
    return {**document, "components": components}, expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument(
        "--tag", help="Verify the exact release tag against the SBOM before scanning"
    )
    args = parser.parse_args()
    document = json.loads(Path(f"{args.binary}.cdx.json").read_text())
    scan, expected = scan_input(args.binary, document, tag=args.tag)
    with tempfile.TemporaryDirectory() as temp:
        sbom = Path(temp) / "packages.cdx.json"
        sbom.write_text(json.dumps(scan))
        report = Path(temp) / "findings.json"
        result = subprocess.run(
            [
                "osv-scanner",
                "scan",
                "source",
                "--no-resolve",
                "--all-packages",
                "--format",
                "json",
                "--output-file",
                str(report),
                "-L",
                str(sbom),
            ]
        )
        if result.returncode not in (0, 1) or not report.is_file():
            raise SystemExit("OSV scan incomplete")
        seen = set()
        findings = set()
        for source in json.loads(report.read_text())["results"]:
            for row in source["packages"]:
                package = row["package"]
                key = package_key(
                    package["ecosystem"], package["name"], package["version"]
                )
                seen.add(key)
                for advisory in row.get("vulnerabilities", []):
                    findings.add((*key, advisory["id"]))
        if seen != expected:
            raise SystemExit(
                f"incomplete inventory: missing {sorted(expected - seen)}, unexpected {sorted(seen - expected)}"
            )
        print(
            f"Checked {len(seen)} Python/npm package versions. Review native/runtime and bundled assets separately."
        )
        for finding in sorted(findings):
            print(*finding)
        return result.returncode or int(bool(findings))


if __name__ == "__main__":
    raise SystemExit(main())
