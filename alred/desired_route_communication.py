"""Bounded active-probe evidence contract, independent of SSH and publication.

Only an explicitly authorized endpoint adapter may call capture. The caller
must bind its returned evidence to the immutable Operation attempt/manifest;
self-hashes do not authorize execution or replace that outer provenance.
"""

from datetime import datetime, timezone
from hashlib import sha256
from ipaddress import ip_address
from copy import deepcopy
import math
import re

from .desired_state import DesiredError, fail
from .health.communication import CommunicationParseError, assess, parse
from .schema import canonical_sha256

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
HASH = re.compile(r"sha256:[a-f0-9]{64}")


class ProbeVerificationError(DesiredError):
    """A ping replied, but its endpoint binding could not be verified afterward."""

    def __init__(self, context, stdout, cause):
        super().__init__(
            getattr(cause, "code", "DESIRED_INCOMPLETE"),
            "通信応答後の端点照合が完了していません。原文を保持して試験を停止します。",
        )
        # A successful ping exit code must not survive failed identity checks.
        self.reply = dict(context=deepcopy(context), stdout=stdout, returncode=None)


def _address(text):
    value = ip_address(text)
    if (
        str(value) != text
        or value.is_unspecified
        or value.is_multicast
        or value.is_link_local
        or getattr(value, "scope_id", None)
    ):
        raise ValueError("canonical unicast endpoint required")
    return value


def validate_plan(plan):
    try:
        if (
            set(plan) != {"version", "endpoints", "phases"}
            or type(plan["version"]) is not int
            or plan["version"] != 1
        ):
            raise ValueError()
        endpoints = plan["endpoints"]
        if not isinstance(endpoints, dict) or not 2 <= len(endpoints) <= 100:
            raise ValueError()
        for key, endpoint in endpoints.items():
            if (
                not ID.fullmatch(key)
                or set(endpoint) != {"vrf", "addresses", "binding_sha256"}
                or not isinstance(endpoint["vrf"], str)
                or not 1 <= len(endpoint["vrf"]) <= 128
                or any(ord(c) < 32 for c in endpoint["vrf"])
                or not HASH.fullmatch(endpoint["binding_sha256"])
                or not 1 <= len(endpoint["addresses"]) <= 16
                or len(set(endpoint["addresses"])) != len(endpoint["addresses"])
            ):
                raise ValueError()
            for address in endpoint["addresses"]:
                _address(address)
        if set(plan["phases"]) != {"after", "rollback"}:
            raise ValueError()
        for probes in plan["phases"].values():
            if not isinstance(probes, list) or not 1 <= len(probes) <= 100:
                raise ValueError()
            names, tuples = {}, set()
            for p in probes:
                if (
                    set(p)
                    != {
                        "id",
                        "source_endpoint",
                        "destination_endpoint",
                        "source_ip",
                        "destination_ip",
                        "expectation",
                        "controls",
                    }
                    or not ID.fullmatch(p["id"])
                    or p["id"] in names
                    or p["expectation"] not in {"allowed", "forbidden"}
                    or not isinstance(p["controls"], list)
                    or len(set(p["controls"])) != len(p["controls"])
                ):
                    raise ValueError()
                source, dest = (
                    endpoints[p["source_endpoint"]],
                    endpoints[p["destination_endpoint"]],
                )
                if (
                    p["source_endpoint"] == p["destination_endpoint"]
                    or p["source_ip"] == p["destination_ip"]
                    or p["source_ip"] not in source["addresses"]
                    or p["destination_ip"] not in dest["addresses"]
                    or _address(p["source_ip"]).version
                    != _address(p["destination_ip"]).version
                ):
                    raise ValueError()
                pair = tuple(
                    p[k]
                    for k in (
                        "source_endpoint",
                        "source_ip",
                        "destination_endpoint",
                        "destination_ip",
                    )
                )
                if pair in tuples:
                    raise ValueError()
                tuples.add(pair)
                names[p["id"]] = p
            for p in probes:
                if any(
                    c not in names
                    or c == p["id"]
                    or names[c]["expectation"] != "allowed"
                    for c in p["controls"]
                ):
                    raise ValueError()
                if p["expectation"] == "allowed" and p["controls"]:
                    raise ValueError()
                if p["expectation"] == "forbidden":
                    controls = [names[c] for c in p["controls"]]
                    if not any(
                        c["source_endpoint"] == p["source_endpoint"]
                        and c["source_ip"] == p["source_ip"]
                        for c in controls
                    ) or not any(
                        c["destination_endpoint"] == p["destination_endpoint"]
                        and c["destination_ip"] == p["destination_ip"]
                        for c in controls
                    ):
                        raise ValueError()
                # Require an independently executed return-direction test.
                if (
                    p["destination_endpoint"],
                    p["destination_ip"],
                    p["source_endpoint"],
                    p["source_ip"],
                ) not in tuples:
                    raise ValueError()
        return plan
    except (KeyError, TypeError, ValueError):
        fail(
            "通信試験の固定端点・工程・往復の probe・対照試験を確認してください。",
            "DESIRED_INVALID",
        )


def context(plan, phase, probe):
    return dict(
        phase=phase,
        plan_sha256=canonical_sha256(plan),
        probe=deepcopy(probe),
        source=deepcopy(plan["endpoints"][probe["source_endpoint"]]),
        destination=deepcopy(plan["endpoints"][probe["destination_endpoint"]]),
    )


def _stage_format(stages):
    return (
        isinstance(stages, dict)
        and set(stages) == {"before", "ping", "after"}
        and all(
            type(value) in (int, float) and math.isfinite(value) and value >= 0
            for value in stages.values()
        )
    )


def capture(
    plan,
    phase,
    snapshot_sha256,
    run,
    *,
    check=lambda: None,
    now=lambda: datetime.now(timezone.utc),
    observed=lambda row: None,
):
    """run(context) must bound ping and each endpoint check to 15 seconds.

    Return {context, returncode, stdout, optional stage_seconds}; context comes from verified endpoint
    bindings. This service does not execute commands or accept free-form argv.
    """
    validate_plan(plan)
    if phase not in plan["phases"] or not HASH.fullmatch(snapshot_sha256):
        fail("通信試験の工程・Snapshot を確認してください。", "DESIRED_INVALID")
    proof = dict(
        version=2,
        plan_sha256=canonical_sha256(plan),
        phase=phase,
        snapshot_sha256=snapshot_sha256,
        started_at=now().isoformat(),
        observations=[],
    )
    for probe in plan["phases"][phase]:
        check()
        expected = context(plan, phase, probe)
        started = now()
        verification_error = None
        try:
            reply = run(deepcopy(expected))
        except ProbeVerificationError as exc:
            verification_error, reply = exc, exc.reply
        except TimeoutError:
            reply = dict(context=expected, returncode=None, stdout="")
        completed = now()
        if (
            not isinstance(reply, dict)
            or set(reply) not in (
                {"context", "returncode", "stdout"},
                {"context", "returncode", "stdout", "stage_seconds"},
            )
            or reply["context"] != expected
            or not isinstance(reply["stdout"], str)
            or len(reply["stdout"].encode()) > 64 * 1024
            or ("stage_seconds" in reply and not _stage_format(reply["stage_seconds"]))
        ):
            fail(
                "通信試験の端点 context・応答形式が固定条件と一致しません。",
                "DESIRED_INCOMPLETE",
            )
        row = dict(
            reply,
            id=probe["id"],
            started_at=started.isoformat(),
            completed_at=completed.isoformat(),
            stdout_sha256="sha256:" + sha256(reply["stdout"].encode()).hexdigest(),
        )
        proof["observations"].append(row)
        observed(deepcopy(row))
        if verification_error:
            raise verification_error
        check()
    proof["completed_at"] = now().isoformat()
    return dict(proof, hash=canonical_sha256(proof))


def _time(text):
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        raise ValueError("timezone missing")
    return value


def verify(
    plan, proof, *, phase, snapshot_sha256, not_before, not_after, route_verified
):
    validate_plan(plan)
    try:
        if (
            proof["version"] not in (1, 2)
            or proof["hash"]
            != canonical_sha256({k: v for k, v in proof.items() if k != "hash"})
            or proof["plan_sha256"] != canonical_sha256(plan)
            or proof["phase"] != phase
            or proof["snapshot_sha256"] != snapshot_sha256
            or not _time(not_before)
            <= _time(proof["started_at"])
            <= _time(proof["completed_at"])
            <= _time(not_after)
        ):
            raise ValueError()
        probes = plan["phases"][phase]
        if [r["id"] for r in proof["observations"]] != [p["id"] for p in probes]:
            raise ValueError()
        values = {}
        previous = _time(proof["started_at"])
        for row, probe in zip(proof["observations"], probes):
            start, end = _time(row["started_at"]), _time(row["completed_at"])
            if (
                row["context"] != context(plan, phase, probe)
                or not previous <= start <= end <= _time(proof["completed_at"])
                or len(row["stdout"].encode()) > 64 * 1024
                or row["stdout_sha256"]
                != "sha256:" + sha256(row["stdout"].encode()).hexdigest()
            ):
                raise ValueError()
            previous = end
            stages = row.get("stage_seconds")
            limit = 15
            if stages is not None:
                if (
                    proof["version"] != 2
                    or not _stage_format(stages)
                    or any(value > 15 for value in stages.values())
                    or sum(stages.values()) > 45
                ):
                    continue
                limit = 45
            if (end - start).total_seconds() > limit:
                continue
            try:
                values[probe["id"]] = parse(row["stdout"], row["returncode"])
            except CommunicationParseError:
                continue
        return assess(probes, values, route_verified=route_verified)
    except (KeyError, TypeError, ValueError):
        fail(
            "通信証跡の原文・工程・Snapshot・時間範囲を照合できません。",
            "DESIRED_INCOMPLETE",
        )


FILENAME = "route-communication.json"


def record_operation(
    workspace,
    snapshot_path,
    *,
    run,
    checkpoint,
    lock,
    origin=None,
    now=lambda: datetime.now(timezone.utc),
):
    """Collect explicit approved probes after the readonly Snapshot is complete.

    The caller owns the execution adapter and its credential lifetime. Neither
    offline Snapshot building nor offline reevaluation calls this function.
    """
    from pathlib import Path
    from .desired_result import (
        _document,
        pinned_forwarding_verification,
        staged_configuration_contract,
    )
    from .operation import atomic_write_bytes
    from .schema import validate_document
    import json

    owner = origin or workspace
    lock.assert_held()
    if lock.workspace.operation_root.resolve() != owner.operation_root.resolve():
        fail("通信試験には同じ作業の排他が必要です。", "DESIRED_CONFLICT")
    root = workspace.operation_root.resolve()
    snapshot_path = Path(snapshot_path)
    snapshot = _document(root, snapshot_path)
    validate_document(snapshot, kind="HealthSnapshot")
    if snapshot["phase"] not in {"after", "rollback"} or snapshot["change_id"] != workspace.change_id:
        fail("通信試験は同じ作業の After／切り戻し収集に結び付けてください。", "DESIRED_CONFLICT")
    candidate = _document(root, "plan/desired_candidate.json")
    if origin:
        staged_configuration_contract(origin, workspace, candidate, lock=lock)
    fixed = pinned_forwarding_verification(owner, candidate)
    if not fixed or "communication_plan" not in fixed:
        fail("承認済みの通信試験条件がありません。", "DESIRED_INCOMPLETE")
    destination = snapshot_path.parent / FILENAME
    attempt = snapshot_path.parent / "route-communication-attempt"
    if (
        destination.exists()
        or destination.is_symlink()
        or attempt.exists()
        or attempt.is_symlink()
    ):
        fail(
            "通信試験の証跡は上書きできません。新しい収集工程で実行してください。",
            "DESIRED_CONFLICT",
        )
    frozen = canonical_sha256(fixed)

    def check():
        lock.assert_held()
        checkpoint()
        if (
            canonical_sha256(pinned_forwarding_verification(owner, candidate)) != frozen
            or _document(root, snapshot_path) != snapshot
        ):
            fail("通信試験中に固定条件・Snapshot が変わりました。", "DESIRED_STALE")

    check()
    attempt.mkdir(mode=0o700)

    def write(path, value):
        atomic_write_bytes(
            root, path, json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
        )

    write(
        attempt / "start.json",
        dict(
            phase=snapshot["phase"],
            snapshot_sha256=canonical_sha256(snapshot),
            verification_hash=fixed["hash"],
            started_at=now().isoformat(),
        ),
    )
    try:
        proof = capture(
            fixed["communication_plan"],
            snapshot["phase"],
            canonical_sha256(snapshot),
            run,
            check=check,
            now=now,
            observed=lambda row: write(attempt / ("probe-" + row["id"] + ".json"), row),
        )
        check()
        write(destination, proof)
        return proof
    except BaseException as exc:
        write(
            attempt / "failure.json",
            dict(
                error_code=getattr(exc, "code", type(exc).__name__),
                failed_at=now().isoformat(),
            ),
        )
        raise


def checks(snapshot, snapshot_path, fixed, *, completed_at, route_verified):
    """Read immutable probe evidence; never connect or silently reuse a phase."""
    from pathlib import Path
    import json
    from .desired_state import DesiredError

    plan = fixed.get("communication_plan")
    required = fixed["communication_required"]
    source = Path(snapshot_path).parent / FILENAME
    evidence = [dict(verification_hash=fixed["hash"], communication="NOT_TESTED")]
    result, message = (
        ("UNKNOWN", "必須の通信試験結果が未確認です。")
        if required or plan
        else ("NOT_APPLICABLE", "能動通信試験は任意です。通信未試験。")
    )
    verdicts = None
    if plan:
        try:
            # The path is a fixed sibling of the already verified Snapshot.
            if (
                source.is_symlink()
                or any(p.is_symlink() for p in source.parents)
                or source.stat().st_size > 8 * 1024 * 1024
            ):
                raise ValueError("unsafe communication source")
            raw = source.read_bytes()
            proof = json.loads(raw)
            verdicts = verify(
                plan,
                proof,
                phase=snapshot["phase"],
                snapshot_sha256=canonical_sha256(snapshot),
                not_before=snapshot["created_at"],
                not_after=completed_at.isoformat(),
                route_verified=route_verified,
            )
            evidence = [
                dict(
                    path=str(source),
                    sha256="sha256:" + sha256(raw).hexdigest(),
                    proof_hash=proof["hash"],
                    snapshot_sha256=canonical_sha256(snapshot),
                    verification_hash=fixed["hash"],
                    started_at=proof["started_at"],
                    completed_at=proof["completed_at"],
                    probes=verdicts,
                )
            ]
            from .health.overlay_evaluator import _result

            result = _result(verdicts)
            message = "固定端点の許可・禁止通信と対照試験の確認"
        except (OSError, UnicodeError, ValueError, TypeError, KeyError, DesiredError):
            result, message = "UNKNOWN", "同じ収集世代の通信試験証跡を確認できません。"
    return [
        dict(
            check_id="desired_route_leak_communication",
            section="operational",
            host="fabric",
            resource="route-leak",
            result=result,
            message=message,
            evidence=evidence,
            retryable=False,
        )
    ]
