"""Bounded re-observation driver; collection and immutable storage stay external."""

from dataclasses import dataclass
from datetime import datetime
import math
import re
import time

from ..schema import validate_document
from .overlay_evaluator import _result


class ConvergenceError(ValueError):
    """Invalid or reused observation; never safe to treat as convergence."""


@dataclass(frozen=True)
class Policy:
    interval_seconds: float = 15
    timeout_seconds: float = 300
    consecutive_passes: int = 2

    def __post_init__(self):
        if (
            isinstance(self.interval_seconds, bool)
            or isinstance(self.timeout_seconds, bool)
            or not math.isfinite(self.interval_seconds)
            or not math.isfinite(self.timeout_seconds)
            or self.interval_seconds <= 0
            or self.timeout_seconds <= 0
            or type(self.consecutive_passes) is not int
            or not 1 <= self.consecutive_passes <= 100
        ):
            raise ValueError("invalid convergence policy")


@dataclass(frozen=True)
class Observation:
    # Hashes must come from the caller's pinned artifact loader, not user JSON.
    condition_sha256: str
    snapshot_sha256: str
    started_at: datetime
    completed_at: datetime
    result: dict


def replay(observations, *, condition_sha256, policy):
    """Validate retained real observations without treating a replay as a read.

    Only a suffix ending at the newest observation can establish convergence.
    A short healthy sequence is PENDING, not a successful one-sample run.
    """
    samples = list(observations)[-policy.consecutive_passes:]
    if not samples:
        raise ConvergenceError("observations are required")
    for previous, current in zip(samples, samples[1:]):
        if (current.started_at - previous.completed_at).total_seconds() < policy.interval_seconds:
            raise ConvergenceError("observations were collected too close together")
    origin = samples[0].started_at
    position = 0
    elapsed = 0.0

    def collect(_number):
        nonlocal position, elapsed
        sample = samples[position]
        position += 1
        elapsed = (sample.completed_at - origin).total_seconds()
        return sample

    def wait(seconds):
        nonlocal elapsed
        elapsed = policy.timeout_seconds if position == len(samples) else elapsed + seconds

    summary = run(collect, condition_sha256=condition_sha256, policy=policy,
                  clock=lambda: elapsed, wait=wait)
    if (summary["status"] == "TIMEOUT" and position == len(samples)
            and (samples[-1].completed_at - origin).total_seconds() < policy.timeout_seconds):
        summary["status"] = "PENDING"
    return summary


def run(
    collect,
    *,
    condition_sha256,
    policy=None,
    clock=time.monotonic,
    wait=time.sleep,
    checkpoint=lambda: None,
    initial=(),
    elapsed_seconds=0,
):
    """Collect a new immutable attempt per iteration, stopping on unsafe results.

    Callback exceptions propagate; their attempts belong to the collector. The
    returned summary cannot approve an Operation or mark a configuration saved.
    """
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", condition_sha256):
        raise ValueError("pinned convergence condition hash required")
    policy = policy or Policy()
    if not math.isfinite(elapsed_seconds) or elapsed_seconds < 0:
        raise ValueError("invalid retained observation age")
    pending = list(initial)
    for left, right in zip(pending, pending[1:]):
        if (right.started_at - left.completed_at).total_seconds() < policy.interval_seconds:
            raise ConvergenceError("retained observations were collected too close together")
    deadline = clock() + policy.timeout_seconds - elapsed_seconds
    records, seen = [], set()
    previous_end = keys = change_id = None
    consecutive = 0

    def finish(status):
        return dict(
            status=status,
            converged=status == "CONVERGED",
            condition_sha256=condition_sha256,
            required_consecutive_passes=policy.consecutive_passes,
            attempts=records,
        )

    for attempt in range(1, 101):
        checkpoint()
        if clock() >= deadline:
            return finish("TIMEOUT")
        sample = pending.pop(0) if pending else collect(attempt)
        if (
            not isinstance(sample, Observation)
            or sample.condition_sha256 != condition_sha256
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", sample.snapshot_sha256)
            or sample.snapshot_sha256 in seen
        ):
            raise ConvergenceError("changed condition or reused observation")
        if (
            sample.started_at.utcoffset() is None
            or sample.completed_at.utcoffset() is None
            or sample.completed_at < sample.started_at
            or previous_end is not None
            and sample.started_at <= previous_end
        ):
            raise ConvergenceError("overlapping, reversed or naive observation time")
        previous_end = sample.completed_at
        seen.add(sample.snapshot_sha256)
        result = sample.result
        validate_document(result, kind="OverlayHealthResult")
        checks = result["checks"]
        counts = {
            k.lower(): sum(c["result"] == k for c in checks)
            for k in ("PASS", "WARN", "FAIL", "UNKNOWN", "NOT_APPLICABLE", "PLAN_ERROR")
        }
        sections = {
            key: _result([c for c in checks if c["section"] == key])
            for key in ("configuration", "operational", "impact")
        }
        if counts != result["counts"] or sections != result["sections"]:
            raise ConvergenceError("result summary and individual checks disagree")
        current_keys = sorted((c["check_id"], c["host"], c["resource"]) for c in checks)
        if not checks or keys is not None and keys != current_keys:
            raise ConvergenceError("missing or changed checks")
        keys = current_keys
        if change_id is not None and change_id != result["change_id"]:
            raise ConvergenceError("changed Operation identity")
        change_id = result["change_id"]
        unhealthy = [c for c in checks if c["result"] not in {"PASS", "NOT_APPLICABLE"}]
        healthy = (
            not unhealthy
            and result["result"] in {"VERIFIED", "OBSERVED_HEALTHY"}
            and not result["conflicts"]
            and not result["warnings"]
        )
        retryable = (
            result["result"] == "FAIL"
            and bool(unhealthy)
            and not result["conflicts"]
            and not result["warnings"]
            and all(
                c["result"] == "FAIL" and c.get("retryable") is True
                and c["section"] == "operational" for c in unhealthy
            )
        )
        consecutive = consecutive + 1 if healthy else 0
        records.append(
            dict(
                attempt=attempt,
                snapshot_sha256=sample.snapshot_sha256,
                started_at=sample.started_at.isoformat(),
                completed_at=sample.completed_at.isoformat(),
                result=result["result"],
                consecutive_passes=consecutive,
                retryable=retryable,
            )
        )
        if not healthy and not retryable:
            return finish("STOPPED")
        if clock() >= deadline:
            return finish("TIMEOUT")
        if consecutive >= policy.consecutive_passes:
            return finish("CONVERGED")
        if attempt == 100:
            return finish("LIMIT")
        if pending:
            continue  # Replay retained evidence; this does not start a new read.
        # Check cancellation during a long interval, not only at its end.
        wake = min(clock() + policy.interval_seconds, deadline)
        while clock() < wake:
            checkpoint()
            remaining = wake - clock()
            if remaining <= 0:
                break
            wait(min(1.0, remaining))
    raise AssertionError("unreachable convergence loop")
