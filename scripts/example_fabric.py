"""Run the synthetic single-site example offline. Never connect to a device."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1]
MANUAL = ROOT / "docs/manual"
FABRIC = MANUAL / "containerlab/examples/single-site-fabric/offline"
CHANGE = MANUAL / "network-ops/examples/overlay-changeset/offline/desired-changes.yaml"


def transcript(host: str, config: str) -> str:
    # Minimal synthetic inputs. Missing operational commands remain UNKNOWN.
    return (
        f"{host}# show version\nCisco Nexus Operating System (NX-OS) Software\n"
        "  NXOS: version 10.5(4)\nHardware\n  cisco Nexus9000 C9300v Chassis\n"
        f"  Device name: {host}\n{host}# show running-config\n"
        f"{config.rstrip()}\n{host}#\n"
    )


def simulate_add(original: str, forward: str) -> str:
    """Append the sample's new stanzas, not a general NX-OS command interpreter."""
    commands = [line for line in forward.splitlines() if not line.startswith("!")]
    if commands[0] != "configure terminal" or commands[-1] != "end":
        raise ValueError("unexpected config format")
    if any(
        line.startswith("no ") or line.strip().startswith("no member ")
        for line in commands
    ):
        raise ValueError("only the bundled additive example is supported")
    return original.rstrip() + "\n" + "\n".join(commands[1:-1]) + "\n"


def generate(output: Path) -> None:
    from alred.device_groups import load_overlay_change_set
    from alred.overlay_render import render_changeset

    output = output.resolve()
    output.mkdir(mode=0o700, exist_ok=False)

    def cli(*args, expected=0):
        proc = subprocess.run([sys.executable, ROOT / "alred.py", *args], cwd=output)
        if proc.returncode != expected:
            raise RuntimeError(
                f"{args[0]} returned {proc.returncode}, expected {expected}"
            )

    (output / "clab-env.yaml").write_text("{}\n")
    cli(
        "clab-transform-config",
        "--hosts",
        FABRIC / "hosts.source.example.yaml",
        "--input",
        FABRIC / "source-config",
        "--file-suffix",
        "_run.txt",
        "--lab-parameters",
        FABRIC.parents[1] / "quick-start/lab-transform-parameters.example.yaml",
        "--clab-env",
        "clab-env.yaml",
        "--output-hosts",
        "hosts.lab.yaml",
        "--output-dir",
        "before",
        "--manifest-output",
        "manifest.yaml",
    )
    inventory = yaml.safe_load((output / "hosts.lab.yaml").read_text())["all"]["hosts"]
    nodes = yaml.safe_load((FABRIC / "topology.clab.example.yaml").read_text())[
        "topology"
    ]["nodes"]
    if {h: v["ansible_host"] for h, v in inventory.items()} != {
        h: v["mgmt-ipv4"] for h, v in nodes.items()
    }:
        raise ValueError("inventory and topology disagree")
    document = load_overlay_change_set(CHANGE).document
    change_id = document["metadata"]["change_id"]
    if document["spec"].get("l3vnis") or [
        v["vni"] for v in document["spec"]["l2vnis"]
    ] != [10100]:
        raise ValueError("expected only the sample L2VNI")

    def inspect(phase: str, *options):
        logs = output / f"{phase}-logs"
        logs.mkdir()
        for host in inventory:
            config = (output / phase / f"{host}_run.txt").read_text()
            (logs / f"{host}.txt").write_text(transcript(host, config))
        cli(
            "health-check",
            phase,
            "--input",
            logs.name,
            "--input-format",
            "nxos-transcript",
            "--change-id",
            change_id,
            *options,
            expected=3,
        )
        (health,) = output.glob("operations/live/*/*/*/*/health")
        if (
            json.loads((health / phase / "health-result.json").read_text())["result"]
            != "UNKNOWN"
        ):
            raise ValueError("incomplete transcripts must stay UNKNOWN")
        return health

    health = inspect(
        "before",
        "--profile",
        "network-baseline-nxos",
        "--profile",
        "nxos-overlay",
        "--roles",
        FABRIC / "roles.example.yaml",
        "--hosts",
        "hosts.lab.yaml",
    )
    before = json.loads((health / "before/snapshot.json").read_text())
    rendered = render_changeset(document, before)
    if set(rendered) != {h for h, n in nodes.items() if n["group"] == "leaf"}:
        raise ValueError("ChangeSet targets differ from topology Leaf nodes")
    for folder in ("forward", "rollback", "after"):
        (output / folder).mkdir()
    for host in inventory:
        name = f"{host}_run.txt"
        original = (output / "before" / name).read_text()
        if host in rendered:
            item = rendered[host]
            (output / "forward" / f"{host}.cfg").write_text(item.forward_config)
            (output / "rollback" / f"{host}.cfg").write_text(item.rollback_config)
            original = simulate_add(original, item.forward_config)
        (output / "after" / name).write_text(original)
    inspect("after")
    # Share only the portable table. The original report keeps local evidence paths.
    diff = (health / "report/vni-map-diff.md").read_text()
    table, marker, _ = diff.partition("\n## Evidence Files")
    if not marker or "## L2VNI 10100" not in table:
        raise ValueError("unexpected VNI diff")
    (output / "vni-map-diff.md").write_text(table.rstrip() + "\n")
    cli(
        "generate-network-diagram",
        "--input",
        FABRIC / "topology.clab.example.yaml",
        "--roles",
        FABRIC / "roles.example.yaml",
        "--sites",
        FABRIC / "sites.example.yaml",
        "--underlay-raw",
        "after",
        "--all-graph",
        "--output-dir",
        "diagram",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    sys.path.insert(0, str(ROOT))
    args = parser.parse_args()
    if args.output.exists() or args.output.is_symlink():
        parser.error("choose a new directory, existing files will not be overwritten")
    generate(args.output)
    print(
        f"Offline example complete: {args.output} (health: UNKNOWN, no device access)"
    )
