"""Offline sizing and bounded, deterministic lab generation inputs."""

import json

from .constants import DEFAULT_CISCO_N9KV_KIND_ENV
from .project import fail, encoded, MAX_INPUT

BASE = dict(
    cpu=DEFAULT_CISCO_N9KV_KIND_ENV["QEMU_SMP"],
    memory_mib=DEFAULT_CISCO_N9KV_KIND_ENV["QEMU_MEMORY"],
)
PRESETS = {"minimum": BASE, "recommended": dict(cpu=4, memory_mib=8192)}
# Older generations could leave allocation implicit in their input profile.
LEGACY_ENV = {"QEMU_SMP": 4, "QEMU_MEMORY": 6144}
DISK = 8
LINUX = (1, 512, 1)
KIND = (2, 2048, 4)
WORK = 1
KEYS = dict(cpu="QEMU_SMP", memory_mib="QEMU_MEMORY")


def invalid():
    fail(
        "対象機器、CPU・メモリ割当、台数と上限を確認してください。",
        "PROJECT_LAB_PROFILE",
    )


def integer(n, low=0, high=2**31 - 1):
    if type(n) is not int or not low <= n <= high:
        invalid()
    return n


def allocation(value):
    if not isinstance(value, dict) or set(value) - KEYS.keys():
        invalid()
    return {k: integer(v, 1) for k, v in value.items()}


def resources(value):
    from .lab_images import image
    from .project import key

    result = dict(
        n9kv=dict(BASE, disk_gib=DISK),
        linux=dict(zip(("cpu", "memory_mib", "disk_gib"), LINUX)),
        kind=dict(zip(("cpu", "memory_mib", "disk_gib"), KIND)),
        images={},
        roles={},
    )
    if not isinstance(value, dict) or value.keys() - result.keys():
        invalid()
    for name, data in value.items():
        if not isinstance(data, dict):
            invalid()
        if name in ("roles", "images"):
            if len(data) > 128:
                invalid()
            check = image if name == "images" else key
            for label, rule in data.items():
                if not rule:
                    invalid()
                result[name][check(label)] = allocation(rule)
        else:
            if data.keys() - result[name].keys():
                invalid()
            result[name].update({k: integer(n, 1) for k, n in data.items()})
    return result


def read(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='metadata'").fetchone():
        return dict(revision=0, resources=resources({}))
    row = db.execute("SELECT value FROM metadata WHERE key='lab-resources'").fetchone()
    if not row:
        return dict(revision=0, resources=resources({}))
    value = json.loads(row[0])
    return dict(revision=value["revision"], resources=resources(value["resources"]))


def resolve(options, config):
    """Resolve per field. Keep profile inheritance when no sizing was requested."""
    explicit = allocation(options.pop("defaults", {}))
    if "preset" in options:
        preset = options.pop("preset")
        if not isinstance(preset, str) or preset not in PRESETS:
            invalid()
        explicit = {**PRESETS[preset], **explicit}
    base = {}
    if config is not None:
        base = {k: config["n9kv"][k] for k in KEYS}
        if "image" in options:
            from .lab_images import image

            base.update(config["images"].get(image(options.pop("image")), {}))
    return {**base, **explicit}, explicit


def targets(hosts, available=None):
    if (
        not isinstance(hosts, list)
        or not hosts
        or len(hosts) > 100000
        or not all(isinstance(h, str) and 0 < len(h) <= 255 for h in hosts)
        or len(set(hosts)) != len(hosts)
        or (available is not None and set(hosts) - set(available))
    ):
        invalid()
    return sorted(hosts)


def validate(value, available=None):
    if not isinstance(value, dict):
        invalid()
    options = dict(value)
    settings = {}
    if "reproduction" in options:
        from .lab_reproduction import validate as reproduction
        settings["reproduction"] = reproduction(options.pop("reproduction"))
    if "delivery" in options:
        from .lab_delivery import policy
        settings["delivery"] = policy(options.pop("delivery"))
    config = resources(options.pop("resources")) if "resources" in options else None
    defaults, explicit = resolve(options, config)
    hosts = targets(options.pop("hosts", None), available)
    if "n9kv_startup" in options:
        from .lab_startup import validate as validate_startup
        settings["n9kv_startup"] = validate_startup(options.pop("n9kv_startup"), len(hosts))
    overrides = options.pop("overrides", {})
    roles = options.pop("roles", {}) if config else {}
    if (
        options
        or not isinstance(overrides, dict)
        or not isinstance(roles, dict)
        or (overrides.keys() | roles.keys()) - set(hosts)
    ):
        invalid()
    merged = {}
    for host, role in roles.items():
        if not isinstance(role, str):
            invalid()
        rule = {
            k: v for k, v in config["roles"].get(role, {}).items() if k not in explicit
        }
        if rule:
            merged[host] = rule
    for h, row in overrides.items():
        merged.setdefault(h, {}).update(allocation(row))
    result = dict(hosts=hosts, defaults=defaults, overrides=merged, **settings)
    if len(encoded(result).encode()) > MAX_INPUT:
        invalid()
    return result


def apply(layout, design):
    def env(values):
        return {KEYS[k]: v for k, v in values.items()}

    if design["defaults"]:
        layout["kinds"]["cisco_n9kv"].setdefault("env", {}).update(
            env(design["defaults"])
        )
    for h, v in design["overrides"].items():
        if v:
            layout["nodes"][h]["env"] = env({**design["defaults"], **v})


def total(count, defaults, overrides, linux, kind, config=None):
    config = config or resources({})

    def extra(k):
        return linux * config["linux"][k] + kind * config["kind"][k]

    cpu, memory = count * defaults["cpu"], count * defaults["memory_mib"]
    for value in overrides:
        cpu += value.get("cpu", defaults["cpu"]) - defaults["cpu"]
        memory += (
            value.get("memory_mib", defaults["memory_mib"]) - defaults["memory_mib"]
        )
    return dict(
        cpu=cpu + extra("cpu"),
        memory_mib=memory + extra("memory_mib"),
        docker_gib=count * config["n9kv"]["disk_gib"] + extra("disk_gib"),
        execution_gib=WORK,
    )


def cpu_limit(available, ratio):
    return available * int(ratio * 4) // 4


def estimate(value):
    if not isinstance(value, dict):
        invalid()
    options = dict(value)
    linux, kind = (integer(options.pop(k, 0), 0, 100000) for k in ("linux", "kind"))
    limits = options.pop("limits", {})
    ceos = options.pop("ceos", {})
    if not isinstance(ceos,dict) or ceos and ("hosts" not in options or len(ceos)>100000):
        invalid()
    config = resources(options["resources"]) if "resources" in options else None
    if "count" in options:
        count = integer(options.pop("count"), 0, 100000)
        options.pop("resources", None)
        common, explicit = resolve(options, config)
        defaults = {**BASE, **common}
        counts = options.pop("role_counts", {}) if config else {}
        if (
            options
            or not isinstance(counts, dict)
            or sum(integer(n, 0, count) for n in counts.values()) > count
        ):
            invalid()
        overrides = []
        for role, n in counts.items():
            if not isinstance(role, str):
                invalid()
            rule = config["roles"].get(role)
            if rule:
                overrides.extend([{**rule, **explicit}] * n)
    else:
        fixed = validate(options)
        count = len(fixed["hosts"])
        defaults = {**BASE, **fixed["defaults"]}
        overrides = list(fixed["overrides"].values())
    need = total(count, defaults, overrides, linux, kind, config)
    for name, cost in ceos.items():
        if (not isinstance(name,str) or not name or name in fixed["hosts"]
                or not isinstance(cost,dict) or set(cost)!={"cpu","memory_mib","disk_gib"}):
            invalid()
        for k,v in cost.items():
            need["docker_gib" if k=="disk_gib" else k] += integer(v,1)
    if not count + linux + kind:
        need["execution_gib"] = 0
    if not isinstance(limits, dict) or limits.keys() - {
        "cpu",
        "memory_mib",
        "disk_gib",
        "execution_gib",
        "cpu_ratio",
        "other_cpu",
        "reserve_cpu",
        "reserve_memory_mib",
        "reserve_disk_gib",
    }:
        invalid()
    for k, v in limits.items():
        if k == "cpu_ratio" and type(v) is float and v in (1.25, 1.5):
            continue
        integer(v, 1, 64) if k == "cpu_ratio" else integer(v)
    remaining = {}
    for k, amount in dict(
        cpu=need["cpu"],
        memory_mib=need["memory_mib"],
        disk_gib=need["docker_gib"]
        + (0 if "execution_gib" in limits else need["execution_gib"]),
    ).items():
        if k in limits:
            available = limits[k] - limits.get("reserve_" + k, 0)
            if k == "cpu":
                available = cpu_limit(available, limits.get("cpu_ratio", 1))
                amount += limits.get("other_cpu", 0)
            remaining[k] = available - amount
    if "execution_gib" in limits:
        remaining["execution_gib"] = limits["execution_gib"] - need["execution_gib"]

    def below(row):
        return any(row.get(k, defaults[k]) < v for k, v in BASE.items())

    return dict(
        required=need,
        remaining=remaining,
        below_default=(len(overrides) < count and below({}))
        or any(below(v) for v in overrides),
    )


def restrict_fabrics(document, excluded):
    """Drop only known excluded names, leaving unknown references for validation."""
    instances = document.get("fabric_instances", {})
    if isinstance(instances, dict):
        for ident, spec in list(instances.items()):
            if isinstance(spec, dict) and isinstance(spec.get("members"), list):
                if spec["members"] and all(
                    isinstance(m, str) and m in excluded for m in spec["members"]
                ):
                    del instances[ident]
                    continue
                spec["members"] = [
                    m
                    for m in spec["members"]
                    if not isinstance(m, str) or m not in excluded
                ]
    overrides = document.get("host_overrides", {})
    if isinstance(overrides, dict):
        for host in excluded:
            overrides.pop(host, None)
    return document


def from_layout(layout, hosts):
    def values(env):
        if not isinstance(env, dict):
            invalid()
        result = {}
        for k, key in KEYS.items():
            if key in env:
                n = str(env[key])
                if not n.isascii() or not n.isdecimal() or len(n) > 10:
                    invalid()
                result[k] = integer(int(n), 1)
        return result

    defaults = values(LEGACY_ENV)
    defaults.update(
        values(layout.get("kinds", {}).get("cisco_n9kv", {}).get("env", {}))
    )
    overrides = {
        h: values(layout["nodes"][h]["env"])
        for h in hosts
        if layout["nodes"][h].get("env")
    }
    return dict(hosts=sorted(hosts), defaults=defaults, overrides=overrides)
