"""Explicit Linux namespace probes over the existing authorized server session.

No topology creation, arbitrary command input, SSH executor or reconnect path.
Bindings are pinned into the approved communication plan by their hashes.
"""

from copy import deepcopy
from ipaddress import ip_address
import json
import re
import time

from .clab_ssh_probe import SSHProbeRunner
from .clab_environment import ProbeError
from .desired_route_communication import ProbeVerificationError, context, validate_plan
from .desired_state import DesiredError, fail
from .schema import canonical_sha256

NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")
MAC = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}")


def validate_bindings(plan, bindings, server_hash):
    validate_plan(plan)
    try:
        if set(bindings) != set(plan["endpoints"]):
            raise ValueError()
        for name, binding in bindings.items():
            if (
                set(binding)
                != {
                    "server_sha256",
                    "container_id",
                    "container_started_at",
                    "namespace",
                    "namespace_inode",
                    "interface",
                    "ifindex",
                    "mac",
                    "addresses",
                    "vlan_id",
                    "gateways",
                }
                or binding["server_sha256"] != server_hash
                or not re.fullmatch(r"[a-f0-9]{64}", binding["container_id"])
                or not isinstance(binding["container_started_at"], str)
                or not binding["container_started_at"]
                or not NAME.fullmatch(binding["namespace"])
                or not NAME.fullmatch(binding["interface"])
                or type(binding["namespace_inode"]) is not int
                or binding["namespace_inode"] <= 0
                or type(binding["ifindex"]) is not int
                or binding["ifindex"] <= 0
                or type(binding["vlan_id"]) is not int
                or not 1 <= binding["vlan_id"] <= 4094
                or not isinstance(binding["gateways"], dict)
                or set(binding["gateways"])
                != {f"ipv{ip_address(a).version}" for a in binding["addresses"]}
                or any(
                    f"ipv{ip_address(a).version}" != af
                    or ip_address(a).is_multicast
                    or ip_address(a).is_unspecified
                    for af, a in binding["gateways"].items()
                )
                or not MAC.fullmatch(binding["mac"])
                or sorted(binding["addresses"])
                != sorted(plan["endpoints"][name]["addresses"])
                or canonical_sha256(binding)
                != plan["endpoints"][name]["binding_sha256"]
            ):
                raise ValueError()
    except (KeyError, TypeError, ValueError):
        fail(
            "通信端点の server・container・namespace・IP の固定情報が一致しません。",
            "DESIRED_INVALID",
        )


class LinuxNamespaceProbe(SSHProbeRunner):
    def __init__(
        self,
        session,
        plan,
        bindings,
        *,
        endpoint="unix:///var/run/docker.sock",
        check=lambda: None,
    ):
        super().__init__(
            session, endpoint=endpoint, check=check, timeout=15, maximum=65536
        )
        # Include the Docker socket in the server binding: another daemon can
        # have the same names and must never inherit this authorization.
        server_hash = canonical_sha256(
            dict(ssh=session.description(), docker_endpoint=endpoint)
        )
        validate_bindings(plan, bindings, server_hash)
        self.plan, self.bindings = deepcopy(plan), deepcopy(bindings)

    def _command(self, argv):
        self.timeout = min(15, self._deadline - time.monotonic())
        if self.timeout <= 0:
            raise TimeoutError("通信端点の確認・試験が timeout しました。")
        response = self._execute(tuple(argv), capture_stderr=True)
        self._check_deadline()
        if response["stderr"].strip():
            fail(
                "通信試験で標準エラーを検出しました。完了とは判定しません。",
                "DESIRED_INCOMPLETE",
            )
        return {k: response[k] for k in ("returncode", "stdout")}

    def _check_deadline(self):
        if time.monotonic() >= self._deadline:
            raise TimeoutError("通信端点の確認・試験が timeout しました。")

    def _start_stage(self):
        self._stage_start = time.monotonic()
        self._deadline = min(self._stage_start + 15, self._overall_deadline)

    def _finish_stage(self):
        self._check_deadline()
        return time.monotonic() - self._stage_start

    def _inspect(self, binding):
        base = ("docker", "--host", self.endpoint)
        state = self._command(
            (*base, "inspect", "--format", "{{json .State}}", binding["container_id"])
        )
        execute = (*base, "exec", binding["container_id"])
        inode = self._command(
            (*execute, "stat", "-Lc", "%i", "/var/run/netns/" + binding["namespace"])
        )
        addresses = self._command(
            (
                *execute,
                "ip",
                "netns",
                "exec",
                binding["namespace"],
                "ip",
                "-j",
                "address",
                "show",
                "dev",
                binding["interface"],
            )
        )
        link = self._command(
            (
                *execute,
                "ip",
                "netns",
                "exec",
                binding["namespace"],
                "ip",
                "-j",
                "-d",
                "link",
                "show",
                "dev",
                binding["interface"],
            )
        )
        try:
            status = json.loads(state["stdout"])
            rows = json.loads(addresses["stdout"])
            links = json.loads(link["stdout"])
            if (
                any(r["returncode"] != 0 for r in (state, inode, addresses, link))
                or status["Running"] is not True
                or status["Paused"] is not False
                or status["Restarting"] is not False
                or status["StartedAt"] != binding["container_started_at"]
                or int(inode["stdout"].strip()) != binding["namespace_inode"]
                or len(rows) != 1
                or len(links) != 1
                or links[0]["ifindex"] != binding["ifindex"]
                or links[0]["linkinfo"]["info_kind"] != "vlan"
                or links[0]["linkinfo"]["info_data"]["id"] != binding["vlan_id"]
            ):
                raise ValueError()
            row = rows[0]
            present = {
                a["local"]
                for a in row["addr_info"]
                if a["family"] in {"inet", "inet6"}
                and not a.get("tentative", False)
                and not a.get("dadfailed", False)
                and not {"tentative", "dadfailed"}.intersection(a.get("flags", []))
            }
            if (
                row["ifindex"] != binding["ifindex"]
                or row["ifname"] != binding["interface"]
                or row["address"].lower() != binding["mac"]
                or "UP" not in row["flags"]
                or "LOWER_UP" not in row["flags"]
                or not set(binding["addresses"]) <= present
            ):
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            fail(
                "通信端点の container・namespace・interface・IP が固定条件と異なります。",
                "DESIRED_STALE",
            )

    def verify_endpoints(self, approved_plan, checkpoint):
        """Read back every approved binding, without sending a probe."""
        if approved_plan != self.plan:
            fail("通信端点と承認済み計画が一致しません。", "DESIRED_STALE")
        bindings = {}
        for name, endpoint in sorted(approved_plan["endpoints"].items()):
            checkpoint()
            binding = self.bindings[name]
            if canonical_sha256(binding) != endpoint["binding_sha256"]:
                fail("固定した通信端点の定義が変更されています。", "DESIRED_STALE")
            self._overall_deadline = time.monotonic() + 15
            self._start_stage()
            try:
                self._inspect(binding)
                self._finish_stage()
            except (TimeoutError, ProbeError):
                fail(f"{name}: 通信端点の実測が完了しませんでした。", "DESIRED_INCOMPLETE")
            bindings[name] = endpoint["binding_sha256"]
        checkpoint()
        return bindings

    def __call__(self, fixed_context):
        phase, probe = fixed_context.get("phase"), fixed_context.get("probe")
        if (
            phase not in self.plan["phases"]
            or probe not in self.plan["phases"][phase]
            or fixed_context != context(self.plan, phase, probe)
        ):
            fail("通信試験の固定 context が一致しません。", "DESIRED_CONFLICT")
        self._overall_deadline = time.monotonic() + 45
        self._start_stage()
        source = self.bindings[probe["source_endpoint"]]
        destination = self.bindings[probe["destination_endpoint"]]
        self._inspect(source)
        self._inspect(destination)
        version = ip_address(probe["source_ip"]).version
        argv = (
            "docker",
            "--host",
            self.endpoint,
            "exec",
            source["container_id"],
            "ip",
            "netns",
            "exec",
            source["namespace"],
            "ping",
            "-n",
            f"-{version}",
            "-c",
            "5",
            "-i",
            "1",
            "-W",
            "2",
            "-I",
            probe["source_ip"],
            probe["destination_ip"],
        )
        route = self._command(
            (
                "docker",
                "--host",
                self.endpoint,
                "exec",
                source["container_id"],
                "ip",
                "netns",
                "exec",
                source["namespace"],
                "ip",
                "-j",
                f"-{version}",
                "route",
                "get",
                probe["destination_ip"],
                "from",
                probe["source_ip"],
            )
        )
        try:
            rows = json.loads(route["stdout"])
            if (
                route["returncode"] != 0
                or len(rows) != 1
                or rows[0]["dev"] != source["interface"]
                or rows[0].get("gateway")
                not in {None, source["gateways"][f"ipv{version}"]}
            ):
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            fail(
                "通信試験の送出 interface・Gateway が固定条件と異なります。",
                "DESIRED_STALE",
            )
        stages = dict(before=self._finish_stage())
        self._start_stage()
        response = self._command(argv)
        # Endpoint recreation during an otherwise successful ping invalidates it.
        try:
            stages["ping"] = self._finish_stage()
            self._start_stage()
            self._inspect(source)
            self._inspect(destination)
            stages["after"] = self._finish_stage()
        except (TimeoutError, DesiredError, ProbeError) as exc:
            raise ProbeVerificationError(fixed_context, response["stdout"], exc) from exc
        return dict(context=deepcopy(fixed_context), stage_seconds=stages, **response)
