"""Session-bound, read-only check exception previews. No draft storage."""

from datetime import UTC, datetime
import hmac
import json
import secrets
import threading
import time
from typing import Literal

from ..health.check_exceptions import VERSION, REASONS, identify
from ..project import ProjectError
from ..report_export import safe_cell
from .artifact_sources import manifest_paths
from .exception_conditions import (
    Boundaries,
    broad,
    Model,
    Preview,
    ExampleReply,
    invalid,
    limit,
    stale,
)
from .exception_evidence import (
    Proof,
    devices_for,
    eligible_job,
    select_fabric,
    read_result,
    verify_rows,
)
from .iam import ancestors, roles_for
from .jobs import missing
from .large_files import fail
from .reference_access import authorized
from .saved_insights import verified_health
from .saved_results import ScopedResults

PAGE = 25
TTL = 300
MAX_EVENTS = 10000
KEY = secrets.token_bytes(32)
SLOTS = threading.BoundedSemaphore(2)


def sign(*parts):
    raw = json.dumps(
        parts, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode()
    return hmac.digest(KEY, raw, "sha256").hex()


def row_key(reader, token, ident, entry):
    return sign(
        "row", token, reader.project, reader.scope, ident, entry["id"], entry["sha256"]
    )


def decorate(reader, token, ident, payload, reply):
    table = reply["table"]
    if eligible_job(payload) and "row_indices" in table:
        key = row_key(reader, token, ident, reply)
        table["exception_refs"] = [sign(key, i) for i in table["row_indices"]]
    return reply


def test_examples(jobs, token, project, body):
    with authorized(jobs, token) as auth:
        with jobs.store.transaction() as db:
            scopes, grants = jobs.iam._graph(db, auth.actor)
            if (
                body.scope_id not in scopes
                or project not in ancestors(scopes, body.scope_id)
                or scopes[project]["kind"] != "project"
                or not any(
                    body.scope_id in ancestors(scopes, s)
                    and roles_for(scopes, grants, s)
                    for s in scopes
                )
            ):
                missing()
        if sum(len(s.encode()) for s in body.examples) > 204800:
            limit()
        match = body.matcher()
        return ExampleReply(
            version=VERSION,
            broad=broad(body, match),
            ranges=[match(s) for s in body.examples],
        )


class Device(Model):
    host: str
    id: str
    candidates: int = 0
    held: int = 0
    remaining: int = 0


class Detail(Model):
    whole_row: bool
    comparison: Literal["first", "same", "changed", "unknown", "none"]
    previous_detail: str | None
    ref: str
    row_ref: str
    position: int
    host: str
    device: str | None
    profile: str
    check_id: str
    original: str
    severity: str | None
    detail: str | None
    observed: str | None
    seconds: int | None
    thresholds: tuple[float, float, float] | None
    percent: float | None
    state: Literal["held", "candidate", "remaining"]
    reason: str | None
    code: str | None


class PreviewReply(Model):
    risk: Literal["Low", "Medium", "High", "Critical"]
    warnings: list[str]
    first_matches: int
    changed: int
    incomparable: int
    hits: int
    version: int
    source: str
    expires: int
    inventory: str
    fabric: str | None
    generation: str
    evaluation: str
    period: Boundaries | None
    devices: list[Device]
    checks: int
    original: dict[str, int]
    skipped: int
    unexecuted: int
    events: int
    candidates: int
    remaining: int
    held_checks: int
    remaining_checks: int
    all_matched: bool
    matched: int
    page: int
    rows: list[Detail]
    next_cursor: str | None
    previous_cursor: str | None


def issue(binding, stamp):
    return str(stamp) + "." + sign("source", binding, stamp)


def validate_source(body, binding, now):
    if body.source is None:
        if body.draft or body.cursor or body.events:
            stale()
        return now
    try:
        stamp = int(body.source.split(".")[0])
    except ValueError:
        stale()
    if not stamp <= now < stamp + TTL or not hmac.compare_digest(
        body.source, issue(binding, stamp)
    ):
        stale()
    return stamp


def page_number(cursor, key):
    if cursor is None:
        return 0
    try:
        n = int(cursor.split(".")[0])
    except ValueError:
        stale()
    if n < 0 or cursor != str(n) + "." + sign(key, n):
        stale()
    return n


def guarded(findings, deadline):
    """Use only complete, visible values for comparison, counts and display."""
    count = size = 0
    for f in findings:
        if time.monotonic() > deadline:
            limit()
        if (
            safe_cell(f.profile) != f.profile
            or safe_cell(f.check) != f.check
            or f.whole_row
            and any(safe_cell(e.detail) != e.detail for e in f.events)
        ):
            f.events = []
            f.held = "detail"
        for e in f.events:
            count += 1
            size += len(e.detail.encode())
            if count > MAX_EVENTS or size > 20_480_000 or len(e.detail) > 2048:
                limit()
        yield f


def key_for(f, event):
    return (f.device, f.profile, f.check, event.identity[:-1])


def prior_index(rows, findings, devices, deadline):
    previous = {}
    for row in rows:
        if row["result"] not in ("FAIL", "WARN") and row["host"] in devices:
            k = (
                devices[row["host"]],
                row["profile"],
                row["check_id"],
                (row.get("resource"), None, None, None),
            )
            previous[k] = (
                False if row["result"] == "PASS" and k not in previous else None
            )
    for f in guarded(findings, deadline):
        if not f.device:
            continue
        for event in f.events:
            key = key_for(f, event)
            previous[key] = None if key in previous or f.held or f.ambiguous else event
    return previous


def risk_for(draft, match, expanded, count, eligible, whole, changes, new, unknown):
    warnings = []
    level = 0

    def warn(severity, text):
        nonlocal level
        level = max(level, severity)
        warnings.append(text)

    if draft:
        c = draft.condition
        if broad(c, match):
            warn(
                3,
                "全件に一致する可能性がある正規表現です。将来の別の異常も対象になり得ます。",
            )
        elif c.mode == "regex":
            warn(2, "正規表現の一致範囲を反例でも確認してください。")
        elif c.mode != "exact" or c.ignore_case:
            warn(1, "完全一致より広い範囲の詳細に一致する可能性があります。")
        if c.check_id in {"collection_complete", "collection_completeness"}:
            warn(3, "収集の不備や解析漏れを見落とすおそれがあります。")
        if whole and (
            c.profile != "network-baseline-nxos"
            or c.check_id
            not in {
                "cpu_utilization",
                "memory_utilization",
                "system_identity",
            }
        ):
            warn(
                2,
                "検査行全体が対象です。同じ行の別の障害も含む可能性があります。",
            )
        if c.check_id == "interface_utilization" and c.mode != "exact":
            warn(
                2,
                "指定した条件によっては別のポートや方向の帯域使用率も対象になります。",
            )
        if c.result == "both":
            warn(2, "FAIL と WARN の両方を対象にしています。")
        if len(draft.devices) > 1:
            warn(1, "複数の機器が対象です。登録前に対象機器を確認してください。")
        if draft.period.kind == "unlimited":
            warn(1, "無期限です。見直し日の設定を推奨します。")
        if expanded:
            warn(2, "複数または選択時と異なるリソース・方向・測定条件に一致しました。")
        if count and count == eligible and count > 1 and c.mode != "exact":
            warn(2, "今回の指定チェック・判定がすべて一致しました。")
        if changes and draft.on_change == "warn":
            warn(
                2,
                "詳細が変化した一致も候補に含めます。追加の異常がないか確認してください。",
            )
        if new:
            warn(1, "比較元では一致しなかった事象があります。")
        if unknown:
            warn(2, "比較できない一致を保留しました。")
    return ["Low", "Medium", "High", "Critical"][level], warnings


def calculate(
    body, findings, devices, source, row_secret, stamp, deadline, previous=None
):
    draft = body.draft
    match = period = None
    selected = set()
    if draft:
        draft.validate_text()
        selected = set(draft.devices)
        if not selected <= set(devices.values()):
            missing()
        condition = draft.condition
        match = condition.matcher()
        period = draft.period.boundaries(datetime.fromtimestamp(stamp, UTC))

    def matches(e):
        return condition.result in ("both", e.severity) and match(e.detail) is not None

    origins = set(body.row_refs)
    if len(origins) != len(body.row_refs) or (origins and body.row_ref):
        invalid("選択した検査行の重複を解消してください。")
    if body.row_ref:
        origins.add(body.row_ref)
    missing_rows = origins.copy()
    by_id = {v: Device(host=h, id=v) for h, v in devices.items()}
    rows = []
    selected_refs = set(body.events)
    if len(selected_refs) != len(body.events):
        invalid("同じ事象が重複しています。")
    seed = set()
    anchors = set()
    expanded = set()
    matched = {}
    total = eligible = new = changes = unknown = 0
    whole = False
    for f in guarded(findings, deadline):
        row = sign(row_secret, f.position)
        missing_rows.discard(row)
        for event in f.events or [None]:
            ref = sign(source, row, f.device, event.identity if event else None)
            rows.append((f, event, row, ref))
            if not event or f.held:
                continue
            total += 1
            if ref in selected_refs:
                if origins and row not in origins:
                    stale()
                anchors.add(event.identity)
                seed.add((f.profile, f.check))
                selected_refs.remove(ref)
            if (
                not draft
                or f.device not in selected
                or (f.profile, f.check) != (condition.profile, condition.check_id)
            ):
                continue
            whole |= f.whole_row
            if condition.result not in ("both", event.severity):
                continue
            eligible += 1
            if not matches(event):
                continue
            expanded.add(event.identity)
            before = None
            comparison = "none"
            if previous is not None:
                old = None if f.ambiguous else previous.get(key_for(f, event))
                if old is None:
                    comparison = "unknown"
                    unknown += 1
                elif old is False or not matches(old):
                    comparison = "first"
                    new += 1
                elif old.detail != event.detail or old.severity != event.severity:
                    comparison = "changed"
                    changes += 1
                else:
                    comparison = "same"
                if old:
                    before = old.detail
            matched[ref] = (comparison, before)
    if missing_rows or selected_refs or (draft and origins and not body.events):
        stale()
    if body.events and not draft:
        invalid("試算条件を指定してください。")
    if seed and seed != {(condition.profile, condition.check_id)}:
        invalid("同じ Profile・チェックの事象を選んでください。")
    widened = len(expanded) > 1 or bool(anchors and not expanded <= anchors)
    risk, warnings = risk_for(
        draft, match, widened, len(matched), eligible, whole, changes, new, unknown
    )
    key = sign("page", source, body.model_dump(exclude={"cursor", "source"}))
    page = page_number(body.cursor, key)
    visible = []
    held = set()
    remaining = set()
    candidates = 0
    count = 0
    query = body.query.casefold()
    for f, event, row, ref in rows:
        comparison, before = matched.get(ref, ("none", None))
        reason = f.held
        if comparison == "unknown" or (
            comparison == "changed" and draft.on_change == "hold"
        ):
            reason = comparison
        status = "held" if reason else "candidate" if ref in matched else "remaining"
        if status != "candidate":
            remaining.add(f.position)
        else:
            candidates += 1
        if f.device:
            device = by_id[f.device]
            if reason and f.position not in held:
                device.held += 1
            elif status == "candidate":
                device.candidates += 1
            elif not reason:
                device.remaining += 1
        if reason:
            held.add(f.position)
        if not draft and origins and row not in origins:
            continue
        if body.focus == "hits":
            if ref not in matched:
                continue
        elif body.focus not in ("all", status, comparison):
            continue
        if (
            query
            and query
            not in " ".join(
                (
                    f.host,
                    safe_cell(f.check),
                    f.original,
                    event.detail if event else "",
                    status,
                )
            ).casefold()
        ):
            continue
        if page * PAGE <= count < (page + 1) * PAGE:
            visible.append(
                Detail(
                    ref=ref,
                    whole_row=f.whole_row,
                    comparison=comparison,
                    previous_detail=before,
                    row_ref=row,
                    position=f.position,
                    host=f.host,
                    device=f.device,
                    profile=safe_cell(f.profile),
                    check_id=safe_cell(f.check),
                    original=f.original,
                    severity=event.severity if event else None,
                    detail=event.detail if event else None,
                    observed=event.observed if event else None,
                    seconds=event.seconds if event else None,
                    thresholds=event.thresholds if event else None,
                    percent=event.percent if event else None,
                    state=status,
                    reason=REASONS.get(reason),
                    code=reason,
                )
            )
        count += 1
    if page and not visible:
        stale()

    def cursor(n):
        return str(n) + "." + sign(key, n)

    return dict(
        evaluation=key,
        risk=risk,
        warnings=warnings,
        first_matches=new,
        changed=changes,
        incomparable=unknown,
        hits=len(matched),
        period=period,
        devices=list(by_id.values()),
        events=total,
        candidates=candidates,
        remaining=total - candidates,
        held_checks=len(held),
        remaining_checks=len(remaining),
        all_matched=bool(candidates and not remaining),
        matched=count,
        page=page,
        rows=visible,
        next_cursor=cursor(page + 1) if count > (page + 1) * PAGE else None,
        previous_cursor=cursor(page - 1) if page else None,
    )


class InspectionResults(ScopedResults):
    def listing_metadata(self, payload, result):
        groups = payload.get("fabric_groups")
        fabric_ids = (
            [group["id"] for group in groups]
            if groups
            else [payload.get("shared_fabric_id")]
        )
        return {"inspection_fabrics": [key for key in fabric_ids if key]}

    def allowed(self, db, actor, row):
        return eligible_job(json.loads(row["payload"])) and super().allowed(
            db, actor, row
        )


def compare_source(reader, token, auth, ident, selected, state, baseline, deadline):
    if not baseline:
        return None
    with verified_health(reader, token, baseline.ident, baseline.artifact) as (
        payload,
        _,
        manifest,
        entry,
        stream,
    ):
        prior = select_fabric(payload, manifest, entry["path"])
        if prior.get("shared_fabric_id") != selected.get("shared_fabric_id"):
            invalid("同じ Fabric の比較元を指定してください。")
        if baseline.generation != entry["sha256"]:
            stale()
        if (
            auth.jobs_fixed[baseline.ident]["created"]
            >= auth.jobs_fixed[ident]["created"]
        ):
            invalid("比較元には、より前に開始した通常点検を指定してください。")
        document = read_result(stream, deadline)
        devices = devices_for(state, prior, verify_rows(document, prior))
        with manifest_paths(
            reader.folder(baseline.ident, payload), manifest["files"]
        ) as resolve:
            proof = Proof(manifest, entry, document, prior, resolve, deadline)
            rows = document["checks"]
            return prior_index(
                rows, identify(rows, devices, proof.evidence), devices, deadline
            )


def preview(
    inventory,
    token,
    project,
    ident,
    artifact,
    body: Preview,
    *,
    capture=None,
    verify_target=None,
):
    reader = InspectionResults(inventory.jobs, project, body.scope_id, sensitive=True)
    deadline = time.monotonic() + 15
    if not SLOTS.acquire(blocking=False):
        limit()
    try:
        with authorized(reader.jobs, token) as auth:
            with verified_health(reader, token, ident, artifact) as (
                payload,
                result,
                manifest,
                entry,
                stream,
            ):
                with reader.store.transaction() as db:
                    _, service = inventory.registered(db, project)
                state = service.inspect()
                if (
                    state["pending"]
                    or not state["current"]
                    or not isinstance(state.get("plan"), dict)
                ):
                    stale()
                auth.project_state(service, state)
                with reader.store.transaction() as db:
                    inventory.require_identity(db, project, state)
                selected = select_fabric(payload, manifest, entry["path"])
                if body.generation != entry["sha256"]:
                    stale()
                binding = sign(
                    VERSION,
                    "no-rules",
                    auth.actor,
                    auth.fixed,
                    token,
                    project,
                    body.scope_id,
                    ident,
                    artifact,
                    selected["required_scopes"],
                    selected.get("shared_fabric_id"),
                    sign(payload),
                    result["artifacts_sha256"],
                    entry["sha256"],
                    state["current"],
                    sign(state["plan"].get("device_registry", {})),
                )
                stamp = validate_source(body, binding, int(time.time()))
                source = issue(binding, stamp)
                document = read_result(stream, deadline)
                hosts = verify_rows(document, selected)
                devices = devices_for(state, selected, hosts)
                if verify_target is not None:
                    # Same signed source and same device mapping. No rule matching
                    # or reclassification of previously recorded evidence.
                    by_id = {v: k for k, v in devices.items()}
                    if selected.get("shared_fabric_id") != verify_target[
                        "fabric"
                    ] or any(
                        by_id.get(k) != v for k, v in verify_target["devices"].items()
                    ):
                        stale()
                    if time.monotonic() > deadline:
                        limit()
                    if time.time() >= stamp + TTL:
                        stale()
                    return state["current"], stamp + TTL
                previous = compare_source(
                    reader,
                    token,
                    auth,
                    ident,
                    selected,
                    state,
                    body.draft.baseline if body.draft else None,
                    deadline,
                )
                with manifest_paths(
                    reader.folder(ident, payload), manifest["files"]
                ) as resolve:
                    proof = Proof(
                        manifest, entry, document, selected, resolve, deadline
                    )
                    findings = identify(document["checks"], devices, proof.evidence)
                    if capture is not None:
                        findings = list(findings)
                        capture.update(
                            created=datetime.fromtimestamp(
                                auth.jobs_fixed[ident]["created"], UTC
                            ).isoformat(),
                            findings=findings,
                            document=document,
                            profile=selected.get("profile_hashes", {}),
                            manifest=result["artifacts_sha256"],
                        )
                    data = calculate(
                        body,
                        findings,
                        devices,
                        source,
                        row_key(reader, token, ident, entry),
                        stamp,
                        deadline,
                        previous,
                    )
                reply = PreviewReply(
                    version=VERSION,
                    source=source,
                    expires=stamp + TTL,
                    inventory=state["current"],
                    generation=entry["sha256"],
                    fabric=selected.get("shared_fabric_id"),
                    checks=len(document["checks"]),
                    original=document["counts"],
                    skipped=len(
                        selected.get("inspection_maintenance", {}).get("skipped", [])
                    ),
                    unexecuted=len(document.get("unexecuted_hosts", [])),
                    **data,
                )
        if time.monotonic() > deadline:
            limit()
        if time.time() >= stamp + TTL:
            stale()
        return reply
    except ProjectError:
        stale()
    except (KeyError, IndexError, TypeError, ValueError, RecursionError, OverflowError):
        fail()
    finally:
        SLOTS.release()
