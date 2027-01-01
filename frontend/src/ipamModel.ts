import { cidrBound, format } from "./LabNetworkInput";

export type Request = (path: string, body?: object) => Promise<any>;
export type Layer = "overlay" | "underlay" | "management" | "other";
export const layers = {
  overlay: "Overlay",
  underlay: "Underlay",
  management: "Management",
  other: "未分類",
};
export type Fact = {
  line?: number;
  ip: string;
  source: string;
  host: string;
  interface?: string;
  mac?: string;
  attachment_count?: number;
  attachments?: {
    host: string;
    vlan: number;
    port: string;
    source: string;
    line: number;
    at: string;
    vpc: number | null;
    members: string[];
    neighbors: { port: string; host: string; remote_port: string }[];
  }[];
  kind: string;
  fabric: string;
  at: string;
  vrf: string;
  origin?: string | null;
  record?: string;
  space?: string;
  protocol?: string;
  device?: string;
  local?: boolean;
  l2vni?: number;
  paths?: {
    local: boolean | null;
    next_hop: string | null;
    candidates: string[];
  }[];
};
export type Host = {
  ip: string;
  status: "used" | "reference" | "unseen" | "edge";
  edge: string;
  evidence: Fact[];
  alerts: string[];
};
export type Segment = {
  cidr: string;
  af: number;
  edges: string[];
  coverage: { area: string; excluded: number };
  stats: {
    target: string;
    used: number;
    reference: number;
    rate: string;
    unseen: string;
  };
  hosts: Host[];
  placements: {
    fabric: string;
    gateway: string;
    origin: string;
    vlan?: number;
    vni?: number;
    interface: string;
  }[];
};
type Hierarchy = Record<number, { lengths: number[]; source: string }>;
export type Member = {
  hierarchy: Hierarchy;
  fabric: string;
  name: string;
  scope: string;
  site: string;
  site_id: string;
  vrf: string;
  vrf_id?: string;
  vni?: number;
  conflict: boolean;
  manage: boolean;
};
export type Space = {
  hierarchy: Hierarchy;
  key: string;
  name: string;
  shared: boolean;
  layer: Layer;
  members: Member[];
  ranges: { kind: string; cidr: string; state?: string }[];
  segments: Segment[];
  unplaced: Fact[];
};
export type Settings = Record<string, Record<string, number[]>>;
export type View = {
  spaces: Space[];
  generation: string;
  user: string;
  settings: Settings;
  targets: Record<string, { name: string; manage: boolean; layer?: Layer }>;
  settings_revision: number;
  candidates: { left: string; right: string; reason: string }[];
  candidates_truncated: boolean;
  can_unmask: boolean;
  notices: string[];
  coverage: { complete: boolean; issues: { message: string }[] };
  lab: boolean;
  lab_ranges: string[];
  generations: {
    id: string;
    incomplete?: boolean;
    at: string;
    fabrics: string[];
    quality: {
      source: string;
      fabric: string;
      host: string;
      device: string;
      at: string;
      status: string;
      count: number;
      unresolved: number;
      freshness: string;
      parser: string;
      sha256: string;
    }[];
  }[];
};
export type Access = {
  view: View;
  base: string;
  scope: string;
  project: string;
  request: Request;
  reload: () => void;
};
export const labels = {
  used: "利用記録",
  reference: "参考のみ",
  unseen: "未観測",
  edge: "対象外",
};
export const roots = [
  "10.0.0.0/8",
  "100.64.0.0/10",
  "172.16.0.0/12",
  "192.168.0.0/16",
];
export const bits = (cidr: string) => Number(cidr.split("/")[1]);
export function within(cidr: string, target: string) {
  const p = cidrBound(cidr),
    c = cidrBound(target);
  return !!p && !!c && p[2] === c[2] && p[0] <= c[0] && p[1] >= c[1];
}
export function prefix(cidr: string, n: number) {
  const [start, , width] = cidrBound(cidr.split("/")[0] + "/" + n)!;
  if (width === 32) return format(Number(start)) + "/" + n;
  const groups = start
    .toString(16)
    .padStart(32, "0")
    .match(/.{4}/g)!
    .map((x) => parseInt(x, 16).toString(16));
  let best = 1,
    index = -1;
  for (let i = 0; i < 8; i++) {
    let j = i;
    while (groups[j] === "0") j++;
    if (j - i > best) {
      best = j - i;
      index = i;
    }
  }
  return (
    (index === -1
      ? groups.join(":")
      : groups.slice(0, index).join(":") +
        "::" +
        groups.slice(index + best).join(":")) +
    "/" +
    n
  );
}
export function hierarchy(
  s: Space,
  af: number,
  personal: Settings,
  member?: Member,
) {
  const field = s.layer + af,
    id = "vrf:" + s.key;
  if (personal[id]?.[field])
    return { lengths: personal[id][field], source: "個人設定" };
  return (member ?? s).hierarchy[af];
}
export function pageHosts(
  s: Segment,
  full: boolean,
  query: string,
  page: number,
) {
  const match = (ip: string) =>
    query.startsWith("=")
      ? ip === query.slice(1).toLowerCase()
      : ip.includes(query.toLowerCase());
  const map = new Map(s.hosts.map((h) => [h.ip, h]));
  function at(ip: string): Host {
    const edge =
      ["ネットワーク", "ブロードキャスト"][s.edges.indexOf(ip)] || "";
    return (
      map.get(ip) ?? {
        ip,
        edge,
        status: edge ? "edge" : "unseen",
        alerts: [],
        evidence: [],
      }
    );
  }
  if (!full || s.af === 6) {
    const records = s.hosts.filter((h) => !h.edge && match(h.ip));
    const count = 256 - s.edges.length;
    const rows = records.slice(page * count, (page + 1) * count);
    if (s.edges.length) {
      rows.unshift(at(s.edges[0]));
      rows.push(at(s.edges[1]));
    }
    return {
      rows,
      pages: Math.ceil(records.length / count),
      range: "",
      total: records.length,
    };
  }
  const [start, end] = cidrBound(s.cidr)!;
  const base = Number(start) + page * 256;
  const rows: Host[] = [];
  for (let n = base; n <= Math.min(base + 255, Number(end)); n++) {
    const ip = format(n);
    if (!match(ip)) continue;
    rows.push(at(ip));
  }
  return {
    rows,
    pages: Math.ceil(Number(end - start + 1n) / 256),
    range: bits(s.cidr) < 24 ? format(base) + "/24" : s.cidr,
    total: rows.length,
  };
}
export const listLengths = (items: number[]) =>
  items.map((n) => "/" + n).join(" → ");
export const stamp = (v?: string) =>
  v
    ? new Date(v)
        .toLocaleString("sv-SE", { timeZone: "Asia/Tokyo" })
        .replace(" ", "T")
    : "未取得";
export const memberLabel = (m: Member) => m.name + "（" + m.site + "）";
export const vniLabel = (m: Member) =>
  m.conflict ? "矛盾" : (m.vni ?? "未取得");
