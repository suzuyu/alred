"""Image-only Lab profile validation; no registry lookup or implicit tag selection."""
import re

from .clab_environment import DIGEST, TAG
from .constants import DEFAULT_KIND_CLUSTER_IMAGE, DEFAULT_LINUX_KIND_IMAGE
from .project import fail


def image(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 512 or any(c.isspace() for c in value):
        fail('Image は TAG または sha256 digest を明示してください。', 'PROJECT_LAB_IMAGE')
    if '@' in value:
        repo, marker, suffix = value.partition('@')
        valid = bool(DIGEST.fullmatch(suffix))
    else:
        repo, marker, suffix = value.rpartition(':')
        valid = bool(TAG.fullmatch(suffix))
    parts = repo.split('/')
    if (not marker or not valid or not repo or any(part in {'', '.', '..'} for part in parts)
            or not re.fullmatch(r'[a-z0-9][a-z0-9._:/-]*', repo)
            or ':' in parts[-1]
            or any(':' in part for part in parts[1:])):
        fail('Image の repository と TAG／sha256 digest の形式を確認してください。', 'PROJECT_LAB_IMAGE')
    return value


def defaults(topology):
    kinds = topology.get('topology', {}).get('kinds', {})
    result = {}
    for kind, fallback in [('linux', DEFAULT_LINUX_KIND_IMAGE), ('k8s-kind', DEFAULT_KIND_CLUSTER_IMAGE)]:
        config = kinds.get(kind, {})
        if not isinstance(config, dict):
            fail('Lab kind 設定は mapping にしてください。', 'PROJECT_LAB_IMAGE')
        result[kind] = image(config.get('image', fallback))
    return result


def profile(text, linux_nodes, clusters):
    """Accept only image fields for the new nodes and their kind defaults."""
    from .project import load_text
    if not isinstance(text, str) or len(text.encode()) > 2 * 1024**2:
        fail('Image profile は 2 MiB 以下にしてください。', 'PROJECT_LAB_IMAGE')
    value = load_text(text) if text.strip() else {}
    if not isinstance(value, dict) or set(value) - {'topology'}:
        fail('Image profile は topology.kinds／nodes の image のみ指定できます。', 'PROJECT_LAB_IMAGE')
    topology = value.get('topology', {})
    if not isinstance(topology, dict) or set(topology) - {'kinds', 'nodes'}:
        fail('Image profile に接続・起動設定を含めないでください。', 'PROJECT_LAB_IMAGE')
    result = {}
    for section, allowed in [('kinds', {'linux', 'k8s-kind'}), ('nodes', set(linux_nodes) | set(clusters))]:
        values = topology.get(section, {})
        if not isinstance(values, dict) or set(values) - allowed:
            fail('Image profile は追加する Linux／kind 管理 node だけを指定してください。', 'PROJECT_LAB_IMAGE')
        result[section] = {}
        for name, attributes in values.items():
            if not isinstance(attributes, dict) or set(attributes) != {'image'}:
                fail('Image profile に image 以外の属性を含めないでください。', 'PROJECT_LAB_IMAGE')
            result[section][name] = dict(image=image(attributes['image']))
    return dict(topology=result)


def endpoint_images(layout):
    """Resolve the actual generated Linux and cluster nodes, excluding ext-container members."""
    inherited = defaults({"topology": layout})
    result = {}
    for name, node in layout["nodes"].items():
        kind = node.get("kind")
        if kind in inherited:
            result[name] = dict(kind=kind, image=image(node.get("image", inherited[kind])),
                                individual="image" in node)
    return result
