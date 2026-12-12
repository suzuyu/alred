export function logicalVlans(port: any): number[] | null {
  if (port?.status !== "PARSED") return null;
  return port.mode === "trunk"
    ? port.allowed_vlans
    : port.mode === "access" && port.access_vlan != null
      ? [port.access_vlan]
      : null;
}
export function logicalFilter(
  model: any,
  catalog: any,
  view: string,
  selection: string,
) {
  if (!model || !view.startsWith("logical-") || !selection) return model;
  const l3 = view === "logical-l3";
  const ports = new Set<string>(),
    hosts = new Set<string>();
  Object.entries(catalog).forEach(([host, value]: [string, any]) => {
    (l3 ? value.interfaces : value.ports).forEach((i: any) => {
      if (
        l3 ? i.vrf === selection : logicalVlans(i)?.includes(Number(selection))
      ) {
        hosts.add(host);
        ports.add(host + ":" + i.interface);
      }
    });
  });
  const edges = model.edges.filter(
    (e: any) =>
      ports.has(e.data.source_host + ":" + e.data.source_interface) &&
      ports.has(e.data.target_host + ":" + e.data.target_interface),
  );
  const endpoints = new Set(edges.flatMap((e: any) => [e.source, e.target]));
  const byId = new Map(model.nodes.map((n: any) => [n.id, n]));
  const keep = new Set<string>();
  model.nodes.forEach((n: any) => {
    let ancestor = n;
    while (ancestor) {
      if (ancestor.data.kind === "interface" && !endpoints.has(ancestor.id))
        return;
      ancestor = byId.get(ancestor.parentId);
    }
    if (
      hosts.has(n.data.hostname) &&
      (n.data.kind !== "interface" || endpoints.has(n.id))
    ) {
      keep.add(n.id);
      let parent = n.parentId;
      while (parent && !keep.has(parent)) {
        keep.add(parent);
        parent = (byId.get(parent) as any)?.parentId;
      }
    }
  });
  return {
    ...model,
    nodes: model.nodes.filter((n: any) => keep.has(n.id)),
    edges,
  };
}
