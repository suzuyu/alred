"""Fixed, bounded N9Kv startup schedule for Project lab generations."""

import logging

from .project import fail, load_text

FIELD = "startup-delay"
MAX_MINUTES = 60
MAX_BATCH = 512


def validate(value, count):
    if (
        not isinstance(value, dict)
        or set(value) != {"batch", "minutes"}
        or type(value["batch"]) is not int
        or type(value["minutes"]) is not int
        or not 1 <= value["batch"] <= MAX_BATCH
        or not 1 <= value["minutes"] <= MAX_MINUTES
    ):
        fail(
            "N9Kv の起動台数は 1～512 台、間隔は 1～60 分の整数で指定してください。",
            "PROJECT_LAB_PROFILE",
        )
    if (count - 1) // value["batch"] * value["minutes"] > MAX_MINUTES:
        fail(
            "N9Kv の最終組が 60 分以内に起動を開始するよう、台数を増やすか間隔を短くしてください。",
            "PROJECT_LAB_PROFILE",
        )
    return dict(value)


def schedule(nodes, value):
    """Use the CLI renderer on a clean ordered projection, including additions."""
    from .cli import apply_n9kv_startup_delay
    from .lab_delivery import KIND

    targets = {
        name: {"kind": KIND} for name, node in nodes.items() if node.get("kind") == KIND
    }
    options = validate(value, len(targets))
    apply_n9kv_startup_delay(
        {"topology": {"nodes": targets}},
        f"{options['batch']},{options['minutes'] * 60}",
        logging.getLogger(__name__),
    )
    return {name: row[FIELD] for name, row in targets.items() if FIELD in row}


def verify(root, source, layout):
    nodes = layout["nodes"]
    settings = {}
    if "lab-design.json" in source["files"]:
        settings = load_text((root / "inputs/lab-design.json").read_text())
    expected = (
        schedule(nodes, settings["n9kv_startup"]) if "n9kv_startup" in settings else {}
    )
    actual = {name: node[FIELD] for name, node in nodes.items() if FIELD in node}
    if (
        any(type(seconds) is not int for seconds in actual.values())
        or actual != expected
    ):
        fail(
            "N9Kv の起動時刻が固定した生成条件と一致しません。",
            "PROJECT_LAB_GENERATION",
        )


def max_delay(nodes):
    """Check the verified execution copy again before recording a start request."""
    from .clab_environment import ProbeError
    from .lab_delivery import KIND

    maximum = 0
    for node in nodes.values():
        if FIELD not in node:
            continue
        seconds = node[FIELD]
        if (
            node.get("kind") != KIND
            or type(seconds) is not int
            or not 0 < seconds <= MAX_MINUTES * 60
        ):
            raise ProbeError("N9Kv の起動待ち時間を確認してください。")
        maximum = max(maximum, seconds)
    return maximum
