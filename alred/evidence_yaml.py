"""Bounded structure parsing for untrusted package manifests."""

import yaml


class ManifestLoader(yaml.SafeLoader):
    depth = 0

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent) or self.depth >= 32:
            raise ValueError(
                "Aliases and deeply nested package manifests are not supported"
            )
        self.depth += 1
        try:
            return super().compose_node(parent, index)
        finally:
            self.depth -= 1

    def construct_mapping(self, node, deep=False):
        if not isinstance(node, yaml.MappingNode):
            raise ValueError("Expected mapping")
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in result:
                raise ValueError("Duplicate or non-string key")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def load_manifest(data):
    value = yaml.load(data.decode("utf-8", errors="strict"), Loader=ManifestLoader)
    if not isinstance(value, dict):
        raise ValueError("Expected package manifest mapping")
    return value
