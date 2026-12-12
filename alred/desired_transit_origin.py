"""Read-only creation evidence for NX-OS-generated fields on a traditional L3 SVI."""

import hashlib
import re
from pathlib import Path

from .allocation_observation import config_resources
from .desired_observation import config_projection, differences
from .desired_result import _document
from .desired_state import effective, fail
from .desired_work import DesiredWork
from .qualification import QualificationError, pinned_running_config_bodies
from .schema import canonical_sha256, source_sha256
from .transform import split_config_sections


REDIRECT_DEFAULTS = {"no ip redirects", "no ipv6 redirects"}


def _svi(body, vlan):
    header = f"interface vlan{vlan}"
    sections = [
        s for s in split_config_sections(body) if s and s[0].strip().lower() == header
    ]
    if len(sections) > 1:
        fail("同じ transit SVI の定義が重複しています。", "DESIRED_INCOMPLETE")
    return [line for line in sections[0][1:] if line.strip()] if sections else None


def _sources(store, work, host):
    root = Path(work["operation"])
    if root.resolve() != root or store.project.root.resolve() not in root.parents:
        fail("作成時の Operation の保存先を確認してください。", "DESIRED_INCOMPLETE")
    snapshots = {}
    for phase in ("before", "after"):
        path = root / "health" / phase / "snapshot.json"
        snapshot = _document(root, path)
        if phase == "before":
            valid = canonical_sha256(snapshot) == work["artifacts"].get(
                "before_snapshot"
            )
        else:
            if source_sha256(path) != work["configuration"].get("snapshot_sha256"):
                fail("作成時の After Snapshot が変更されています。", "DESIRED_STALE")
            config_source = (
                snapshot.get("hosts", {})
                .get(host, {})
                .get("sources", {})
                .get("running_config", {})
            )
            config_hash = config_source.get("sha256")
            fixed_source = work["configuration"].get("sources", {}).get(host, {})
            valid = isinstance(config_hash, str) and fixed_source.get(
                "sha256"
            ) == "sha256:" + config_hash.removeprefix("sha256:")
        if (
            not valid
            or snapshot.get("change_id") != root.name
            or snapshot.get("phase") != phase
        ):
            fail("作成時の Snapshot と作業記録が一致しません。", "DESIRED_STALE")
        try:
            body = pinned_running_config_bodies(snapshot, [host], snapshot_path=path)[
                host
            ]
            snapshots[phase] = (body, snapshot, path)
        except (OSError, QualificationError):
            fail(
                f"{host}: 作成時の {phase} Config 原本を照合できません。",
                "DESIRED_INCOMPLETE",
            )
    return snapshots


def _creation(store, db, old, host, kind="l3vnis"):
    resource = old["id"]
    placement = db.execute(
        "SELECT body,hash FROM desired_applied WHERE fabric=? AND resource=? AND device=?",
        (store.fabric, resource, host),
    ).fetchone()
    if not placement:
        return None
    baseline = store._decode(*placement)
    if baseline.get("origin") != "after":
        return None
    work = DesiredWork(store)._read(db, baseline["operation"])
    if not work or work["state"] != "verified":
        return None
    report = work["configuration"]
    origin = store._candidate(db, work["candidate"])
    if (
        canonical_sha256(origin) != work["artifacts"].get("desired_candidate")
        or work["candidate_hash"] != origin["candidate_hash"]
        or report.get("candidate_hash") != work["candidate_hash"]
        or report.get("phase") != "after"
        or report.get("result") != "PASS"
        or report.get("sources", {}).get(host) != baseline.get("source")
    ):
        fail("作成時の候補・適用済み配置・構成照合が一致しません。", "DESIRED_STALE")
    changes = origin["changes"]
    if (
        len(changes) != 1
        or changes[0]["kind"] != kind
        or changes[0]["before"] is not None
    ):
        return None
    created = changes[0]["after"]
    if (
        not created
        or created["id"] != resource
        or host not in created["targets"]["devices"]
        or created["targets"]["devices"][host]["device_id"]
        != old["targets"]["devices"][host]["device_id"]
        or effective(created, host) != effective(old, host)
    ):
        return None
    return work


def _created_vrf_hash(work, host, state, after):
    """Tie renderer-supplied fields to the approved commands and verified After."""
    if not {"desired_review", "execution_plan"} <= work["artifacts"].keys():
        return None
    root = Path(work["operation"])
    review = _document(root, "plan/desired_review.json")
    plan = _document(root, "plan/execution-plan.json")
    if (
        canonical_sha256(review) != work["artifacts"].get("desired_review")
        or canonical_sha256(plan) != work["artifacts"].get("execution_plan")
        or review.get("candidate_hash") != work["candidate_hash"]
    ):
        fail("VRF 作成時の投入計画・Config の証跡が一致しません。", "DESIRED_STALE")
    forward = review["devices"][host]["forward_config"]
    digest = "sha256:" + hashlib.sha256(forward.encode()).hexdigest()
    if plan["devices"][host]["forward_sha256"] != digest:
        fail("VRF 作成時の投入 Config が承認対象と一致しません。", "DESIRED_STALE")

    def projection(body):
        return [
            r
            for r in config_projection(body)["resources"]["l3vnis"]
            if r["vrf"] == state["vrf"] and r["vni"] == state["vni"]
        ]

    generated = projection(forward)
    if (
        len(generated) != 1
        or generated != projection(after)
        or not differences(generated[0], state)
    ):
        return None
    from .approval import ApprovalError
    from .desired_compensation import _execution_approvals
    from .resource_allocation import AllocationError
    from .schema import DocumentValidationError

    try:
        _execution_approvals(root, work, plan["devices"], phases=("apply",))
    except (AllocationError, ApprovalError, DocumentValidationError, OSError):
        fail(
            f"{host}: VRF 作成時の送信結果と承認を照合できません。",
            "DESIRED_INCOMPLETE",
        )
    return canonical_sha256(generated[0])


def _proof(store, old, host, current_lines, current_body):
    with store._read() as db:
        work = _creation(store, db, old, host) if db is not None else None
    if not work:
        return None
    state = effective(old, host)
    sources = {phase: item[0] for phase, item in _sources(store, work, host).items()}
    try:
        original = config_resources(sources["before"], "nxos")
    except ValueError:
        fail(
            f"{host}: 新規作成前の VLAN／VNI の不在を確認できません。",
            "DESIRED_INCOMPLETE",
        )
    vlan = state["vlan"]
    if (
        vlan in original["vlans"]
        or state["vni"] in original["vnis"]
        or state["vrf"] in original["vrfs"]
        or _svi(sources["before"], vlan) is not None
        or _svi(sources["after"], vlan) != current_lines
    ):
        return None
    from .desired_import_dependencies import review as review_existing_maps

    maps = review_existing_maps(
        sources["before"], sources["after"], current_body, state["vrf"], state["vni"]
    )
    created = _created_vrf_hash(work, host, state, sources["after"])
    return dict(
        **({"generated_vrf_sha256": created} if created else {}),
        **({"retained_import_maps": maps} if maps else {}),
        resource=old["id"],
        hostname=host,
        device_id=old["targets"]["devices"][host]["device_id"],
        creation_candidate=work["candidate"],
        verification=work["configuration"]["hash"],
        svi_sha256=canonical_sha256(current_lines),
    )


def review(store, candidate, bodies):
    """Bind renderer and transit SVI defaults to this device’s verified creation."""
    proofs = {}
    for change in candidate["changes"]:
        old, new = change["before"], change["after"]
        if change["kind"] != "l3vnis" or not old:
            continue
        removed = (
            old["targets"]["devices"].keys()
            - (new or {}).get("targets", {}).get("devices", {}).keys()
        )
        for host in sorted(removed):
            config = effective(old, host)
            if config.get("mode") != "traditional_vlan_svi" or host not in bodies:
                continue
            lines = _svi(bodies[host], config["vlan"])
            if not lines:
                continue
            if (not REDIRECT_DEFAULTS.intersection(line.strip() for line in lines)
                    and not re.search(r"^\s*import map \S+", bodies[host], re.M)):
                rows = config_projection(bodies[host])["resources"]["l3vnis"]
                observed = next((r for r in rows if r["vrf"] == config["vrf"]), None)
                if not observed or not differences(observed, config):
                    continue
            proof = _proof(store, old, host, lines, bodies[host])
            if proof:
                proofs[old["id"], host] = proof
    return proofs
