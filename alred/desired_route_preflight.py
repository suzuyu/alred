"""Full dependency Config check before any route-leak configuration dispatch."""

from datetime import datetime, timezone
from pathlib import Path
from ipaddress import ip_address
import json
import secrets

from .desired_result import _document
from .desired_route_plan import verify_baseline
from .desired_state import DesiredError, fail
from .operation import atomic_write_bytes
from .runtime_dispatch import require_dependencies, require_planning_reservation
from .schema import canonical_sha256, source_sha256


class RouteDependencyPrecheckError(DesiredError):
    """A recorded failure during read-only checks before configuration dispatch."""


def inputs(workspace, plan):
    """Read only pinned inputs; an ordinary L2/L3 plan needs no extra scope."""
    artifacts = plan.get("artifacts", {})
    if not artifacts.get("desired_candidate"):
        return None
    root = workspace.operation_root.resolve()
    candidate = _document(root, artifacts["desired_candidate"])
    if not any(c["kind"] == "route_leaks" for c in candidate["changes"]):
        return None
    references = artifacts.get("approval_artifacts", {})
    if (
        not references.get("desired_review")
        or references.get("desired_candidate") != artifacts["desired_candidate"]
    ):
        fail("承認対象のルートリーク依存情報がありません。", "DESIRED_INCOMPLETE")
    review = _document(root, references["desired_review"])
    baseline = review.get("operation_baseline", {})
    before = _document(root, artifacts["before_snapshot"])
    expected = candidate["devices"]
    if "ds05a_coverage" in review:
        from .lab_route_coverage import handoff_path, observed_candidate
        receipt = review["ds05a_coverage"]
        if _document(root, handoff_path(root, canonical_sha256(before))) != receipt or receipt["snapshot"] != canonical_sha256(before):
            fail("本体計画の縮退範囲が変更されています。", "DESIRED_STALE")
        expected = observed_candidate(candidate, receipt)["devices"]
    if (
        review.get("hash")
        != canonical_sha256({k: v for k, v in review.items() if k != "hash"})
        or review.get("candidate_hash") != candidate["candidate_hash"]
        or baseline.get("candidate_hash") != candidate["candidate_hash"]
        or baseline.get("change_id") != workspace.change_id
        or baseline.get("snapshot_sha256") != canonical_sha256(before)
        or baseline.get("profile_sha256") != before["profile_sha256"]
        or not candidate.get("devices")
        or set(baseline.get("devices", {})) != set(expected)
        or baseline.get("complete") is not True
    ):
        fail(
            "固定した全 Fabric の依存情報と Before が一致しません。",
            "DESIRED_INCOMPLETE",
        )
    return review


def required_hosts(workspace, plan):
    review = inputs(workspace, plan)
    if review:
        if "ds05a_coverage" in review:
            return sorted(review["ds05a_coverage"]["scope"]["devices"])
        return sorted(review["operation_baseline"]["devices"])
    residual = plan.get("artifacts", {}).get("approval_artifacts", {}).get("residual_fixture")
    if residual:
        return sorted(_document(workspace.operation_root.resolve(), residual)["hosts"])
    return []


def _communication_inputs(review):
    communication = review.get("forwarding_verification", {}).get("communication_plan")
    if "lab_measured_endpoints" not in review:
        if "lab_dependency_review" in review:
            fail("ラボ依存確認の通信端点が未固定です。", "DESIRED_INCOMPLETE")
        return None, {}
    if not communication or review["lab_measured_endpoints"] != {
        k: ep["binding_sha256"] for k, ep in communication["endpoints"].items()
    }:
        fail("計画と通信端点の固定情報が一致しません。", "DESIRED_INCOMPLETE")
    resolution = review.get("forwarding_resolution") or {}
    observations = {}
    for row in resolution.get("observations", []):
        observations.setdefault(row["host"], []).append(row)
    required = {
        (t["host"], t["vrf"], t["address"])
        for t in review["forwarding_verification"]["phases"]["rollback"]
    }
    required.update(
        (row["host"], row["after"]["source_vrf"], str(ip_address(row["address"])))
        for row in resolution.get("request", {}).get("destinations", [])
        if row["after"]["mode"] == "observed"
    )
    covered = {
        (r["host"], r["vrf"], r["address"]) for r in resolution.get("observations", [])
    }
    if (
        not required
        or required != covered
        or not set(observations) <= set(review["devices"])
        or resolution.get("forwarding_verification")
        != review["forwarding_verification"]
    ):
        fail(
            "通信計画に対応する全設定対象の Before 転送観測が必要です。",
            "DESIRED_INCOMPLETE",
        )
    return communication, observations


def execute(
    workspace, plan, *, inventory, connect, disconnect, checkpoint, endpoint_probe=None
):
    """Use the existing managed transport; never open an alternate SSH session."""
    review = inputs(workspace, plan)
    if review is None:
        return None
    root = workspace.operation_root.resolve()
    hosts = sorted(review["operation_baseline"]["devices"])
    if set(hosts) - set(inventory):
        fail("依存機器が固定接続台帳にありません。", "DESIRED_INCOMPLETE")

    def check_reservation():
        checkpoint()
        require_dependencies(hosts, root)
        require_planning_reservation(review.get("planning_reservation"), root)

    def check():
        check_reservation()
        if inputs(workspace, plan) != review:
            fail("投入前確認中に固定した依存情報が変わりました。", "DESIRED_STALE")

    check()
    folder = root / "apply/dependency-prechecks" / ("check-" + secrets.token_hex(12))
    record = dict(
        version=1,
        status="RUNNING",
        review_sha256=review["hash"],
        hosts={},
        started_at=datetime.now(timezone.utc).isoformat(),
    )

    def write():
        atomic_write_bytes(
            root,
            folder / "result.json",
            (
                json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
            ).encode(),
        )

    write()
    bodies = {}
    step = "inputs"
    try:
        communication, observations = _communication_inputs(review)
        if communication and endpoint_probe is None:
            fail(
                "承認済み通信端点を確認する server 接続がありません。",
                "DESIRED_INCOMPLETE",
            )
        if "lab_dependency_review" in review:
            from .lab_scope_sources import recheck_plan_evidence

            artifacts = plan["artifacts"]
            before = _document(root, artifacts["before_snapshot"])
            health = _document(root, artifacts["before_health"])
            recheck_plan_evidence(
                review["lab_dependency_review"],
                before,
                health,
                root / Path(artifacts["before_snapshot"]),
            )
        receipt = review.get("ds05a_coverage")
        if receipt:
            from .lab_route_coverage import validate_scope
            from .lab_rs_review import check_peers
            from .health.parsers import parse_nxos_command
            artifacts = plan["artifacts"]
            context = _document(root, artifacts["desired_context"])
            candidate = _document(root, artifacts["desired_candidate"])
            before = _document(root, artifacts["before_snapshot"])
            def current_outages():
                return validate_scope(receipt, candidate, before, context["project_root"], before_path=root / artifacts["before_snapshot"])
            idle = current_outages()
            scope = receipt["scope"]
        for index, host in enumerate(hosts):
            step = "device_observation"
            check()
            connection = connect(host)
            try:
                check()
                body = connection.send_command(
                    "show running-config",
                    read_timeout=120,
                    strip_prompt=True,
                    strip_command=True,
                )
                if not isinstance(body, str) or len(body.encode()) > 64 * 1024**2:
                    fail(
                        f"{host}: 投入前 Config の形式・容量を確認してください。",
                        "DESIRED_INCOMPLETE",
                    )
                path = folder / f"config-{index:04d}.txt"
                atomic_write_bytes(root, path, body.encode())
                record["hosts"][host] = dict(
                    file=str(path.relative_to(root)),
                    sha256=source_sha256(path),
                    collected_at=datetime.now(timezone.utc).isoformat(),
                )
                write()
                if host in observations or (receipt and host in idle):
                    from .desired_route_live_forwarding import verify

                    sources = record.setdefault("forwarding_sources", {}).setdefault(
                        host, {}
                    )

                    def read(command):
                        check_reservation()
                        output = connection.send_command(
                            command,
                            read_timeout=120,
                            strip_prompt=True,
                            strip_command=True,
                        )
                        if (
                            not isinstance(output, str)
                            or len(output.encode()) > 64 * 1024**2
                        ):
                            fail(
                                f"{host}: {command} の形式・容量を確認してください。",
                                "DESIRED_INCOMPLETE",
                            )
                        raw = folder / f"show-{index:04d}-{len(sources):02d}.txt"
                        atomic_write_bytes(root, raw, output.encode())
                        sources[command] = dict(
                            file=str(raw.relative_to(root)), sha256=source_sha256(raw)
                        )
                        return output

                    if receipt and host in idle:
                        _, parsed = parse_nxos_command("bgp_l2vpn_evpn_summary", read("show bgp l2vpn evpn summary"))
                        issues = check_peers(host, scope["established"][host], idle[host], body,
                                            parsed["nxos-overlay"]["evpn_bgp"], scope["external_unverified"].get(host))
                        if issues:
                            fail(" / ".join(issues), "DESIRED_STALE")
                    if host in observations:
                        verify(host, observations[host], body, read)
                bodies[host] = body
                check()
            finally:
                disconnect(connection)
        if receipt:
            step = "planned_outages"
            current_outages()
        step = "config_baseline"
        proof = verify_baseline(review, bodies)
        if communication:
            step = "endpoint_bindings"
            record["endpoints"] = endpoint_probe.verify_endpoints(
                communication, check_reservation
            )
            if record["endpoints"] != {
                k: v["binding_sha256"] for k, v in communication["endpoints"].items()
            }:
                fail("承認済み通信端点の実測が不足しています。", "DESIRED_INCOMPLETE")
        step = "final_validation"
        check()
        record.update(
            status="PASS",
            proof=proof,
            completed_at=datetime.now(timezone.utc).isoformat(),
        )
        write()
        return dict(record, record_path=str((folder / "result.json").relative_to(root)))
    except BaseException as exc:
        record.update(
            status="FAILED",
            failed_step=step,
            error_code=getattr(exc, "code", type(exc).__name__),
            completed_at=datetime.now(timezone.utc).isoformat(),
        )
        write()
        if isinstance(exc, DesiredError):
            raise RouteDependencyPrecheckError(exc.code, str(exc)) from exc
        raise


def require_current(workspace, plan, proof):
    """Fence the interval between all-host reads and the first mutating command."""
    review = inputs(workspace, plan)
    if proof is None and review is None:
        return
    if review is not None:
        require_planning_reservation(
            review.get("planning_reservation"), workspace.operation_root.resolve()
        )
    if (
        review is None
        or not isinstance(proof, dict)
        or review["hash"] != proof.get("review_sha256")
        or set(proof.get("hosts", {})) != set(review["operation_baseline"]["devices"])
        or proof.get("proof")
        != dict(
            result="PASS",
            baseline_hash=canonical_sha256(review["operation_baseline"]),
            hosts=sorted(review["operation_baseline"]["devices"]),
        )
        or proof.get("status") != "PASS"
    ):
        fail("投入前の依存確認と固定計画が一致しません。", "DESIRED_STALE")
    root = workspace.operation_root.resolve()
    if _document(root, proof["record_path"]) != {
        k: v for k, v in proof.items() if k != "record_path"
    }:
        fail("投入前の依存確認の記録が変わりました。", "DESIRED_STALE")
    communication, observations = _communication_inputs(review)
    forwarding_sources = proof.get("forwarding_sources", {})
    peer_hosts = set(review.get("ds05a_coverage", {}).get("scope", {}).get("established", {}))
    if communication and (
        set(forwarding_sources) != set(observations) | peer_hosts
        or any("show bgp l2vpn evpn summary" not in forwarding_sources.get(host, {}) for host in peer_hosts)
        or any(not rows for rows in forwarding_sources.values())
        or proof.get("endpoints")
        != {k: v["binding_sha256"] for k, v in communication["endpoints"].items()}
    ):
        fail("通信端点・転送経路の投入前照合が未完了です。", "DESIRED_INCOMPLETE")
    sources = [
        *proof["hosts"].values(),
        *(s for rows in forwarding_sources.values() for s in rows.values()),
    ]
    for source in sources:
        path = root / source["file"]
        if (
            not path.resolve().is_relative_to(root)
            or any(p.is_symlink() for p in (path, *path.parents))
            or not path.is_file()
            or source_sha256(path) != source["sha256"]
        ):
            fail("投入前 Config の固定根拠が変わりました。", "DESIRED_STALE")
    if "ds05a_coverage" in review:
        from .lab_route_coverage import validate_scope
        artifacts = plan["artifacts"]
        context = _document(root, artifacts["desired_context"])
        validate_scope(review["ds05a_coverage"], _document(root, artifacts["desired_candidate"]),
                       _document(root, artifacts["before_snapshot"]), context["project_root"],
                       before_path=root / artifacts["before_snapshot"])
    require_dependencies(proof["hosts"], workspace.operation_root.resolve())
