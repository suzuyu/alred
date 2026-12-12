"""Require a fresh review for new Ruff findings or changes to reviewed files."""

from collections import defaultdict
import hashlib
import json
from pathlib import Path
import subprocess
import sys

# Values are SHA-256 of the entire reviewed source and the exact Ruff locations.
# S506 uses subclasses of yaml.SafeLoader. The SQL fragments in S608 use
# quoted schema identifiers, local schema definitions or fixed clauses.
# S323 is the existing optional NX-API TLS verification policy. Keep it visible.
REVIEWED = {
    "alred/backup_project_targets.py": (
        "3915a921168a910c202f33201617b49637d7a1f7e77eded3e728ef3e134dc03c",
        ["S608@51:52"],
    ),
    "alred/backup_restore_external.py": (
        "58a64565c6b50f6636f5d8fc71898f250e82fe6bf6edc14023368b6341f3219f",
        ["S608@17:16", "S608@18:16", "S608@19:16", "S608@27:20", "S608@39:20"],
    ),
    "alred/collect.py": (
        "f102d019340e784605de949980c29b881fe16552b18d9e55b7b23f2d1d13face",
        ["S323@405:77"],
    ),
    "alred/desired_auxiliary.py": (
        "968a194b1f8e408eac712eeefbd31aea0ac435c96c0098762569374f25ed12c0",
        ["S608@37:37", "S608@51:13"],
    ),
    "alred/desired_store.py": (
        "8bbc7b21c9fa0c36f7e573641db4ccf467292a0bb82091ae41721cfe36e55d8c",
        ["S608@396:21", "S608@400:21"],
    ),
    "alred/evidence_yaml.py": (
        "38933e5df199f843927d1506182bf59c514bca227ae3723ee806e92074be0752",
        ["S506@33:69"],
    ),
    "alred/health_result_source.py": (
        "7af10612c2e1b49e8b56b17d6850a91bad3912f0b9087182314d34886d095908",
        ["S506@58:42"],
    ),
    "alred/operation_retention.py": (
        "421ebcfa82261b80436a8493725c938f1f7265e31abe6d953e3b2a6b21cec48f",
        ["S506@69:48"],
    ),
    "alred/project.py": (
        "814c0ad0e350c43970ba253133de449ad375563bf56b6b523a63709504f50061",
        ["S506@104:40"],
    ),
    "alred/project_collections.py": (
        "efe156d3c85a528a6e066b2a8e5276546728a00789f2855ee684b2bad6fbd3d2",
        ["S506@19:39"],
    ),
    "alred/route_diff/cli.py": (
        "2bc90be9ecf6dd1209ee5c477abbd089da7afbbfef6e7051f936c627cad6cf7b",
        ["S506@69:62"],
    ),
    "alred/runtime_config.py": (
        "fdced747fcd120cafa5ebc047a835126beedfe390b8ae8becc244515411def8f",
        ["S506@57:40"],
    ),
    "alred/webui/artifact_views.py": (
        "f78685200a52c09c689cb6df5cd12b67a86cc5669ce24765150282f949bfb8dc",
        ["S608@191:35"],
    ),
    "alred/webui/audit_usage.py": (
        "2b78db30e191be1d20c8d0ed8ac9600c3cb7b23532c2b44c223055468709f6ff",
        ["S608@21:5", "S608@26:5", "S608@37:9"],
    ),
    "alred/webui/download_policy.py": (
        "86c63240f7e8e4e0a02eca542806c6b98bd011f6087e985adb844d30b6f230f0",
        ["S506@32:48"],
    ),
    "alred/webui/store.py": (
        "b4acffa35ade53d3392feec474c9b1cb47a53b8622b290397a9dade7b279f39f",
        ["S608@475:24"],
    ),
    "alred/webui/syslog.py": (
        "bd37b68b8277349a6807e05ec02aea982da32d6cf696cfc4c78a04c60b04cdf0",
        ["S608@499:13"],
    ),
}


def main():
    output = subprocess.check_output(
        [
            sys.argv[1],
            "check",
            "--isolated",
            "--no-respect-gitignore",
            "--ignore-noqa",
            "--exit-zero",
            "--output-format",
            "json",
            "--select",
            "S102,S307,S323,S501,S502,S506,S602,S608",
            "alred",
            "alred.py",
            "scripts",
            ".github",
        ]
    )
    findings = defaultdict(list)
    for finding in json.loads(output):
        name = Path(finding["filename"]).relative_to(Path.cwd()).as_posix()
        location = finding["location"]
        code = finding["code"]
        position = f"{code}@{location['row']}:{location['column']}"
        findings[name].append(position)
        print(name, position, finding["message"])

    changed = []
    for name, locations in findings.items():
        digest = hashlib.sha256(Path(name).read_bytes()).hexdigest()
        if REVIEWED.get(name) != (digest, locations):
            changed.append(name)
        elif name == "alred/collect.py":
            print(
                "::warning::NX-API TLS certificate verification is optional. "
                "Set ALRED_NXAPI_VERIFY_SSL=1 to enable it."
            )
    if changed:
        raise SystemExit("Security review required for " + ", ".join(changed))


if __name__ == "__main__":
    main()
