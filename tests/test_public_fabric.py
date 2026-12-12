"""Check the distributed sample with no access to the private fixtures or devices."""

from __future__ import annotations

import csv
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys

import pytest
import yaml

from alred.device_groups import load_overlay_change_set
from alred.overlay_render import render_changeset

ROOT = Path(__file__).resolve().parents[1]


def read_yaml(path):
    return yaml.safe_load(path.read_text())


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    base = tmp_path_factory.mktemp("fabric")
    source = base / "public"
    runpy.run_path(str(ROOT / "scripts/stage_release.py"))["stage"](ROOT, source)
    output = base / "results"
    subprocess.run(
        [sys.executable, source / "scripts/example_fabric.py", output],
        check=True,
        cwd=base,
        timeout=120,
    )
    return source, output


def test_public_sample_stays_isolated_and_rejects_overwrite(sample):
    source, output = sample
    example = source / "scripts/example_fabric.py"
    result = subprocess.run(
        [sys.executable, example, output],
        cwd=output.parent,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "choose a new directory" in result.stderr
    for path in (source / "docs/manual").rglob("*"):
        if path.is_file() and ("examples" in path.parts or path.suffix == ".md"):
            assert not any(
                value in path.read_bytes()
                for value in (
                    b"/home/",
                    b"/tmp/",
                    b"private-extensions/",
                )
            ), path
    assert not (
        source / "docs/manual/containerlab/examples/single-site-fabric/runtime"
    ).exists()


def test_fabric_bindings_and_topology(sample):
    source, output = sample
    base = source / "docs/manual/containerlab/examples"
    quick = read_yaml(base / "quick-start/topology.clab.example.yaml")["topology"]
    site = read_yaml(base / "single-site-fabric/offline/topology.clab.example.yaml")[
        "topology"
    ]
    assert len(site["nodes"]) == 6
    assert len(site["links"]) == 10
    assert all(site["nodes"][h] == n for h, n in quick["nodes"].items())
    assert all(link in site["links"] for link in quick["links"])
    endpoints = set()
    for link in site["links"]:
        for index, endpoint in enumerate(link["endpoints"]):
            assert endpoint not in endpoints
            endpoints.add(endpoint)
            host, port = endpoint.split(":")
            peer = link["endpoints"][1 - index].replace(":", " ")
            config = (output / "before" / f"{host}_run.txt").read_text()
            assert f"interface {port}\n  description {peer}\n" in config
    expected = source / "docs/manual/topology/examples/single-site-fabric/offline"
    diagram = output / "diagram"
    (detail,) = (diagram / "overlay-services").glob("*.md")
    for path in expected.iterdir():
        actual = detail if path.name == "tenant-blue.md" else diagram / path.name
        generated, reference = actual.read_bytes(), path.read_bytes()
        if path.suffix == ".drawio":
            # Only the document timestamp varies between runs.
            timestamp = rb'^(<mxfile [^>]*?modified=")[^"]+"'
            generated = re.sub(timestamp, rb'\1"', generated)
            reference = re.sub(timestamp, rb'\1"', reference)
        assert generated == reference, path
    with (diagram / "evpn-session-links.csv").open() as handle:
        sessions = list(csv.DictReader(handle))
    assert len(sessions) == 8
    assert {s["state"] for s in sessions} == {"configured"}


def test_same_changeset_config_and_scoped_rollback(sample):
    source, output = sample
    path = source / "docs/manual/network-ops/examples/overlay-changeset/offline"
    (health,) = output.glob("operations/live/*/*/*/*/health")
    before = json.loads((health / "before/snapshot.json").read_text())
    for change in (
        "desired-changes.yaml",
        "desired-changes.inline.yaml",
        "desired-changes.minimal.yaml",
    ):
        plan = render_changeset(load_overlay_change_set(path / change).document, before)
        assert set(plan) == {f"site1-leaf0{i}" for i in range(1, 5)}
        for host, item in plan.items():
            assert item.forward_config == (output / f"forward/{host}.cfg").read_text()
            assert item.rollback_config == (output / f"rollback/{host}.cfg").read_text()
            vlan = 100 if host in ("site1-leaf01", "site1-leaf02") else 10
            actions = {
                line.strip()
                for line in item.rollback_config.splitlines()
                if line.strip().startswith("no ")
            }
            assert actions == {
                "no member vni 10100",
                "no vni 10100 l2",
                f"no interface Vlan{vlan}",
                f"no vlan {vlan}",
            }
    for host in ("site1-leaf01", "site1-leaf03"):
        assert (path / f"{host}.cfg").read_bytes() == (
            output / f"forward/{host}.cfg"
        ).read_bytes()
        assert (path / f"{host}-rollback.cfg").read_bytes() == (
            output / f"rollback/{host}.cfg"
        ).read_bytes()
    for host in ("site1-spine01", "site1-spine02"):
        assert (output / f"before/{host}_run.txt").read_bytes() == (
            output / f"after/{host}_run.txt"
        ).read_bytes()


def test_config_diff_is_visible_despite_missing_operational_evidence(sample):
    source, output = sample
    (health,) = output.glob("operations/live/*/*/*/*/health")
    for phase in ("before", "after"):
        assert (
            json.loads((health / phase / "health-result.json").read_text())["result"]
            == "UNKNOWN"
        )
        state = read_yaml(health / phase / "overlay-state.yaml")["spec"]
        assert state["summary"]["conflicts"] == 0
        assert [row["vni"] for row in state["l3vnis"]] == [19001]
        if phase == "before":
            assert not state["l2vnis"]
    (segment,) = state["l2vnis"]
    assert (segment["vni"], segment["vrf"]) == (10100, "tenant-blue")
    assert {h: v["vlan"] for h, v in segment["devices"].items()} == {
        "site1-leaf01": 100,
        "site1-leaf02": 100,
        "site1-leaf03": 10,
        "site1-leaf04": 10,
    }
    for item in segment["devices"].values():
        assert item["operational_state"] is None
        assert item["svi"]["ipv4_addresses"] == ["203.0.113.254/24"]
        assert item["svi"]["ipv6_addresses"] == ["2001:db8:100::1/64"]
        assert item["svi"]["ipv6_link_local"] == "fe80::1"
        assert item["svi"]["anycast_gateway"] is True
    diff = json.loads((health / "report/vni-map-diff.json").read_text())
    assert {row["vni"] for row in diff["changes"]} == {10100}
    assert (
        source
        / "docs/manual/network-ops/examples/overlay-changeset/offline/vni-map-diff.md"
    ).read_bytes() == (output / "vni-map-diff.md").read_bytes()
