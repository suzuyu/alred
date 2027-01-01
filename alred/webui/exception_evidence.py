"""Verify an inspection and replay only the two saved tables needed for bandwidth."""

from datetime import datetime
import hashlib
from pathlib import PurePosixPath
import re
import time

import ijson
import yaml

from ..evidence_yaml import load_manifest
from ..health.check_exceptions import PROFILE, Incomplete, require
from ..health.parsers import parser_provenance
from ..report_export import safe_cell
from ..schema import canonical_sha256, validate_document
from ..health.evaluator import _counts, _overall
from .exception_conditions import limit, stale
from .jobs import missing
from .large_files import CHUNK, fail, opened, strict_json
from .saved_insights import STATES


def read_result(stream, deadline):
    # Bound object count and nesting independently from the manifest byte limit.
    depth = 0
    try:
        for count, (kind, _) in enumerate(ijson.basic_parse(stream)):
            if kind in ("start_array", "start_map"):
                depth += 1
            elif kind in ("end_array", "end_map"):
                depth -= 1
            if (
                depth > 64
                or count >= 2_000_000
                or (count % 4096 == 0 and time.monotonic() > deadline)
            ):
                limit()
    except ijson.JSONError:
        fail()
    stream.seek(0)
    return strict_json(stream.read())


def eligible_job(payload):
    return (
        payload.get("kind") == "health-snapshot"
        and payload.get("purpose") == "inspection"
        and payload.get("input_source") == "device"
        and not any(
            payload.get(k)
            for k in ("cli_import", "temporary", "overlay_work", "before_ref")
        )
    )


def select_fabric(payload, manifest, path):
    if not eligible_job(payload) or manifest.get("purpose") != "inspection":
        missing()
    if payload.get("fabric_groups"):
        from .multi_fabric import child

        matches = [
            item["id"]
            for item in manifest["fabric_results"]
            if isinstance(item, dict)
            and item.get("result_path") == path
            and item.get("state") == "succeeded"
        ]
        if len(matches) != 1:
            fail()
        groups = [item for item in payload["fabric_groups"] if item["id"] == matches[0]]
        if len(groups) != 1:
            fail()
        payload = child(payload, groups[0])
    elif manifest.get("fabric_results"):
        fail()
    return payload


def verify_rows(result, payload):
    if (
        not isinstance(result, dict)
        or type(result.get("schema_version")) is not int
        or result["schema_version"] != 1
        or result["phase"] != "before"
    ):
        fail()
    rows = result["checks"]
    hosts = {r["hostname"] for r in payload["rows"]}
    if not isinstance(rows, list) or not rows or len(hosts) != len(payload["rows"]):
        fail()
    if len(hosts) > 1000 or len(rows) > 50000:
        limit()
    for row in rows:
        if (
            not isinstance(row, dict)
            or row["host"] not in hosts
            or row["profile"] not in result["profiles"]
            or row["result"] not in (*STATES, "PLAN_ERROR")
            or any(
                not isinstance(row[k], str) or not 0 < len(row[k]) <= 256
                for k in ("host", "profile", "check_id")
            )
        ):
            fail()
    # HealthResult v1 stores PLAN_ERROR in rows, outside its five count fields.
    if _counts(rows) != result["counts"]:
        fail()
    validate_document(result, kind="HealthResult", allow_unknown_fields=True)
    overall = _overall(rows)
    if any(
        r["profile_result"] == "UNKNOWN" for r in result.get("unexecuted_hosts", [])
    ) and overall in {"PASS", "WARN", "NOT_APPLICABLE"}:
        overall = "UNKNOWN"
    if result["result"] != overall:
        fail()
    if any(safe_cell(h) != h for h in hosts):
        missing()
    return hosts


def devices_for(state, payload, hosts):
    bindings = state["plan"].get("device_registry", {}).get("bindings", {})
    fixed = payload.get("inspection_targets", {})
    fabric = payload.get("shared_fabric_id")
    present = {
        r["hostname"] for r in state["rows"] if fabric in r.get("fabric_ids", [])
    }
    devices = {}
    for h in sorted(hosts):
        device = fixed.get(h)
        if (
            device
            and bindings.get(h) == device
            and h in present
            and safe_cell(device) == device
        ):
            devices[h] = device
    if len(set(devices.values())) != len(devices):
        stale()
    return devices


def _bandwidth_profile(requested):
    refs = [r for r in requested if r["name"] == PROFILE]
    if (
        len(refs) == 1
        and refs[0]["type"] == "builtin"
        and refs[0]["version"] in ("1.11", "1.12", "1.13")
    ):
        return refs[0]
    return None


class Proof:
    """Untrusted paths in a result are compared as strings, never followed."""

    def __init__(self, manifest, entry, result, payload, resolve, deadline):
        self.deadline = deadline
        self.resolve = resolve
        self.files = {f["path"]: f for f in manifest["files"]}
        self.bytes_left = 128 * CHUNK
        self.ready = False
        self.root_source = (entry.get("operation_source") or {}).get("root")
        if (
            len(self.files) != len(manifest["files"])
            or len({f["id"] for f in self.files.values()}) != len(self.files)
            or any(
                any(p in ("", ".", "..") for p in name.split("/"))
                for name in self.files
            )
        ):
            fail()
        base = PurePosixPath(entry["path"]).parent
        self.change = result["change_id"]
        if base.parts[-3:] != (self.change, "health", "before"):
            fail()
        if self.root_source and (
            entry["operation_source"]["change_id"] != self.change
            or entry["operation_source"]["member"] != "health/before/health-result.json"
        ):
            fail()
        if str(base / "current.json") not in self.files:
            return
        pointer = strict_json(self.read(base / "current.json", CHUNK))
        if (
            not isinstance(pointer, dict)
            or type(pointer["schema_version"]) is not int
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", pointer["snapshot_sha256"])
        ):
            fail()
        attempt = pointer["attempt_id"]
        if not re.fullmatch(r"before-[A-Za-z0-9_-]{1,128}", attempt):
            fail()
        self.root = base / "attempts" / attempt
        self.collection = self.change + "-" + attempt
        self.base = pointer["artifact_dir"]
        if (
            pointer["schema_version"] != 1
            or PurePosixPath(self.base).parts[-5:] != self.root.parts[-5:]
            or pointer["snapshot_path"] != self.base + "/snapshot.json"
            or any(
                pointer[k] != result[k]
                for k in ("change_id", "profile_sha256", "phase")
            )
            or pointer["health_result"] != result["result"]
        ):
            fail()
        for name, digest in (
            ("health-result.json", entry["sha256"]),
            ("snapshot.json", pointer["snapshot_sha256"].removeprefix("sha256:")),
        ):
            for path in (self.root / name, base / name):
                if self.files[str(path)]["sha256"] != digest:
                    fail()
            self.read(self.root / name, 64 * CHUNK)
        profile = self.root / "resolved-profiles.yaml"
        if str(profile) not in self.files:
            return
        try:
            doc = load_manifest(self.read(profile, 2 * CHUNK))
        except (ValueError, yaml.YAMLError):
            fail()
        resolved = doc["spec"]["resolved"]
        if (
            doc["metadata"]["change_id"] != self.change
            or resolved["profile_names"] != result["profiles"]
            or resolved["effective_sha256"] != result["profile_sha256"]
            or canonical_sha256(resolved["effective"]) != result["profile_sha256"]
        ):
            fail()
        ref = _bandwidth_profile(doc["spec"]["requested"])
        if ref is None:
            return
        if ref["source_sha256"] != payload["profile_hashes"][PROFILE]:
            fail()
        self.thresholds = resolved["effective"]["spec"]["thresholds"][
            "interface_utilization"
        ]
        self.ready = True

    def read(self, path, maximum):
        entry = self.files[str(path)]
        if type(entry["size"]) is not int or entry["size"] < 0:
            fail()
        self.bytes_left -= entry["size"]
        if (
            self.bytes_left < 0
            or entry["size"] > maximum
            or time.monotonic() > self.deadline
        ):
            limit()
        if source := entry.get("operation_source"):
            if (
                source["root"] != self.root_source
                or source["change_id"] != self.change
                or not str(path).endswith("/" + self.change + "/" + source["member"])
            ):
                fail()
        with opened(self.resolve(entry)) as f:
            raw = f.read(entry["size"] + 1)
            if (
                len(raw) != entry["size"]
                or hashlib.sha256(raw).hexdigest() != entry["sha256"]
            ):
                fail()
        return raw

    def output(self, ev, host, key, command, version):
        require(
            ev["command"] == command
            and ev["parse_status"] == "parsed"
            and ev["parser_version"] == version
            and all(ev[k] == v for k, v in parser_provenance(key).items())
        )
        path = PurePosixPath(ev["file"])
        require(
            re.fullmatch(r"[0-9]+_" + key + r"\.txt", path.name)
            and "/" not in host
            and host not in (".", "..")
        )
        tail = PurePosixPath("raw", host, "commands", path.name)
        if ev["collection_id"] != self.collection or ev[
            "file"
        ] != self.base + "/" + str(tail):
            fail()
        target = self.root / tail
        if str(target) not in self.files:
            raise Incomplete
        if self.files[str(target)]["sha256"] != ev["sha256"]:
            fail()
        lines = self.read(target, 4 * CHUNK).decode().splitlines()
        start, end = ev["output_start_line"], ev["output_end_line"]
        require(
            datetime.fromisoformat(ev["collected_at"]).tzinfo is not None
            and lines[:3]
            == [
                "### COMMAND: " + command,
                "### COLLECTED_AT: " + ev["collected_at"],
                "### STATUS: OK",
            ]
            and type(start) is int
            and type(end) is int
            and 1 < start <= end == len(lines)
            and lines[start - 2].endswith("# " + command)
        )
        return "\n".join(lines[start - 1 : end])

    def evidence(self, row):
        require(self.ready and row["resource"] == "interfaces/utilization")
        counters, status = row["evidence"]
        return (
            counters["collected_at"],
            self.thresholds,
            self.output(
                status, row["host"], "interface_status", "show interface status", "1.28"
            ),
            self.output(
                counters,
                row["host"],
                "interface_counters_table",
                "show interface counters table",
                "1.27",
            ),
        )
