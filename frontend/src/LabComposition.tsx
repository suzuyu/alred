import { LabRoute, StaticRoutes, invalidRoutes, routeCSV } from "./LabRoute";
import {
  FeatureChoice,
  LibraryEditor,
  FeatureSummary,
  type Library,
  type FeatureOwner,
} from "./LabFeatures";
import React, { useState } from "react";
import { type Node, type Edge, type ReactFlowInstance } from "@xyflow/react";
import { Alert, Button } from "@patternfly/react-core";
import "./lab-composition.css";
import {
  LabDevicePanel,
  useDeviceInfo,
  type NetworkStart,
} from "./LabDevicePanel";
import {
  LabAttachment,
  attachmentCSV,
  plottedServers,
  type Server,
} from "./LabAttachment";
import { headers, linuxForAppend, quoted, workerName, nextWorker } from "./LabEndpoints";
import { LabCompositionCanvas } from "./LabCompositionCanvas";
function fileLink(name: string, content: string) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(
    new Blob([content], { type: "application/octet-stream" }),
  );
  a.download = name;
  a.click();
  window.setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}

function EndpointRow({
  devices,
  append,
  csv,
}: {
  csv: string;
  devices: Device[];
  append: (key: string, header: string, line: string) => void;
}) {
  const [type, setType] = useState("linux"),
    [row, set] = useState<Record<string, string>>({});
  const fields = type === "linux" ? headers.linux : headers.kind;
  const entry = (key: string, label: string, options?: string[]) => {
    const props = {
      value: row[key] || "",
      onChange: (e: React.ChangeEvent<HTMLSelectElement | HTMLInputElement>) =>
        set({ ...row, [key]: e.target.value }),
    };
    return (
      <label key={key}>
        {label}
        {options ? (
          <select {...props}>
            <option value="">選択</option>
            {options.map((v) => (
              <option key={v}>{v}</option>
            ))}
          </select>
        ) : (
          <input {...props} />
        )}
      </label>
    );
  };
  return (
    <div className="composition-fields">
      <label>
        追加の種類
        <select value={type} onChange={(e) => setType(e.target.value)}>
          <option value="linux">Linux</option>
          <option value="control-plane">kind control-plane</option>
          <option value="worker">kind {nextWorker(csv, row.name)}</option>
        </select>
      </label>
      {entry("name", type === "linux" ? "サーバー名" : "クラスタ名")}
      {entry("VLAN_ID", "VLAN ID")}
      {entry("IP_CIDR", "IPv4 / prefix")}
      {entry("IPV6_CIDR", "IPv6 / prefix")}
      <LabRoute linux={type === "linux"} viaLab={row.SET_DEFAULT_ROUTE !== "false"}
        change={(v) => set({ ...row, SET_DEFAULT_ROUTE: String(v) })} />
      <StaticRoutes value={row} update={(v) => set({ ...row, ...v })} ipv4={row.IP_CIDR} ipv6={row.IPV6_CIDR} />
      {[1, 2].map((i) => (
        <React.Fragment key={i}>
          {entry(
            "LEAF" + i,
            "Leaf " + i,
            devices
              .filter((d) => d.hostname && d.management !== "simulation")
              .map((d) => d.hostname),
          )}
          {entry(
            "LEAF" + i + "_IF",
            "Leaf " + i + " ポート",
            Array.from({ length: 64 }, (_, i) => "Ethernet1/" + (i + 1)),
          )}
        </React.Fragment>
      ))}
      <button
        type="button"
        disabled={
          invalidRoutes(row, row.IP_CIDR, row.IPV6_CIDR) ||
          !row.name ||
          !row.VLAN_ID ||
          !row.LEAF1 ||
          !row.LEAF2 ||
          row.LEAF1 === row.LEAF2 ||
          !row.LEAF1_IF ||
          !row.LEAF2_IF ||
          (!row.IP_CIDR && !row.IPV6_CIDR)
        }
        onClick={() => {
          const values: Record<string, string> = {
            SET_DEFAULT_ROUTE: "true",
            ...row,
            ...routeCSV(row),
            cluster: row.name,
            hostname:
              type === "linux"
                ? row.name
                : type === "worker"
                  ? nextWorker(csv, row.name)
                  : type,
          };
          append(
            type === "linux" ? "linux_csv" : "kind_cluster_csv",
            fields.join(","),
            fields.map((f) => quoted(values[f] || "")).join(","),
          );
          set({ name: type === "linux" ? "" : row.name });
          if (type === "control-plane") setType("worker");
        }}
      >
        定義に 1 行追加
      </button>
    </div>
  );
}

type End = { node: string; port: string; confirm_sha256?: string };
export type Cable = FeatureOwner & {
  id: string;
  a: End;
  b: End;
  mode?: string;
};
type Mode = "cable-only" | "l2" | "l3";
type Definition = FeatureOwner & {
  id: string;
  label?: string;
  startswith?: string[];
  role?: string;
  revision?: number;
  functions?: Record<string, string>;
};
export type Device = FeatureOwner & {
  id: string;
  hostname: string;
  copied_from?: string;
  role: string;
  kind: string;
  management: string;
  site?: string;
  fabric?: string;
  config_mode?: string;
  config?: string;
  profile?: { id: string; revision: number };
  functions?: Record<string, string>;
  image?: string;
  os_version?: string;
  disk_gib?: number;
  preset?: string;
  allocation?: { cpu?: number; memory_mib?: number };
};
type Bundle = FeatureOwner & {
  id: string;
  members: string[];
  a: { node: string; number: number };
  b: { node: string; number: number };
  mode: string;
};
import { ClusterOptions, syncNames, type KindOptions } from "./LabKind";
type Spec = Library & {
  kind_options?: KindOptions;
  base: { material_id: string; generation_id: string | null };
  selected: string[];
  nodes: Device[];
  links: Cable[];
  removed_links: string[];
  bundles: Bundle[];
  roles: Definition[];
  profiles: Definition[];
  functions: Definition[];
  endpoints?: Record<string, string>;
};
export type Composition = {
  api_version: string;
  kind: string;
  metadata: { name: string; revision: number };
  spec: Spec;
};
const uid = () => crypto.randomUUID();
const blank = (): End => ({ node: "", port: "" });
const levels = [
  "provider-edge",
  "super-spine",
  "spine",
  "border-gateway",
  "other",
  "network-functions",
  "leaf",
  "server",
];
const fns = ["vtep", "vpc", "evpn-route-reflector", "underlay-route-reflector"];
export function initialComposition(
  source: any,
  hosts: string[],
  baseline: any,
): Composition {
  return {
    api_version: "alred/v1",
    kind: "LabComposition",
    metadata: { name: "ラボ構成", revision: 1 },
    spec: {
      base: {
        material_id: source.package_id,
        generation_id: baseline && "published_generation" in baseline ? baseline.published_generation : baseline?.generation ?? null,
      },
      selected: hosts,
      endpoints: baseline?.endpoint_inputs || {},
      nodes: [],
      links: [],
      bundles: [],
      roles: [],
      profiles: [],
      functions: [],
      removed_links: [],
    },
  };
}

import type { PlanView } from "./LabReview";
import { useCanvasImages, type ImageProps } from "./LabCanvasImages";
type ImageValue = { kind: string; image: string; individual: boolean };
function imageDescription(item: ImageValue | null) {
  return item
    ? item.kind +
        " " +
        item.image +
        (item.individual ? "（個別指定）" : "（継承）")
    : "なし";
}
type Props = ImageProps & {
  projectName:string; lab:string;
  issue?: {
    message: string;
    hosts?: string[];
    vlan?: number;
    port?: string;
    link_id?: string;
  };
  plan?: PlanView;
  estimate: string;
  source: any;
  parameters: string;
  hosts: string[];
  fabric: string;
  baseline: any;
  value: Composition | null;
  change: (value: Composition | null) => void;
  disabled: boolean;
  candidateScope: string;
  send: (input: object, attachments?: boolean | "device") => Promise<any>;
  review: any;
  autoOpen: boolean;
  limits: Record<string, number>;
};

export function LabComposition({
  projectName, lab,
  imageDefaults,
  readImages,
  plan,
  issue,
  estimate,
  candidateScope,
  source,
  parameters,
  hosts,
  fabric,
  baseline,
  value,
  change,
  disabled,
  send,
  review,
  autoOpen,
  limits,
}: Props) {
  const [wide, expand] = useState(false),
    [hideList, collapse] = useState(false),
    [hidePanel, fold] = useState(false);
  const [siteFilter, siteSelect] = useState(""),
    [fabricFilter, fabricSelect] = useState("");
  const [jump, setJump] = useState("");
  const flow = React.useRef<ReactFlowInstance<Node, Edge> | null>(null);
  const [past, undo] = useState<Composition[]>([]),
    [future, redo] = useState<Composition[]>([]);
  const [draft, setDraft] = useState(""),
    [saved, saveId] = useState(""),
    [message, notice] = useState(""),
    [busy, working] = useState(false);
  const [error, setError] = useState(""),
    [selected, pick] = useState(""),
    [filter, search] = useState("");
  const [tool, mode] = useState("select"),
    [a, setA] = useState(blank),
    [b, setB] = useState(blank);
  const [server, setServer] = useState<Server>({ kind: "linux", name: "" });
  const [inspecting, inspect] = useState(false);
  const [networkStart, setNetworkStart] = useState<NetworkStart>();
  const [replacing, replace] = useState("");
  const [showPorts, setShowPorts] = useState(false);
  const [individual, setIndividual] = useState(false);
  const [workers, setWorkers] = useState("1");
  const [control, stage] = useState<{
    existing: number;
    staged: {
      row: Record<string, string>;
      line: string;
      first: End;
      second: End;
    }[];
    row: Record<string, string>;
    csv: string;
    first: End;
    second: End;
    basis: string;
  }>();
  const [linkMode, connection] = useState<Mode>("cable-only"),
    [count, quantity] = useState(1);
  const [role, selectRole] = useState("leaf"),
    [definition, setDefinition] = useState(""),
    [prefix, setPrefix] = useState("");
  const [copyRole, fromRole] = useState(""),
    [copyFn, fromFn] = useState("");
  const [profileName, profile] = useState(""),
    [functionName, feature] = useState("");
  const [positions, move] = useState<Record<string, { x: number; y: number }>>(
    {},
  );
  const [members, tick] = useState<string[]>([]),
    [numA, left] = useState(10),
    [numB, right] = useState(10);
  const [editing, setEditing] = useState<{
    id: string;
    basis: string;
    target: ReturnType<typeof plottedServers>[number];
    left: string;
    right: string;
    rewiring: boolean;
  }>();
  const [focused, setFocus] = useState<string>("");
  const current = value || initialComposition(source, hosts, baseline);
  const spec = current.spec;
  const images = useCanvasImages(
    spec.endpoints,
    baseline,
    imageDefaults,
    readImages,
  );
  const basis = JSON.stringify([current, hosts, parameters]);
  const cluster = tool === "server" && server.kind !== "linux";
  const sharedWorker = !!control && !individual;
  React.useEffect(() => {
    if (editing && editing.basis !== basis) cancelEdit();
    if (control && control.basis !== basis) {
      start("select");
      setError(
        "構成や生成条件が変わったため、kind の仮設定を取り消しました。接続先を再選択してください。",
      );
    }
  }, [basis, control, editing]);
  const opened = React.useRef(false);
  React.useEffect(() => {
    if (autoOpen && !disabled && !opened.current) {
      opened.current = true;
      if (!value) change(current);
    }
  }, [autoOpen, disabled, value]);
  const canvas = React.useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  React.useLayoutEffect(() => {
    if (!canvas.current) return;
    const observer = new ResizeObserver(([entry]) =>
      setWidth(Math.round(entry.contentRect.width)),
    );
    observer.observe(canvas.current);
    return () => observer.disconnect();
  }, [!!value]);
  const roles = Array.from(
    new Set<string>([
      ...(source.role_names ?? []),
      "other",
      ...spec.roles.map((x) => x.id),
    ]),
  );
  const functions = Array.from(
    new Set([...fns, ...spec.functions.map((x) => x.id)]),
  );
  const devices: Device[] = [
    ...source.rows
      .filter((r: any) => hosts.includes(r.hostname))
      .map((r: any) => ({
        id: r.hostname,
        hostname: r.hostname,
        kind: "cisco_n9kv",
        role: r.role,
        site: r.site,
        fabric:
          r.fabric_ids.join(" ") ||
          baseline?.hosts[r.hostname]?.fabrics?.join(" ") ||
          fabric,
        management: "managed",
      })),
    ...spec.nodes,
  ];
  const additions = new Set(spec.nodes.map((n) => n.id));
  const active = spec.nodes.find((n) => n.id === selected);
  const byId = new Map(devices.map((n) => [n.id, n]));
  const cables: Cable[] = [
    ...(source.cables || []).filter(
      (l: Cable) => hosts.includes(l.a.node) && hosts.includes(l.b.node),
    ),
    ...spec.links,
  ];
  const removed = new Set(spec.removed_links);
  const available = cables.filter((l) => !removed.has(l.id));
  const servers = plottedServers(spec.endpoints);
  const offset = control?.existing ?? 0;
  const workerStep = (control?.staged.length ?? 0) + 1;
  const cap = Math.max(0, 1000 - servers.length - (offset ? 0 : 1));
  const requested = Number(workers);
  const validCount =
    Number.isInteger(requested) && requested >= 1 && requested <= cap;
  const planned = validCount ? requested : 0;
  const member = control ? workerName(offset + workerStep) : server.kind;
  const stagedCSV = control
    ? control.csv + control.staged.map((w) => w.line + "\n").join("")
    : "";
  const serverSelected = servers.find((s) => s.id === focused);
  const hostId = new Map(devices.map((d) => [d.hostname, d.id]));
  const draftEndpoints = control
    ? { ...spec.endpoints, kind_cluster_csv: stagedCSV }
    : spec.endpoints;
  const target = editing?.basis === basis ? editing.target : undefined;
  const availableEndpoints =
    target && draftEndpoints
      ? {
          ...draftEndpoints,
          [target.key]: attachmentCSV(draftEndpoints[target.key], target),
        }
      : draftEndpoints;
  const leftId = editing ? editing.left : a.node;
  const rightId = editing ? editing.right : b.node;
  const connecting = tool !== "select" || !!editing;
  const selectingLeaf = editing
    ? editing.rewiring
    : tool === "server" && !sharedWorker;
  const currentServerId =
    editing?.id || (tool === "server" ? "pending:" + member : "");
  const inspectingDevice =
    inspecting && tool === "select" && !editing && !serverSelected
      ? byId.get(selected)
      : undefined;
  const focusedLink = cables.find((l) => l.id === focused);
  const remote =
    inspectingDevice && focusedLink
      ? byId.get(
          focusedLink.a.node === selected
            ? focusedLink.b.node
            : focusedLink.a.node,
        )
      : undefined;
  const documentText = inspectingDevice
    ? JSON.stringify({ ...current, spec: { ...spec, selected: hosts } })
    : "";
  const remoteLookup = useDeviceInfo(
    remote,
    candidateScope,
    documentText,
    parameters,
    send,
  );
  const lookup = useDeviceInfo(
    inspectingDevice,
    candidateScope,
    documentText,
    parameters,
    send,
  );
  const occupied = new Set<string>();
  for (const cable of [...(source.cables || []), ...spec.links] as Cable[]) {
    if (!removed.has(cable.id) && cable.id !== replacing)
      for (const end of [cable.a, cable.b])
        if (end?.node && end.port)
          occupied.add(
            end.node +
              ":" +
              (end.port || "").replace(/^(Et|Eth)1\//i, "Ethernet1/"),
          );
  }
  for (const s of servers)
    for (const side of ["LEAF1", "LEAF2"])
      occupied.add(hostId.get(s.row[side]) + ":" + s.row[side + "_IF"]);
  const firstPort = (id: string) => {
    const d = byId.get(id);
    if (!d || d.config) return "";
    const prefix = d.kind === "arista_ceos" ? "eth" : "Ethernet1/";
    for (let i = 1; i <= 64; i++) {
      const p = prefix + i;
      if (!occupied.has(id + ":" + p) && !source.configured_ports?.[id]?.[p])
        return p;
    }
    return "";
  };
  function start(next: string, from = "", to = "") {
    images.reset();
    inspect(false);
    replace("");
    setNetworkStart(undefined);
    setEditing(undefined);
    stage(undefined);
    setWorkers("1");
    setIndividual(false);
    setFocus("");
    setError("");
    setA({ node: from, port: next === "cable" ? firstPort(from) : "" });
    setB({ node: to, port: next === "cable" ? firstPort(to) : "" });
    quantity(1);
    connection("cable-only");
    mode(next);
    if (next === "server") setServer({ kind: "linux", name: "" });
  }
  function extendCluster(clusterName: string) {
    const nodes = servers.filter((s) => s.row.cluster === clusterName);
    const cp = nodes.find((s) => s.row.hostname === "control-plane")?.row;
    const actual = new Set(nodes.map((s) => s.row.hostname));
    if (
      !cp ||
      nodes.length < 2 ||
      !Array.from({ length: nodes.length - 1 }, (_, i) =>
        workerName(i + 1),
      ).every((n) => actual.has(n))
    ) {
      setError(
        "既存のクラスタの control-plane と worker の連番を確認してください。",
      );
      return;
    }
    const first = { node: hostId.get(cp.LEAF1) || "", port: "" };
    const second = { node: hostId.get(cp.LEAF2) || "", port: "" };
    start("server", first.node, second.node);
    setServer({ name: clusterName, kind: "worker" });
    if (!first.node || !second.node) setIndividual(true);
    stage({
      basis,
      existing: nodes.length - 1,
      staged: [],
      row: cp,
      first,
      second,
      csv: spec.endpoints!.kind_cluster_csv.trimEnd() + "\n",
    });
  }
  function append(
    key: string,
    header: string,
    line: string,
    row?: Record<string, string>,
  ) {
    const original = spec.endpoints?.[key]?.trimEnd() || header;
    const previous = key === "linux_csv" ? linuxForAppend(original) : original;
    if (previous === null || previous.split(/\r?\n/)[0].replaceAll('"', "") !== header) {
      setError("CSV の列順を確認してください。");
      return;
    }
    if (row && cluster && !validCount) return;
    if (row && cluster && server.kind === "control-plane") {
      stage({
        existing: 0,
        staged: [],
        row,
        csv: previous + "\n" + line + "\n",
        first: a,
        second: b,
        basis,
      });
      setServer({ ...server, kind: "worker" });
      if (individual) {
        setA(blank());
        setB(blank());
      }
      return;
    }
    if (row && cluster && (!control || control.basis !== basis)) return;
    if (row && cluster && control && workerStep < planned) {
      stage({
        ...control,
        staged: [...control.staged, { row, line, first: a, second: b }],
      });
      if (individual) {
        setA(blank());
        setB(blank());
      }
      return;
    }
    const csv =
      (row && cluster && control ? stagedCSV : previous + "\n") + line + "\n";
    const endpoints = { ...spec.endpoints, [key]: csv };
    commit({
      endpoints: row ? images.apply(endpoints, server.name) : endpoints,
    });
    if (row && tool === "server") start("select");
  }
  function commit(update: Partial<Spec>) {
    undo([...past.slice(-39), current]);
    redo([]);
    setError("");
    notice("");
    if (update.endpoints && update.endpoints.kind_cluster_csv !== spec.endpoints?.kind_cluster_csv)
      update.kind_options=syncNames(plottedServers(update.endpoints),spec.kind_options,servers);
    change({ ...current, spec: { ...spec, ...update, selected: hosts } });
  }
  function edit(changes: Partial<Device>) {
    commit({
      nodes: spec.nodes.map((n) =>
        n.id === selected ? { ...n, ...changes } : n,
      ),
    });
  }
  function add(copy?: Device, external = false, kind = "cisco_n9kv") {
    const id = uid();
    const device: Device = {
      id,
      kind,
      ...(kind === "arista_ceos" ? { allocation: {}, image: imageDefaults.arista_ceos } : {}),
      hostname: "",
      role: external ? "other" : roles.includes(role) ? role : roles[0],
      management: external ? "simulation" : "managed",
      fabric: external ? undefined : fabric,
      config_mode: "basic",
    };
    if (copy)
      Object.assign(device, {
        copied_from: copy.id,
        kind: copy.kind,
        image: copy.image,
        os_version: copy.os_version,
        disk_gib: copy.disk_gib,
        role: copy.role,
        site: copy.site || undefined,
        fabric: copy.fabric || fabric,
        management: copy.management,
        profile: copy.profile,
        config_mode: copy.config_mode === "templates" ? "templates" : "basic",
        features: copy.features,
        functions: copy.functions,
        preset: copy.preset,
        allocation: copy.allocation,
      });
    if (device.management === "simulation") delete device.fabric;
    commit({ nodes: [...spec.nodes, device] });
    pick(id);
    start("select");
  }
  function removeNode(id: string) {
    const linked = spec.links
      .filter((l) => l.a.node === id || l.b.node === id)
      .map((l) => l.id);
    if (
      linked.length &&
      !window.confirm(
        "関連する追加結線 " + linked.length + " 本も削除しますか？",
      )
    )
      return;
    commit({
      nodes: spec.nodes.filter((n) => n.id !== id),
      links: spec.links.filter((l) => !linked.includes(l.id)),
      bundles: spec.bundles.filter((g) => g.a.node !== id && g.b.node !== id),
    });
    pick("");
  }
  function cancelEdit() {
    setEditing(undefined);
    setFocus("");
    setError("");
  }
  function openEdit(
    id: string,
    item: ReturnType<typeof plottedServers>[number],
  ) {
    if (editing?.id === id) return;
    const left = hostId.get(item.row.LEAF1) || "",
      right = hostId.get(item.row.LEAF2) || "";
    setEditing({
      id,
      target: item,
      basis,
      left: left && right ? left : "",
      right: left && right ? right : "",
      rewiring: !left || !right,
    });
    setFocus(id);
  }
  function applyEdit(
    key: string,
    _header: string,
    line: string,
    row: Record<string, string>,
    share = false,
  ) {
    if (!editing || !target || target.key !== key || !draftEndpoints) return;
    if (control) {
      const first = { node: editing.left, port: "" },
        second = { node: editing.right, port: "" };
      const cp = target.row.hostname === "control-plane";
      if (cp) {
        stage({
          ...control,
          first,
          second,
          row,
          csv: attachmentCSV(control.csv, target, row),
        });
      } else {
        stage({
          ...control,
          staged: control.staged.map((w) =>
            w.row.hostname === row.hostname ? { first, second, row, line } : w,
          ),
        });
      }
      if (
        sharedWorker &&
        (row.LEAF1 !== target.row.LEAF1 ||
          row.LEAF2 !== target.row.LEAF2 ||
          row.VLAN_ID !== target.row.VLAN_ID)
      ) {
        setIndividual(true);
        notice("他のノードの設定を保つため、個別設定に切り替えました。");
        setA(blank());
        setB(blank());
      }
    } else {
      let csv = attachmentCSV(draftEndpoints[key], target, row);
      if (share && target.row.cluster) {
        const members = plottedServers({ [key]: csv }).filter(s => s.row.cluster === target.row.cluster);
        for (const member of members) {
          if (invalidRoutes(row, member.row.IP_CIDR, member.row.IPV6_CIDR)) {
            setError(member.name + " のアドレスと共有する経路を確認してください。");
            return;
          }
          csv = attachmentCSV(csv, member, routeCSV(row));
        }
      }
      commit({
        endpoints: images.apply(
          { ...draftEndpoints, [key]: csv },
          target.row.cluster || target.row.hostname,
        ),
      });
    }
    cancelEdit();
  }
  function focusWire(id: string) {
    fold(false);
    setFocus(id);
    const l = cables.find((v) => v.id === id);
    if (l) {
      if (selected !== l.a.node && selected !== l.b.node) pick(l.a.node);
      inspect(true);
    }
  }
  function choose(id: string) {
    if (disabled || busy || replacing) return;
    setError("");
    if (tool === "server" && !byId.has(id)) {
      if (id === "pending:" + member) {
        if (editing) cancelEdit();
        return;
      }
      const kind = id.slice("pending:".length);
      if (
        control &&
        id.startsWith("pending:") &&
        ((kind === "control-plane" && !offset) ||
          control.staged.some((w) => w.row.hostname === kind))
      ) {
        const pending = plottedServers(draftEndpoints).find(
          (s) => s.row.cluster === server.name && s.row.hostname === kind,
        );
        if (pending) {
          openEdit(id, pending);
          return;
        }
      }
      setError(
        id.startsWith("pending:")
          ? member + " の設定を先に完了してください。"
          : "追加中の設定を確定または取り消してから編集してください。",
      );
      return;
    }
    if (editing && byId.has(id)) {
      if (!editing.rewiring) {
        setError("接続先を変更するには「Leaf を選び直す」を押してください。");
        return;
      }
      if (
        !byId.get(id)?.hostname ||
        byId.get(id)?.management === "simulation"
      ) {
        setError("名前のある管理対象の Leaf を選択してください。");
        return;
      }
      if (id === editing.left) {
        setError("接続先は別の機器を選択してください。");
        return;
      }
      setEditing(
        editing.left
          ? { ...editing, right: id, rewiring: false }
          : { ...editing, left: id },
      );
      return;
    }
    if (tool === "server" && sharedWorker) {
      setError(
        "一括設定では control-plane と同じ Leaf を使います。接続先を変えるには個別設定を選んでください。",
      );
      return;
    }
    setFocus("");
    const clusterMember = servers.find(
      (s) => s.row.cluster && "cluster:" + s.row.cluster === id,
    );
    if (clusterMember) id = clusterMember.id;
    const item = servers.find((s) => s.id === id);
    if (item) {
      if (editing?.id === id) {
        setFocus(id);
        return;
      }
      start("select");
      if (clusterMember) setFocus(id);
      else openEdit(id, item);
      return;
    }
    if (!byId.has(id)) return;
    if (
      tool === "server" &&
      (!byId.get(id)?.hostname || byId.get(id)?.management === "simulation")
    ) {
      setError("名前のある管理対象の Leaf を選択してください。");
      return;
    }
    if (tool !== "select") {
      if (tool === "server" && !control) setNetworkStart(undefined);
      const end = { node: id, port: tool === "cable" ? firstPort(id) : "" };
      if (!a.node || b.node) {
        setA(end);
        setB(blank());
      } else if (a.node !== id) setB(end);
      else setError("接続先は別の機器を選択してください。");
    }
    if (tool === "select") {
      inspect(true);
      fold(false);
      setJump("");
    }
    pick(id);
  }
  function saveLink() {
    function at(end: End, index: number) {
      if (!index) return end;
      return {
        node: end.node,
        port: end.port.replace(/\d+$/, (s) => String(Number(s) + index)),
      };
    }
    const extra = Array.from({ length: count }, (_, i) => ({
      id: uid(),
      a: at(a, i),
      b: at(b, i),
      mode: linkMode,
    }));
    if (
      extra.some((l) =>
        [l.a, l.b].some(
          (t) =>
            Number(t.port.match(/\d+$/)?.[0]) > 64 ||
            !byId.has(t.node) ||
            occupied.has(t.node + ":" + t.port) ||
            ((source.configured_ports?.[t.node]?.[t.port] ||
              (replacing && byId.get(t.node)?.config)) &&
              !t.confirm_sha256),
        ),
      )
    ) {
      setError(
        "ポート番号、使用中の結線、設定済みポートの確認欄を見直してください。",
      );
      return;
    }
    if (replacing) {
      if (
        !spec.links.some(
          (l) =>
            l.id === replacing && l.a.node === a.node && l.b.node === b.node,
        )
      )
        return;
      commit({
        links: spec.links.map((l) => (l.id === replacing ? { ...l, a, b } : l)),
      });
      start("select");
      focusWire(replacing);
      return;
    }
    commit({ links: [...spec.links, ...extra] });
    start("select");
    focusWire(extra[0].id);
  }
  function drop(l: Cable) {
    const bundles = spec.bundles
      .map((g) => ({ ...g, members: g.members.filter((id) => id !== l.id) }))
      .filter((g) => g.members.length);
    if (
      removed.has(l.id) &&
      [l.a, l.b].some((t) =>
        occupied.has(
          t.node + ":" + t.port.replace(/^(?:Et|Eth)1\//i, "Ethernet1/"),
        ),
      )
    ) {
      setError(
        "復元するポートが使用中です。追加した結線やサーバーの接続先を変更してください。",
      );
      return;
    }
    if (l.id.startsWith("base-"))
      commit({
        removed_links: removed.has(l.id)
          ? spec.removed_links.filter((id) => id !== l.id)
          : [...spec.removed_links, l.id],
        bundles,
      });
    else commit({ links: spec.links.filter((x) => x.id !== l.id), bundles });
    tick(members.filter((k) => k !== l.id));
  }
  function aggregate() {
    const links = available.filter((l) => members.includes(l.id));
    if (!links.length) return;
    const pair = links[0];
    if (
      spec.bundles.filter((v) => v.members.some((id) => members.includes(id)))
        .length > 1
    ) {
      setError("複数の集約を同時に変更できません。");
      return;
    }
    const previous = spec.bundles.find((v) =>
      v.members.some((id) => members.includes(id)),
    );
    const g = {
      ...previous,
      id: previous?.id || uid(),
      a: { node: pair.a.node, number: numA },
      b: { node: pair.b.node, number: numB },
      members: links.map((l) => l.id),
      mode: "lacp",
    };
    if (
      links.some(
        (l) =>
          ![pair.a.node, pair.b.node].includes(l.a.node) ||
          ![pair.a.node, pair.b.node].includes(l.b.node),
      )
    ) {
      setError("両端が同じ結線を選択してください。");
      return;
    }
    commit({
      bundles: [
        ...spec.bundles.filter(
          (x) => !x.members.some((id) => members.includes(id)),
        ),
        g,
      ],
    });
    tick([]);
  }
  const [archive, setArchive] = useState<File>(),
    [checksum, setChecksum] = useState<File>(),
    [exported, setExported] = useState<any>();
  const [snapshot, remember] = useState("");
  const unchanged =
    !!saved &&
    snapshot === JSON.stringify(current) &&
    hosts.join() === current.spec.selected.join();
  async function persist(load = false, transfer?: "export" | "import") {
    working(true);
    setError("");
    notice("");
    try {
      const reply = await send(
        transfer === "export"
          ? {
              transfer,
              draft_id: saved,
              expected_revision: current.metadata.revision,
              confirm_disclosure: true,
            }
          : transfer === "import"
            ? {
                transfer,
                archive: await archive!.text(),
                checksum: await checksum!.text(),
              }
            : load
              ? { draft_id: draft.trim() }
              : {
                  document: JSON.stringify({
                    ...current,
                    spec: { ...spec, selected: hosts },
                  }),
                  ...(saved
                    ? {
                        draft_id: saved,
                        expected_revision: current.metadata.revision,
                      }
                    : {}),
                },
      );
      if (transfer === "export") {
        setExported(reply);
        return;
      }
      setExported(undefined);
      setDraft(reply.draft_id);
      saveId(reply.draft_id);
      const doc = reply.document;
      for (const n of doc.spec.nodes || []) {
        n.management ??= "managed";
        n.kind ??= "cisco_n9kv";
        n.hostname ??= "";
        n.role ??= "other";
      }
      const next = {
        ...doc,
        metadata: { ...doc.metadata, draft_id: reply.draft_id },
        spec: {
          ...initialComposition(source, hosts, baseline).spec,
          ...doc.spec,
        },
      };
      remember(JSON.stringify(next));
      change(next);
      pick("");
      tick([]);
      setA(blank());
      setB(blank());
      start("select");
      undo([]);
      redo([]);
      notice(load ? "下書きを再開しました。" : "下書きを保存しました。");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      working(false);
    }
  }
  const name = (id: string) => byId.get(id)?.hostname || "名称未設定";
  const sites = Array.from(
    new Set(devices.map((d) => d.site || "未所属")),
  ).sort();
  const fabricsOf = (d: Device) => (d.fabric?.trim() || "未所属").split(/\s+/);
  const fabrics = Array.from(new Set(devices.flatMap(fabricsOf))).sort();
  const siteValue = sites.includes(siteFilter) ? siteFilter : "";
  const fabricValue = fabrics.includes(fabricFilter) ? fabricFilter : "";
  const matches = (d: Device) =>
    (!siteValue || siteValue === (d.site || "未所属")) &&
    (!fabricValue || fabricsOf(d).includes(fabricValue)) &&
    [
      d.hostname,
      d.site,
      d.fabric,
      d.role,
      d.kind,
      ...Object.keys(d.functions || {}),
    ]
      .join(" ")
      .toLowerCase()
      .includes(filter.trim().toLowerCase());
  const affected = devices.filter((d) => issue?.hosts?.includes(d.hostname));
  const targets = focusedLink
    ? [focusedLink.a.node, focusedLink.b.node]
    : [selected].filter(Boolean);
  const zoom = (ids: string[]) =>
    flow.current?.fitView({
      nodes: ids.length ? ids.map((id) => ({ id })) : undefined,
      padding: 0.25,
      maxZoom: 1.15,
    });
  const reveal = (id: string) => {
    search("");
    siteSelect("");
    fabricSelect("");
    start("select");
    pick(id);
    fold(false);
    inspect(true);
    setJump(id);
    if (
      issue?.link_id &&
      cables.some(
        (l) => l.id === issue.link_id && [l.a.node, l.b.node].includes(id),
      )
    )
      setFocus(issue.link_id);
    canvas.current?.scrollIntoView({ block: "center" });
    requestAnimationFrame(() => zoom([id]));
  };
  const showInfo = !!inspectingDevice && !hidePanel;
  const resources = review?.summary?.resources;
  const bands = Array.from(new Set(devices.map((n) => n.role))).sort((a, b) => {
    const rank = (r: string) =>
      levels.includes(r) ? levels.indexOf(r) : levels.length;
    return rank(a) - rank(b) || a.localeCompare(b);
  });
  const rows = new Map<string, number>();
  const columns = new Map<string, number>();
  for (const d of devices) {
    const k = (d.site || "未所属") + ":" + d.role;
    columns.set(k, (columns.get(k) || 0) + 1);
  }
  let siteOffset = 0;
  const starts = new Map(
    sites.map((site) => {
      const origin = siteOffset;
      siteOffset +=
        Math.max(
          1,
          ...Array.from(columns)
            .filter(([k]) => k.startsWith(site + ":"))
            .map(([, v]) => v),
        ) *
          250 +
        50;
      return [site, origin];
    }),
  );
  const leafPrompt = !leftId
    ? "図または一覧で接続先の Leaf を 1 台クリックしてください。"
    : !rightId
      ? name(leftId) + " とは別の Leaf をもう 1 台クリックしてください。"
      : "図の下でポート・VLAN・IP を確認してください。";
  const leafHint = (d: Device) =>
    selectingLeaf &&
    !rightId &&
    d.id !== leftId &&
    d.role === "leaf" &&
    d.hostname &&
    d.management !== "simulation";

  const nodes: Node[] = devices.map((d) => {
    const site = d.site || "未所属",
      key = site + ":" + d.role,
      x = rows.get(key) || 0;
    rows.set(key, x + 1);
    const y = bands.indexOf(d.role);
    return {
      id: d.id,
      type: "networkSwitch",
      position: positions[d.id] || {
        x: starts.get(site)! + x * 250,
        y: (y < 0 ? 6 : y) * 124,
      },
      data: {
        label: (
          <>
            <b>
              {connecting &&
                (leftId === d.id ? "① " : rightId === d.id ? "② " : "")}
              {additions.has(d.id) ? "＋ " : ""}
              {name(d.id)}
            </b>
            <br />
            {site} · {d.role}
            {lookup.info?.peer === d.id && inspectingDevice && " · vPC 対向"}
            {d.kind === "arista_ceos" ? " · cEOS" : ""}
          </>
        ),
      },
      style: {
        width: 180,
        background:
          "var(--pf-t--global--background--color--primary--default,#fff)",
        color: "inherit",
        border:
          "2px solid " +
          (connecting && (leftId === d.id || rightId === d.id)
            ? "#0066cc"
            : leafHint(d) || (inspectingDevice && lookup.info?.peer === d.id)
              ? "#00867a"
              : !connecting && selected === d.id
                ? "#0066cc"
                : additions.has(d.id)
                  ? "#27915a"
                  : "#8a9db7"),
        boxShadow: affected.includes(d)
          ? "0 0 0 4px #d64323"
          : !connecting &&
              (focusedLink?.a.node === d.id || focusedLink?.b.node === d.id)
            ? "0 0 0 4px #0066cc44"
            : undefined,
        opacity:
          matches(d) ||
          focusedLink?.a.node === d.id ||
          focusedLink?.b.node === d.id
            ? 1
            : 0.35,
      },
    };
  });
  const serverY = Math.max(0, ...nodes.map((n) => n.position.y)) + 156;
  const graphServers = servers.map((s) => ({
    id: s.id,
    label: s.row.cluster ? s.row.hostname : s.name,
    group: s.row.cluster || "",
    pending: false,
    detail: "VLAN " + s.row.VLAN_ID,
    ends: ["LEAF1", "LEAF2"].map((k) => ({
      id: hostId.get(s.row[k]),
      label: s.row[k + "_IF"],
    })),
  }));
  if (tool === "server") {
    const roles = cluster
      ? [
          ...(offset ? [] : ["control-plane"]),
          ...Array.from({ length: planned }, (_, i) =>
            workerName(offset + i + 1),
          ),
        ]
      : ["linux"];
    const prepared = new Map(control?.staged.map((w) => [w.row.hostname, w]));
    for (const kind of roles) {
      const done = kind === "control-plane" ? control : prepared.get(kind);
      const next = member !== kind;
      graphServers.push({
        id: "pending:" + kind,
        pending: true,
        group: cluster ? (offset ? server.name : "pending:kind") : "",
        label: cluster ? kind : server.name || "新規サーバー",
        detail: done
          ? "仮設定済み · クリックで編集"
          : next
            ? "順番待ち"
            : editing
              ? "一時停止"
              : !a.node
                ? "選択中 · Leaf 1 を選択"
                : !b.node
                  ? "選択中 · Leaf 2 を選択"
                  : "選択中 · 図の下で確認",
        ends: (done ? [done.first, done.second] : next ? [] : [a, b]).map(
          (e) => ({ id: e.node, label: "仮線" }),
        ),
      });
    }
  }
  if (editing && target) {
    const preview = graphServers.find((s) => s.id === editing.id);
    if (preview) {
      preview.detail = "編集中";
      if (
        name(leftId) !== target.row.LEAF1 ||
        name(rightId) !== target.row.LEAF2
      ) {
        preview.ends = [leftId, rightId].map((id) => ({ id, label: "仮線" }));
        preview.pending = true;
      }
    }
  }
  const groupSizes = new Map<string, number>();
  for (const node of graphServers)
    if (node.group)
      groupSizes.set(node.group, (groupSizes.get(node.group) || 0) + 1);
  const frames = new Map<
    string,
    { id: string; count: number; columns: number }
  >();
  const slots: number[] = [];
  function place(ends: (typeof graphServers)[number]["ends"], size: number) {
    const coords = ends
      .map((e) => nodes.find((n) => n.id === e.id)?.position.x)
      .filter((x): x is number => x !== undefined);
    let x =
      coords.length === 2 ? (coords[0] + coords[1]) / 2 - (size - 1) * 104 : 0;
    while (slots.some((v) => v > x - 201 && v < x + (size - 1) * 208 + 201))
      x += 208;
    for (let i = 0; i < size; i++) slots.push(x + i * 208);
    return { x, y: serverY };
  }
  for (const s of graphServers) {
    let frame = frames.get(s.group);
    if (s.group && !frame) {
      const total = groupSizes.get(s.group)!;
      const columns = Math.min(4, Math.max(2, total));
      frame = { id: "cluster:" + s.group, count: 0, columns };
      frames.set(s.group, frame);
      const origin = place(s.ends, columns);
      const creating = s.group === "pending:kind";
      nodes.push({
        id: frame.id,
        type: "clusterFrame",
        position: positions[frame.id] || { x: origin.x - 10, y: origin.y - 38 },
        data: {
          label:
            "kind · " + (creating ? server.name || "新規クラスタ" : s.group),
        },
        className: "kind-frame" + (creating ? " pending" : ""),
        style: {
          width: columns * 208 - 8,
          height: 38 + Math.ceil(total / columns) * (showPorts ? 108 : 86),
        },
        draggable: !creating,
        selectable: false,
      });
    }
    const pos = frame
      ? {
          x: 10 + (frame.count % frame.columns) * 208,
          y:
            38 +
            Math.floor(frame.count++ / frame.columns) * (showPorts ? 108 : 86),
        }
      : place(s.ends, 1);
    nodes.push({
      id: s.id,
      ...(frame ? { parentId: frame.id } : {}),
      draggable: !frame && !s.pending,
      position: frame ? pos : positions[s.id] || pos,
      data: {
        label: (
          <>
            <b>{s.label}</b>
            <br />
            {s.detail}
            {showPorts && !s.pending && (
              <div className="server-ports">
                {s.ends
                  .map((e) => e.label?.replace("Ethernet", "Eth"))
                  .join(" / ")}
              </div>
            )}
          </>
        ),
      },
      className:
        "lab-server" +
        (s.pending ? " pending" : "") +
        (s.id === currentServerId || s.id === focused ? " active" : ""),
      style: { width: 180 },
    });
  }
  const locations = new Map(nodes.map((n) => [n.id, n.position]));
  function routeLine(from: string, to: string) {
    const source = locations.get(from)!,
      target = locations.get(to)!;
    if (
      Math.abs(source.y - target.y) < 36 &&
      Math.abs(source.x - target.x) < 300
    ) {
      return {
        source: source.x < target.x ? from : to,
        target: source.x < target.x ? to : from,
        sourceHandle: "right",
        targetHandle: "left",
      };
    }
    return source.y > target.y
      ? { source: to, target: from }
      : { source: from, target: to };
  }
  const candidates: Cable[] = (source.candidates || []).filter(
    (c: Cable) =>
      hosts.includes(c.a.node) &&
      hosts.includes(c.b.node) &&
      !available.some((l) =>
        [l.a, l.b].some(
          (t) =>
            (t.node === c.a.node && t.port === c.a.port) ||
            (t.node === c.b.node && t.port === c.b.port),
        ),
      ),
  );
  const grouped = new Map<string, Cable[]>();
  const edges: Edge[] = [...cables, ...candidates]
    .filter((l) => l.a && l.b && byId.has(l.a.node) && byId.has(l.b.node))
    .map((l) => {
      const candidate = l.id.startsWith("suggest-");
      const id = [l.a.node, l.b.node].sort().join(":");
      const group = grouped.get(id) || [];
      group.push(l);
      grouped.set(id, group);
      const routed = routeLine(l.a.node, l.b.node);
      const ends = routed.source === l.a.node ? [l.a, l.b] : [l.b, l.a];
      const ports = showPorts
        ? Array.from(
            new Set(ends.map((end) => end.port.replace("Ethernet", "Eth"))),
          ).join(" ↔ ")
        : "";
      return {
        id: l.id,
        ...routed,
        label: [
          ports,
          candidate
            ? "候補"
            : removed.has(l.id)
              ? "除外"
              : showPorts || l.id.startsWith("base-")
                ? ""
                : "追加",
        ]
          .filter(Boolean)
          .join(" · "),
        style: {
          stroke:
            focused === l.id
              ? "#0066cc"
              : removed.has(l.id)
                ? "#c62230"
                : l.id.startsWith("base-")
                  ? "#8799b1"
                  : "#27915a",
          strokeDasharray: candidate ? "6 4" : undefined,
          strokeWidth: focused === l.id ? 4 : 2,
        },
      };
    });
  const currentLine = [...cables, ...candidates].find((l) => l.id === focused);
  const lineGroups = new Map<string, Cable[]>();
  for (const group of grouped.values())
    for (const cable of group) lineGroups.set(cable.id, group);
  const parallel = lineGroups.get(focused) || [];
  for (const edge of edges) {
    const group = lineGroups.get(edge.id)!;
    if (group.length > 1) {
      const shown = group.find((l) => l.id === focused) || group[0];
      edge.hidden = shown.id !== edge.id;
      edge.label = [edge.label, group.length + " 本"]
        .filter(Boolean)
        .join(" · ");
    }
  }
  for (const s of graphServers)
    s.ends.forEach((end, i) => {
      if (end.id && byId.has(end.id))
        edges.push({
          id: s.id + ":" + i,
          source: end.id,
          target: s.id,
          type: "straight",
          label: s.pending && !s.group ? end.label : "",
          style: {
            stroke: "#00867a",
            strokeWidth: 2,
            strokeDasharray: s.pending ? "6 4" : undefined,
          },
        });
    });
  if (
    tool === "cable" &&
    locations.has(a.node) &&
    locations.has(b.node) &&
    a.node !== b.node
  )
    edges.push({
      id: "pending:cable",
      ...routeLine(a.node, b.node),
      label: "仮線",
      style: { stroke: "#0066cc", strokeDasharray: "5 4", strokeWidth: 3 },
    });
  function side(label: string, end: End, set: (v: End) => void) {
    const prefix =
      byId.get(end.node)?.kind === "arista_ceos" ? "eth" : "Ethernet1/";
    const manual = byId.get(end.node)?.config;
    const configured = source.configured_ports?.[end.node]?.[end.port];
    return (
      <div className="composition-fields">
        <label>
          {label}
          <select
            aria-label={label}
            value={end.node}
            disabled={!!replacing}
            onChange={(e) => set({ node: e.target.value, port: "" })}
          >
            <option value="">機器を選択</option>
            {devices.map((d) => (
              <option key={d.id} value={d.id}>
                {name(d.id)}
              </option>
            ))}
          </select>
        </label>
        <label>
          {label}ポート
          <select
            aria-label={label + "ポート"}
            value={end.port}
            onChange={(e) => set({ node: end.node, port: e.target.value })}
          >
            <option value="">ポートを選択</option>
            {Array.from({ length: 64 }, (_, i) => prefix + (i + 1)).map((p) => {
              const used = occupied.has(end.node + ":" + p);
              return (
                <option key={p} value={p} disabled={used}>
                  {p}
                  {used
                    ? " 使用中"
                    : source.configured_ports?.[end.node]?.[p]
                      ? " 設定あり"
                      : ""}
                </option>
              );
            })}
          </select>
        </label>
        {manual && end.port && (
          <label>
            <input
              type="checkbox"
              checked={!!end.confirm_sha256}
              onChange={async (e) => {
                if (!e.target.checked) {
                  set({ ...end, confirm_sha256: undefined });
                  return;
                }
                if (!window.crypto?.subtle) {
                  setError(
                    "手動設定の確認には HTTPS または localhost が必要です。",
                  );
                  return;
                }
                const bytes = await window.crypto.subtle.digest(
                  "SHA-256",
                  new TextEncoder().encode(manual),
                );
                set({
                  ...end,
                  confirm_sha256: Array.from(new Uint8Array(bytes), (v) =>
                    v.toString(16).padStart(2, "0"),
                  ).join(""),
                });
              }}
            />
            追加機器の手動設定とポート利用を確認
          </label>
        )}
        {configured && (
          <label>
            <input
              type="checkbox"
              checked={end.confirm_sha256 === configured}
              onChange={(e) =>
                set({
                  ...end,
                  confirm_sha256: e.target.checked ? configured : undefined,
                })
              }
            />
            設定済みポートの利用を確認
          </label>
        )}
      </div>
    );
  }
  // Keep the unfinished worker mounted while a previous member is inspected.
  function attachmentForm(item?: ReturnType<typeof plottedServers>[number]) {
    return (
      <LabAttachment
        key={JSON.stringify([
          candidateScope,
          item ? leftId : a.node,
          item ? rightId : b.node,
          basis,
          member,
          individual,
          item?.id,
        ])}
        editing={item?.row}
        canShare={!!item?.row.cluster && !control}
        imageEditor={
          item && control
            ? null
            : images.editor(
                item ? item.row.cluster || item.row.hostname : server.name,
                item ? !!item.row.cluster : cluster,
              )
        }
        imageBlocked={images.blocked}
        suspended={!item && !!target}
        workers={workers}
        setWorkers={setWorkers}
        cap={cap}
        validCount={validCount}
        member={item?.row.hostname ?? member}
        offset={offset}
        staged={item ? [] : (control?.staged.map((w) => w.row) ?? [])}
        assigned={(item ? plottedServers(availableEndpoints) : servers).map(
          (s) => s.row,
        )}
        individual={individual}
        control={item ? undefined : control?.row}
        initialCapacity={!item && !control ? networkStart?.capacity : undefined}
        requiredVlan={
          item
            ? undefined
            : sharedWorker
              ? control?.row.VLAN_ID
              : !control && networkStart
                ? String(networkStart.vlan)
                : undefined
        }
        setIndividual={(v) => {
          setIndividual(v);
          if (control) {
            setA(v ? blank() : control.first);
            setB(v ? blank() : control.second);
          }
        }}
        back={() => {
          if (!control) return;
          const prev = control.staged.at(-1);
          if (prev) {
            stage({ ...control, staged: control.staged.slice(0, -1) });
            setA(individual ? prev.first : control.first);
            setB(individual ? prev.second : control.second);
            return;
          }
          if (offset) return;
          setA(control.first);
          setB(control.second);
          stage(undefined);
          setServer({ ...server, kind: "control-plane" });
        }}
        parameters={parameters}
        document={JSON.stringify({
          ...current,
          spec: {
            ...spec,
            selected: hosts,
            endpoints: item ? availableEndpoints : draftEndpoints,
          },
        })}
        left={item ? leftId : a.node}
        right={item ? rightId : b.node}
        host={name}
        send={send}
        server={
          item
            ? {
                name: item.row.cluster || item.row.hostname,
                kind: !item.row.cluster
                  ? "linux"
                  : item.row.hostname === "control-plane"
                    ? "control-plane"
                    : "worker",
              }
            : server
        }
        update={setServer}
        append={item ? applyEdit : append}
        taken={
          new Set([
            ...devices.map((d) => d.hostname),
            ...servers.flatMap((s) => [s.name, s.row.cluster].filter(Boolean)),
          ])
        }
      />
    );
  }
  return (
    <fieldset
      disabled={disabled || busy}
      className={"lab-composition" + (wide ? " is-wide" : "")}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          if (editing) cancelEdit();
          else if (tool !== "select") start("select");
          else expand(false);
        }
      }}
    >
      <legend>生成予定図・追加構成</legend>
      {value && (
        <div className="composition-tools lab-view-controls">
          <button type="button" onClick={() => expand(!wide)}>
            {wide ? "全画面を終了" : "全画面編集"}
          </button>
          <button type="button" onClick={() => collapse(!hideList)}>
            {hideList ? "一覧を表示" : "一覧を隠す"}
          </button>
          {inspectingDevice && (
            <button type="button" onClick={() => fold(!hidePanel)}>
              {hidePanel ? "機器情報を表示" : "機器情報を隠す"}
            </button>
          )}
          <button
            type="button"
            disabled={!targets.length}
            onClick={() => zoom(targets)}
          >
            選択にズーム
          </button>
          <button type="button" onClick={() => zoom([])}>
            全体を表示
          </button>
          <small>
            {resources
              ? "検証合計　" +
                resources.cpu +
                " vCPU ／ メモリ " +
                resources.memory_mib / 1024 +
                " GiB ／ ディスク " +
                (resources.docker_gib + resources.execution_gib) +
                " GiB"
              : "構成全体の目安　" + estimate}
          </small>
        </div>
      )}
      {!value ? (
        <Button
          variant="secondary"
          onClick={() => change(baseline?.composition || current)}
        >
          構成を編集
        </Button>
      ) : (
        <>
          <div className="composition-tools">
            <button
              type="button"
              onClick={() => {
                start("select");
                redo([current, ...future]);
                change(past[past.length - 1]);
                undo(past.slice(0, -1));
              }}
              disabled={!past.length}
            >
              元に戻す
            </button>
            <button
              type="button"
              onClick={() => {
                start("select");
                undo([...past, current]);
                change(future[0]);
                redo(future.slice(1));
              }}
              disabled={!future.length}
            >
              やり直す
            </button>
            <button type="button" onClick={() => persist()}>
              下書きを保存
            </button>
            {!baseline?.composition && (
              <button
                type="button"
                onClick={() => {
                  if (window.confirm("編集中の追加構成を外しますか？")) {
                    change(null);
                    undo([]);
                    redo([]);
                    saveId("");
                    pick("");
                  }
                }}
              >
                追加構成を外す
              </button>
            )}
          </div>
        </>
      )}
      <div className="composition-tools">
        <label>
          下書き ID{" "}
          <input
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder="保存時の ID"
          />
        </label>
        <button
          type="button"
          disabled={!draft.trim()}
          onClick={() => persist(true)}
        >
          下書きを再開
        </button>
      </div>
      <details>
        <summary>下書きの移送・同等の CLI</summary>
        <p>
          移送する版を保存し、機器名・アドレス・追加設定の開示範囲を確認してください。親資料は別途取り込みます。
        </p>
        {unchanged && (
          <details>
            <summary>開示する構成を確認</summary>
            <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
              {JSON.stringify(current.spec, null, 2)}
            </pre>
          </details>
        )}
        <button
          type="button"
          disabled={!unchanged}
          onClick={() => {
            if (
              window.confirm(
                "保存済みの機器名・アドレス・設定を受取先に開示できますか？",
              )
            )
              persist(false, "export");
          }}
        >
          開示を確認して移送用ファイルを作成
        </button>
        {unchanged && exported && (
          <div className="composition-tools">
            <button
              type="button"
              onClick={() => fileLink("draft.alred.json", exported.archive)}
            >
              構成アーカイブを取得
            </button>
            <button
              type="button"
              onClick={() =>
                fileLink("draft.alred.json.sha256", exported.checksum + "\n")
              }
            >
              checksum を取得
            </button>
          </div>
        )}
        <div className="composition-fields">
          <label>
            構成アーカイブ
            <input
              type="file"
              onChange={(e) => setArchive(e.target.files?.[0])}
            />
          </label>
          <label>
            確認用 checksum
            <input
              type="file"
              onChange={(e) => setChecksum(e.target.files?.[0])}
            />
          </label>
          <button
            type="button"
            disabled={
              !archive ||
              !checksum ||
              archive.size > 2101248 ||
              checksum.size > 128
            }
            onClick={() => {
              if (
                !value ||
                window.confirm(
                  "編集中の内容を閉じて、新しい下書きとして取り込みますか？",
                )
              )
                persist(true, "import");
            }}
          >
            照合して下書きに取り込む
          </button>
        </div>
        <button
          type="button"
          onClick={() =>
            fileLink(
              "composition.yaml",
              JSON.stringify(
                { ...current, spec: { ...spec, selected: hosts } },
                null,
                2,
              ),
            )
          }
        >
          CLI 用の構成定義を取得
        </button>
        <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
          {[
            "alred project lab-composition save --project-dir PROJECT --lab-id LAB --evidence-import IMPORT --input composition.yaml" +
              (saved
                ? " --draft-id " +
                  saved +
                  " --expected-revision " +
                  current.metadata.revision
                : ""),
            "alred project lab-composition show --project-dir PROJECT --lab-id LAB --draft-id " +
              (saved || "ID"),
            "alred project lab-composition export --project-dir PROJECT --lab-id LAB --draft-id " +
              (saved || "ID") +
              " --expected-revision " +
              current.metadata.revision +
              " --confirm-disclosure --output draft.alred.json",
            "alred project lab-composition import --project-dir PROJECT --lab-id LAB --evidence-import IMPORT --archive draft.alred.json --checksum-file draft.alred.json.sha256",
          ].join("\n")}
        </pre>
      </details>
      {message && (
        <p role="status">
          {message} 版 {current.metadata.revision}
        </p>
      )}
      {error && <Alert variant="danger" isInline title={error} />}
      {value && (
        <>
          <p>
            再現 {hosts.length} 台 ／ 追加 {spec.nodes.length} 台 ／ 結線{" "}
            {available.length} 本 ／ Linux{" "}
            {servers.filter((s) => !s.row.cluster).length} 台 ／ kind{" "}
            {
              new Set(
                servers.flatMap((s) => (s.row.cluster ? [s.row.cluster] : [])),
              ).size
            }{" "}
            クラスタ・{servers.filter((s) => s.row.cluster).length} ノード（各 2
            本）。＋ は追加機器です。配置を動かしても所属は変わりません。
          </p>
          <ClusterOptions rows={servers} value={spec.kind_options} project={projectName} lab={lab} disabled={disabled || !!control} change={kind_options=>commit({kind_options})}/>
          <LibraryEditor
            value={spec}
            shared={source.config_templates || []}
            change={commit}
          />
          <div className="composition-fields">
            <label>
              追加する Role
              <select value={role} onChange={(e) => selectRole(e.target.value)}>
                {roles.map((r) => (
                  <option key={r}>{r}</option>
                ))}
              </select>
            </label>
            <button type="button" onClick={() => add()}>
              ＋ N9Kv を追加
            </button>
            <button type="button" onClick={() => add(undefined, true)}>
              ＋ 外部模擬スイッチ（N9Kv）
            </button>
            <button
              type="button"
              onClick={() => add(undefined, true, "arista_ceos")}
            >
              ＋ cEOS を追加
            </button>
            <button
              type="button"
              disabled={!byId.has(selected)}
              onClick={() => add(byId.get(selected))}
            >
              選択機器を複製
            </button>
            <button
              type="button"
              aria-pressed={tool === "cable"}
              onClick={() => start(tool === "cable" ? "select" : "cable")}
            >
              {tool === "cable" ? "結線を終了" : "＋ 結線を追加"}
            </button>
            <button
              type="button"
              aria-pressed={tool === "server" && !cluster}
              onClick={() =>
                start(tool === "server" && !cluster ? "select" : "server")
              }
            >
              {tool === "server" && !cluster
                ? "サーバー追加を終了"
                : "＋ Linux サーバーを追加"}
            </button>
            <button
              type="button"
              aria-pressed={cluster}
              onClick={() => {
                start(cluster ? "select" : "server");
                if (!cluster) setServer({ kind: "control-plane", name: "" });
              }}
            >
              {cluster ? "kind 追加を終了" : "＋ kind クラスタを追加"}
            </button>
          </div>
          {tool === "select" &&
            !focused &&
            selected &&
            !active &&
            byId.has(selected) && (
              <p>
                再現機器 {name(selected)}{" "}
                を選択中。除外は「生成範囲と規模」で選択を解除します。関連する追加結線は先に削除してください。
              </p>
            )}
          <div className="lab-wire-status" role="status">
            <label>
              <input
                type="checkbox"
                checked={showPorts}
                onChange={(e) => setShowPorts(e.target.checked)}
              />{" "}
              ポート名を表示
            </label>
            {editing && target && (
              <>
                <strong>{target.name} を編集中</strong>
                <span>{leafPrompt}</span>
                <button
                  type="button"
                  onClick={() =>
                    setEditing({
                      ...editing,
                      left: "",
                      right: "",
                      rewiring: true,
                    })
                  }
                >
                  Leaf を選び直す
                </button>
                <button type="button" onClick={cancelEdit}>
                  編集を取り消す（Esc）
                </button>
              </>
            )}
            {tool === "select" ? (
              <>
                {currentLine ? (
                  <>
                    <strong>
                      {name(currentLine.a.node)} {currentLine.a.port} ↔{" "}
                      {name(currentLine.b.node)} {currentLine.b.port}
                    </strong>
                    {parallel.length > 1 && (
                      <label>
                        並列の結線
                        <select
                          value={focused}
                          onChange={(e) => focusWire(e.target.value)}
                        >
                          {parallel.map((l) => (
                            <option value={l.id} key={l.id}>
                              {removed.has(l.id)
                                ? "除外"
                                : l.id.startsWith("suggest-")
                                  ? "候補"
                                  : l.id.startsWith("base-")
                                    ? "既存"
                                    : "追加"}
                              　{l.a.port} ↔ {l.b.port}
                            </option>
                          ))}
                        </select>
                      </label>
                    )}
                    {currentLine.id.startsWith("suggest-") ? (
                      <button
                        type="button"
                        onClick={() => {
                          start("cable");
                          setA(currentLine.a);
                          setB(currentLine.b);
                        }}
                      >
                        この候補を確認
                      </button>
                    ) : (
                      <button
                        type="button"
                        onClick={() =>
                          start("cable", currentLine.a.node, currentLine.b.node)
                        }
                      >
                        並列の結線を追加
                      </button>
                    )}
                  </>
                ) : serverSelected ? (
                  <>
                    <strong>
                      {serverSelected.name} · VLAN {serverSelected.row.VLAN_ID}{" "}
                      ／ {serverSelected.row.LEAF1}{" "}
                      {serverSelected.row.LEAF1_IF} ↔{" "}
                      {serverSelected.row.LEAF2} {serverSelected.row.LEAF2_IF}
                    </strong>
                    <span>
                      {serverSelected.row.IP_CIDR}{" "}
                      {serverSelected.row.IPV6_CIDR} ／ Gateway{" "}
                      {serverSelected.row.DEF_GW} {serverSelected.row.DEF_GW6}
                      {" ／ デフォルトルート "}
                      {serverSelected.row.SET_DEFAULT_ROUTE === "true" ? "仮想ラボ側" : "管理側を維持"}
                    </span>
                    {(serverSelected.row.ROUTES4 || serverSelected.row.ROUTES6) && (
                      <span>静的経路　{serverSelected.row.ROUTES4} {serverSelected.row.ROUTES6}</span>
                    )}
                    {serverSelected.row.cluster && (
                      <button
                        type="button"
                        onClick={() =>
                          extendCluster(serverSelected.row.cluster)
                        }
                      >
                        ＋ worker を追加
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={!!images.problem}
                      onClick={() => {
                        cancelEdit();
                        const { key, index, row } = serverSelected;
                        const discard = row.cluster
                          ? servers
                              .filter((s) => s.row.cluster === row.cluster)
                              .map((s) => s.index)
                          : [index];
                        const lines = spec.endpoints![key].split(/\r?\n/);
                        for (const i of discard.sort((x, y) => y - x))
                          lines.splice(i, 1);
                        commit({
                          endpoints: images.apply(
                            {
                              ...spec.endpoints,
                              [key]: lines.join("\n"),
                            },
                            row.cluster || row.hostname,
                            true,
                          ),
                        });
                        setFocus("");
                      }}
                    >
                      {serverSelected.row.cluster
                        ? "クラスタと結線を削除"
                        : "サーバーと結線を削除"}
                    </button>
                  </>
                ) : (
                  <>
                    {byId.has(selected) && (
                      <button
                        type="button"
                        onClick={() => start("cable", selected)}
                      >
                        {name(selected)} から結線
                      </button>
                    )}
                    <span>
                      Shift＋クリックで結線を開始。線を選ぶと両端のポートを確認できます。
                      {servers.length > 0 &&
                        "Linux サーバーや kind のノードをクリックすると接続設定を編集できます。"}
                    </span>
                  </>
                )}
              </>
            ) : (
              !editing && (
                <>
                  <strong>
                    {cluster
                      ? "kind · " + member + " は選択済みです。"
                      : tool === "server"
                        ? "サーバー接続"
                        : "結線"}
                    　①{" "}
                    {a.node
                      ? name(a.node)
                      : tool === "server"
                        ? "Leaf 1 を選択"
                        : "接続元を選択"}
                    　→　②{" "}
                    {b.node
                      ? name(b.node)
                      : tool === "server"
                        ? "Leaf 2 を選択"
                        : "接続先を選択"}
                  </strong>
                  <span>
                    {tool === "server"
                      ? (sharedWorker
                          ? "一括設定で Leaf を引き継ぎました。"
                          : "") + leafPrompt
                      : b.node
                        ? "図の下で設定を確認してください。"
                        : "図の機器をクリックしてください。"}
                  </span>
                  {tool === "server" && !control && networkStart && (
                    <span>
                      VLAN {networkStart.vlan} を引継ぎ · 接続候補{" "}
                      {networkStart.capacity} 組
                    </span>
                  )}
                  {tool === "server" && a.node && !sharedWorker && (
                    <button
                      type="button"
                      onClick={() => {
                        setNetworkStart(undefined);
                        setA(blank());
                        setB(blank());
                        setError("");
                      }}
                    >
                      Leaf を選び直す
                    </button>
                  )}
                  <button type="button" onClick={() => start("select")}>
                    取消（Esc）
                  </button>
                </>
              )
            )}
          </div>
          {issue && (
            <div role="alert" id="lab-issues" tabIndex={-1}>
              <strong>検証箇所　{issue.message}</strong>
              <div className="composition-tools">
                {affected.length ? (
                  affected.map((d) => (
                    <button
                      type="button"
                      key={d.id}
                      disabled={connecting}
                      onClick={() => reveal(d.id)}
                    >
                      {d.hostname} を確認
                      {issue.vlan
                        ? "（VLAN " + issue.vlan + "）"
                        : issue.port
                          ? "（" + issue.port + "）"
                          : ""}
                    </button>
                  ))
                ) : (
                  <label>
                    対象を特定できません。機器を選択
                    <select
                      value=""
                      disabled={connecting}
                      onChange={(e) => e.target.value && reveal(e.target.value)}
                    >
                      <option value="">機器を選択</option>
                      {devices.map((d) => (
                        <option key={d.id} value={d.id}>
                          {d.hostname}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
                {connecting && "編集中の操作を終了してから確認してください。"}
              </div>
            </div>
          )}
          <div className="composition-tools">
            <label>
              図の Site
              <select
                value={siteValue}
                onChange={(e) => siteSelect(e.target.value)}
              >
                <option value="">すべて</option>
                {sites.map((s) => (
                  <option key={s}>{s}</option>
                ))}
              </select>
            </label>
            <label>
              図の Fabric
              <select
                value={fabricValue}
                onChange={(e) => fabricSelect(e.target.value)}
              >
                <option value="">すべて</option>
                {fabrics.map((f) => (
                  <option key={f}>{f}</option>
                ))}
              </select>
            </label>
            <span>
              表示 {devices.filter(matches).length} / {devices.length}{" "}
              台　範囲外は薄く表示します。
            </span>
            <button
              type="button"
              onClick={() => {
                search("");
                siteSelect("");
                fabricSelect("");
              }}
            >
              絞り込みを解除
            </button>
          </div>
          <div
            className={
              "composition-grid" +
              (showInfo ? " with-info" : "") +
              (hideList ? " no-list" : "")
            }
          >
            <div hidden={hideList}>
              <label>
                機器・Site・Fabric・Role・機能を検索
                <input
                  value={filter}
                  onChange={(e) => search(e.target.value)}
                />
              </label>
              <div className="composition-list">
                {devices.filter(matches).map((n) => (
                  <button
                    type="button"
                    key={n.id}
                    aria-pressed={
                      connecting
                        ? leftId === n.id || rightId === n.id
                        : selected === n.id
                    }
                    onClick={() => choose(n.id)}
                  >
                    {additions.has(n.id) ? "＋ " : ""}
                    {name(n.id)} · {n.role}
                    {n.kind === "arista_ceos" ? " · cEOS 模擬" : ""}
                  </button>
                ))}
              </div>
            </div>
            <div
              ref={canvas}
              className="composition-canvas"
              aria-label="追加構成の生成予定図"
            >
              {nodes.length <= 500 && edges.length <= 1000 ? (
                <LabCompositionCanvas
                  key={width + "-" + nodes.length}
                  onInit={(instance) => {
                    flow.current = instance;
                    if (jump && issue && jump === selected) zoom([jump]);
                  }}
                  nodes={nodes}
                  edges={edges}
                  onPaneClick={() => {
                    if (tool === "select" && !disabled && !busy) {
                      pick("");
                      inspect(false);
                      cancelEdit();
                    }
                  }}
                  onNodeClick={(e, n) => {
                    if (disabled || busy) return;
                    if (e.shiftKey && tool === "select" && byId.has(n.id)) {
                      pick(n.id);
                      start("cable", n.id);
                    } else choose(n.id);
                  }}
                  onNodeContextMenu={(e, n) => {
                    if (
                      !disabled &&
                      !busy &&
                      tool === "select" &&
                      byId.has(n.id)
                    ) {
                      e.preventDefault();
                      choose(n.id);
                    }
                  }}
                  onNodesChange={(changes) => {
                    for (const c of changes)
                      if (c.type === "position" && c.position) {
                        const next = c.position;
                        move((previous) => ({ ...previous, [c.id]: next }));
                      }
                  }}
                  onEdgeClick={(_, edge) => {
                    if (disabled || busy || tool !== "select") return;
                    const hit = servers.find((s) => s.id === edge.target);
                    if (hit) choose(hit.id);
                    else {
                      cancelEdit();
                      focusWire(edge.id);
                    }
                  }}
                />
              ) : (
                <p>一覧から機器を選択してください。</p>
              )}
            </div>
            {inspectingDevice && showInfo && (
              <LabDevicePanel
                remoteLookup={remoteLookup}
                plan={plan}
                initialVlan={jump === selected ? issue?.vlan : undefined}
                key={JSON.stringify([selected, jump, issue?.vlan])}
                device={inspectingDevice}
                added={additions.has(selected)}
                lookup={lookup}
                name={name}
                configured={source.configured_ports?.[selected] ?? {}}
                links={cables.filter(
                  (l) => l.a.node === selected || l.b.node === selected,
                )}
                removed={removed}
                focused={focused}
                focus={focusWire}
                attachments={servers.flatMap((s) =>
                  ["LEAF1", "LEAF2"]
                    .filter((k) => s.row[k] === name(selected))
                    .map((k) => ({
                      id: s.id,
                      name: s.name,
                      port: s.row[k + "_IF"],
                    })),
                )}
                select={choose}
                close={() => {
                  inspect(false);
                  setFocus("");
                  pick("");
                }}
                connect={(port) => {
                  start("cable", selected);
                  setA({ node: selected, port });
                }}
                drop={(l) => {
                  drop(l);
                  setFocus("");
                }}
                parallel={(l) => start("cable", l.a.node, l.b.node)}
                modify={(l) => {
                  start("cable");
                  replace(l.id);
                  setA(l.a);
                  setB(l.b);
                }}
                launch={(choice) => {
                  start("server", selected, choice.peer);
                  setNetworkStart(choice);
                  setServer({ kind: choice.kind, name: "" });
                }}
              />
            )}
          </div>

          {tool === "cable" && (
            <section className="active-editor">
              <h4>
                {replacing ? "追加結線のポート変更" : "結線の設定"}
                {a.node && " — " + name(a.node)}
                {b.node && " ↔ " + name(b.node)}
              </h4>
              <p>
                {replacing
                  ? "両端の変更先を選択してください。結線 ID・方式・集約・割当を維持します。"
                  : "図または一覧で両端を選びます。複数本は選択したポートから順番に割り当てます。"}
              </p>
              {side("接続元", a, setA)}
              {side("接続先", b, setB)}
              <div className="composition-fields">
                {!replacing && (
                  <>
                    <label>
                      接続方式
                      <select
                        value={linkMode}
                        onChange={(e) => connection(e.target.value as Mode)}
                      >
                        <option value="cable-only">結線のみ</option>
                        <option value="l2">L2</option>
                        <option value="l3">L3</option>
                      </select>
                    </label>
                    <label>
                      追加本数
                      <input
                        type="number"
                        min={1}
                        max={64}
                        value={count}
                        onChange={(e) => quantity(Number(e.target.value))}
                      />
                    </label>
                  </>
                )}
                <button
                  type="button"
                  onClick={saveLink}
                  disabled={
                    !a.port ||
                    !b.port ||
                    a.node === b.node ||
                    !Number.isInteger(count) ||
                    count < 1 ||
                    count > 64
                  }
                >
                  {replacing ? "ポート変更を反映" : "結線を確定"}
                </button>
              </div>
            </section>
          )}
          {tool === "server" && attachmentForm()}
          {target && attachmentForm(target)}
          {active && tool === "select" && !focused && (
            <section className="active-editor" aria-label="追加機器の設定">
              <h4>追加機器の設定 — {name(active.id)}</h4>
              <div className="composition-fields">
                <label>
                  追加機器名
                  <input
                    value={active.hostname}
                    placeholder="例 lab-lf05"
                    onChange={(e) => edit({ hostname: e.target.value })}
                  />
                </label>
                <label>
                  機器の Role
                  <select
                    value={active.role}
                    onChange={(e) =>
                      edit({ role: e.target.value, profile: undefined })
                    }
                  >
                    {roles.map((r) => (
                      <option key={r}>{r}</option>
                    ))}
                  </select>
                </label>
                <label>
                  機器の Site
                  <input
                    value={active.site || ""}
                    onChange={(e) =>
                      edit({ site: e.target.value || undefined })
                    }
                  />
                </label>
                {active.management === "managed" ? (
                  <label>
                    所属 Fabric
                    <input
                      value={active.fabric || ""}
                      onChange={(e) =>
                        edit({ fabric: e.target.value || undefined })
                      }
                    />
                  </label>
                ) : (
                  <p>外部模擬専用。機器操作は対象外です。</p>
                )}
                {active.kind === "arista_ceos" ? (
                  <>
                    <p>
                      cEOS の管理用 eth0
                      は結線できません。資源は見積もり用です。
                    </p>
                    <label>
                      cEOS Image
                      <input
                        placeholder="ceos:4.32.1F"
                        value={active.image || ""}
                        onChange={(e) =>
                          edit({ image: e.target.value || undefined })
                        }
                      />
                    </label>
                    <label>
                      EOS 版
                      <input
                        placeholder="4.32.1F"
                        value={active.os_version || ""}
                        onChange={(e) =>
                          edit({ os_version: e.target.value || undefined })
                        }
                      />
                    </label>
                    <label>
                      ディスク GiB
                      <input
                        type="number"
                        min={1}
                        value={active.disk_gib || ""}
                        onChange={(e) =>
                          edit({
                            disk_gib: Number(e.target.value) || undefined,
                          })
                        }
                      />
                    </label>
                  </>
                ) : (
                  <label>
                    リソース
                    <select
                      value={
                        active.preset || (active.allocation ? "custom" : "")
                      }
                      onChange={(e) =>
                        edit(
                          e.target.value === "custom"
                            ? {
                                preset: undefined,
                                allocation: { cpu: 2, memory_mib: 4608 },
                              }
                            : {
                                preset: e.target.value || undefined,
                                allocation: undefined,
                              },
                        )
                      }
                    >
                      <option value="">ラボ設定</option>
                      <option value="minimum">最小 2 vCPU / 4.5 GiB</option>
                      <option value="recommended">推奨 4 vCPU / 8 GiB</option>
                      <option value="custom">手入力</option>
                    </select>
                  </label>
                )}
                {active.allocation && (
                  <>
                    <label>
                      追加 vCPU
                      <input
                        type="number"
                        min={1}
                        value={active.allocation.cpu || ""}
                        onChange={(e) =>
                          edit({
                            allocation: {
                              ...active.allocation!,
                              cpu: Number(e.target.value),
                            },
                          })
                        }
                      />
                    </label>
                    <label>
                      追加メモリ MiB
                      <input
                        type="number"
                        min={1}
                        value={active.allocation.memory_mib || ""}
                        onChange={(e) =>
                          edit({
                            allocation: {
                              ...active.allocation!,
                              memory_mib: Number(e.target.value),
                            },
                          })
                        }
                      />
                    </label>
                  </>
                )}
                <label>
                  初期設定
                  <select
                    value={active.config_mode || "basic"}
                    onChange={(e) =>
                      edit({
                        config_mode: e.target.value,
                        config: undefined,
                        features: undefined,
                        values: undefined,
                        pair: undefined,
                      })
                    }
                  >
                    <option value="basic">基本設定</option>
                    <option value="manual">手動 Config</option>
                    {active.kind !== "arista_ceos" && (
                      <option value="templates">機能テンプレート</option>
                    )}
                  </select>
                </label>
                <button type="button" onClick={() => removeNode(active.id)}>
                  追加機器を削除
                </button>
              </div>
              {active.config_mode === "templates" && (
                <FeatureChoice
                  item={active}
                  library={spec}
                  change={edit}
                  profile={spec.profiles.find(
                    (p) => p.id === active.profile?.id,
                  )}
                />
              )}
              {active.config_mode === "manual" && (
                <label>
                  追加 Config（機器名・管理・認証設定を除く）
                  <textarea
                    rows={6}
                    value={active.config || ""}
                    onChange={(e) => edit({ config: e.target.value })}
                  />
                </label>
              )}
              <details>
                <summary>
                  Role・Function・構成プロファイル（このラボのみ）
                </summary>
                <p>
                  機能は設計上の期待値です。基本設定から各機能の設定は生成されません。
                </p>
                <div className="composition-fields">
                  <label>
                    複製元の Role
                    <select
                      value={copyRole}
                      onChange={(e) => fromRole(e.target.value)}
                    >
                      <option value="">新規</option>
                      {roles
                        .filter((v) => v !== "other")
                        .map((r) => (
                          <option key={r}>{r}</option>
                        ))}
                    </select>
                  </label>
                  <label>
                    新しい Role ID
                    <input
                      value={definition}
                      onChange={(e) => setDefinition(e.target.value)}
                    />
                  </label>
                  <label>
                    機器名の先頭
                    <input
                      value={prefix}
                      onChange={(e) => setPrefix(e.target.value)}
                    />
                  </label>
                  <button
                    type="button"
                    disabled={
                      !prefix || !definition || roles.includes(definition)
                    }
                    onClick={() => {
                      commit({
                        nodes: spec.nodes.map((n) =>
                          n.id === active.id
                            ? { ...n, role: definition, profile: undefined }
                            : n,
                        ),
                        roles: [
                          ...spec.roles,
                          {
                            id: definition,
                            startswith: [prefix],
                            functions:
                              spec.roles.find((r) => r.id === copyRole)
                                ?.functions ||
                              source.role_functions?.[copyRole] ||
                              {},
                          },
                        ],
                      });
                      selectRole(definition);
                      setDefinition("");
                      setPrefix("");
                    }}
                  >
                    Role を登録
                  </button>
                  <label>
                    複製元の Function
                    <select
                      value={copyFn}
                      onChange={(e) => fromFn(e.target.value)}
                    >
                      <option value="">新規</option>
                      {functions.map((f) => (
                        <option key={f}>{f}</option>
                      ))}
                    </select>
                  </label>
                  <label>
                    新しい Function ID
                    <input
                      value={functionName}
                      onChange={(e) => feature(e.target.value)}
                    />
                  </label>
                  <button
                    type="button"
                    disabled={!functionName || functions.includes(functionName)}
                    onClick={() => {
                      commit({
                        functions: [
                          ...spec.functions,
                          {
                            id: functionName,
                            label:
                              spec.functions.find((f) => f.id === copyFn)
                                ?.label ||
                              copyFn ||
                              functionName,
                          },
                        ],
                        nodes: spec.nodes.map((n) =>
                          n.id === active.id && copyFn
                            ? {
                                ...n,
                                functions: {
                                  ...n.functions,
                                  [functionName]:
                                    n.functions?.[copyFn] || "optional",
                                },
                              }
                            : n,
                        ),
                      });
                      feature("");
                    }}
                  >
                    Function を登録
                  </button>
                </div>
                <div className="composition-fields">
                  {functions.map((fn) => (
                    <label key={fn}>
                      {fn}
                      <select
                        value={active.functions?.[fn] || ""}
                        onChange={(e) => {
                          const values = { ...active.functions };
                          if (e.target.value) values[fn] = e.target.value;
                          else delete values[fn];
                          edit({ functions: values, profile: undefined });
                        }}
                      >
                        <option value="">共通定義</option>
                        <option value="required">必須</option>
                        <option value="optional">任意</option>
                        <option value="forbidden">禁止</option>
                      </select>
                    </label>
                  ))}
                </div>
                <div className="composition-fields">
                  <label>
                    構成プロファイル
                    <select
                      value={active.profile?.id || ""}
                      onChange={(e) => {
                        const p = spec.profiles.find(
                          (p) => p.id === e.target.value,
                        );
                        edit({
                          profile: p
                            ? { id: p.id, revision: p.revision! }
                            : undefined,
                          functions: p?.functions,
                        });
                      }}
                    >
                      <option value="">個別指定</option>
                      {spec.profiles
                        .filter((p) => p.role === active.role)
                        .map((p) => (
                          <option key={p.id}>{p.id}</option>
                        ))}
                    </select>
                  </label>
                  <label>
                    別名で保存する ID
                    <input
                      value={profileName}
                      onChange={(e) => profile(e.target.value)}
                    />
                  </label>
                  <button
                    type="button"
                    disabled={
                      !profileName ||
                      spec.profiles.some((p) => p.id === profileName)
                    }
                    onClick={() => {
                      commit({
                        profiles: [
                          ...spec.profiles,
                          {
                            id: profileName,
                            revision: 1,
                            role: active.role,
                            functions: active.functions || {},
                            features: active.features,
                            values: active.values,
                          },
                        ],
                      });
                      profile("");
                    }}
                  >
                    組み合わせを保存
                  </button>
                </div>
              </details>
            </section>
          )}
          {candidates.length > 0 && (
            <details>
              <summary>破線の結線候補（{candidates.length} 本）</summary>
              {candidates.map((c) => (
                <button
                  type="button"
                  key={c.id}
                  onClick={() => {
                    start("cable");
                    setA(c.a);
                    setB(c.b);
                    quantity(1);
                  }}
                >
                  {name(c.a.node)} {c.a.port} ↔ {name(c.b.node)} {c.b.port}{" "}
                  を確認
                </button>
              ))}
            </details>
          )}
          {cables.length > 0 && (
            <details open={!!currentLine}>
              <summary>結線一覧と Port-Channel（{cables.length} 本）</summary>
              <p>既存と追加のメンバーを選択し、両端の番号を指定します。</p>
              {cables.map((l) => (
                <div
                  className="composition-tools"
                  key={l.id}
                  data-current={focused === l.id}
                >
                  <label>
                    <input
                      type="checkbox"
                      disabled={
                        removed.has(l.id) ||
                        [l.a, l.b].some(
                          (t) => byId.get(t.node)?.kind === "arista_ceos",
                        )
                      }
                      checked={members.includes(l.id)}
                      onChange={(e) =>
                        tick(
                          e.target.checked
                            ? [...members, l.id]
                            : members.filter((id) => id !== l.id),
                        )
                      }
                    />
                    {removed.has(l.id)
                      ? "除外"
                      : l.id.startsWith("base-")
                        ? "既存"
                        : "追加"}{" "}
                    {name(l.a.node)} {l.a.port} ↔ {name(l.b.node)} {l.b.port}
                  </label>
                  {!l.id.startsWith("base-") && (
                    <details>
                      <summary>ポートを変更</summary>
                      <p>
                        結線
                        ID・集約・割当は保持します。未使用のポートを選び、再検証してください。
                      </p>
                      {(["a", "b"] as const).map((which) => {
                        const end = l[which],
                          prefix =
                            byId.get(end.node)?.kind === "arista_ceos"
                              ? "eth"
                              : "Ethernet1/";
                        return (
                          <label key={which}>
                            {name(end.node)} の変更先
                            <select
                              value={end.port}
                              onChange={(e) =>
                                commit({
                                  links: spec.links.map((row) =>
                                    row.id === l.id
                                      ? {
                                          ...row,
                                          [which]: {
                                            node: end.node,
                                            port: e.target.value,
                                          },
                                        }
                                      : row,
                                  ),
                                })
                              }
                            >
                              {Array.from(
                                new Set([
                                  end.port,
                                  ...Array.from(
                                    { length: 64 },
                                    (_, i) => prefix + (i + 1),
                                  ),
                                ]),
                              ).map((port) => (
                                <option
                                  key={port}
                                  value={port}
                                  disabled={
                                    port !== end.port &&
                                    (!!source.configured_ports?.[end.node]?.[
                                      port
                                    ] ||
                                      available.some((row) =>
                                        [row.a, row.b].some(
                                          (v) =>
                                            v.node === end.node &&
                                            v.port === port,
                                        ),
                                      ))
                                  }
                                >
                                  {port}
                                </option>
                              ))}
                            </select>
                          </label>
                        );
                      })}
                    </details>
                  )}
                  {!l.id.startsWith("base-") &&
                    l.mode &&
                    l.mode !== "cable-only" && (
                      <FeatureChoice
                        item={l}
                        scope={l.mode === "l2" ? "trunk" : "p2p"}
                        library={spec}
                        change={(update) =>
                          commit({
                            links: spec.links.map((row) =>
                              row.id === l.id ? { ...row, ...update } : row,
                            ),
                          })
                        }
                      />
                    )}
                  <button type="button" onClick={() => drop(l)}>
                    {removed.has(l.id)
                      ? "戻す"
                      : l.id.startsWith("base-")
                        ? "除外"
                        : "削除"}
                  </button>
                </div>
              ))}
              <div className="composition-fields">
                <label>
                  左側 Po 番号
                  <input
                    type="number"
                    min={1}
                    value={numA}
                    onChange={(e) => left(Number(e.target.value))}
                  />
                </label>
                <label>
                  右側 Po 番号
                  <input
                    type="number"
                    min={1}
                    value={numB}
                    onChange={(e) => right(Number(e.target.value))}
                  />
                </label>
                <button
                  type="button"
                  disabled={!members.length}
                  onClick={aggregate}
                >
                  LACP メンバーを指定
                </button>
              </div>
              {spec.bundles.map((g) => (
                <div key={g.id}>
                  {name(g.a.node)} Po{g.a.number} ↔ {name(g.b.node)} Po
                  {g.b.number}（{g.members.length} 本）
                  <button
                    type="button"
                    onClick={() => {
                      tick(g.members);
                      left(g.a.number);
                      right(g.b.number);
                    }}
                  >
                    メンバーを編集
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      commit({
                        bundles: spec.bundles.filter((v) => v.id !== g.id),
                      })
                    }
                  >
                    集約を解除
                  </button>
                  {g.mode === "lacp" && (
                    <FeatureChoice
                      item={g}
                      scope="lacp"
                      library={spec}
                      change={(update) =>
                        commit({
                          bundles: spec.bundles.map((row) =>
                            row.id === g.id ? { ...row, ...update } : row,
                          ),
                        })
                      }
                    />
                  )}
                </div>
              ))}
            </details>
          )}
          {images.summary()}
          <details>
            <summary>Linux・kind の追加設定（手入力・CSV・Image）</summary>
            <p>
              図に反映された Linux と kind の定義を見積もりに含めます。生成前に
              CSV の内容を検証します。
            </p>
            <p>
              両 Leaf の vPC・VLAN・Gateway を検証します。kind
              は同一クラスタ名で control-plane を 1 行、worker を 1
              行以上指定します。worker は 2 台目から worker2、worker3
              と自動採番します。CSV で省いた既存行は削除の候補です。
            </p>
            <EndpointRow
              devices={devices}
              append={append}
              csv={spec.endpoints?.kind_cluster_csv || ""}
            />
            {(["linux_csv", "kind_cluster_csv", "image_profile"] as const).map(
              (k, i) => (
                <label key={k}>
                  {["Linux CSV", "kind CSV", "追加 Image YAML"][i]}
                  <textarea
                    aria-label={["Linux CSV", "kind CSV", "追加 Image YAML"][i]}
                    rows={3}
                    value={spec.endpoints?.[k] || ""}
                    onChange={(e) =>
                      commit({
                        endpoints: { ...spec.endpoints, [k]: e.target.value },
                      })
                    }
                  />
                </label>
              ),
            )}
          </details>
          {review && (
            <section aria-label="追加構成の確認">
              <h4>追加構成を確認しました</h4>
              <p>
                管理 {review.summary.managed.length} 台、模擬専用{" "}
                {review.summary.simulation.length} 台、Linux{" "}
                {review.summary.linux} 台、kind {review.summary.kind_nodes}{" "}
                ノード、結線 {review.summary.link_count} 本
              </p>
              <p>
                合計 {review.summary.resources.cpu} vCPU ／{" "}
                {review.summary.resources.memory_mib / 1024} GiB
              </p>
              {review.summary.image_changes?.length > 0 && (
                <details open>
                  <summary>
                    生成した Image の差分（{review.summary.image_changes.length}{" "}
                    件）
                  </summary>
                  <ul style={{ overflowWrap: "anywhere" }}>
                    {review.summary.image_changes.map(
                      ({
                        name,
                        before,
                        after,
                      }: {
                        name: string;
                        before: ImageValue | null;
                        after: ImageValue | null;
                      }) => (
                        <li key={name}>
                          {name}　{imageDescription(before)} →{" "}
                          {imageDescription(after)}
                        </li>
                      ),
                    )}
                  </ul>
                </details>
              )}
              {review.summary.bundles.map((g: any) => (
                <p key={g.id}>
                  Port-Channel　{g.added} 本追加・合計 {g.total} 本
                </p>
              ))}
              <p>
                Docker {review.summary.resources.docker_gib} GiB ／ 作業領域{" "}
                {review.summary.resources.execution_gib} GiB
              </p>
              {Object.entries(limits).map(([k, limit]) => {
                const used =
                  review.summary.resources[k === "disk_gib" ? "docker_gib" : k];
                return (
                  <p key={k}>
                    {k} 上限 {limit} ／{" "}
                    {used > limit
                      ? "超過 " + (used - limit)
                      : "残り " + (limit - used)}
                  </p>
                );
              })}
              {review.summary.removed_hosts?.length > 0 && (
                <Alert
                  isInline
                  variant="warning"
                  title={
                    "新世代から除外 " + review.summary.removed_hosts.join("、")
                  }
                />
              )}
              <FeatureSummary data={review.summary} />
              {!review.summary.settings && !!review.summary.links.length && (
                <p>
                  追加した {review.summary.links.length}{" "}
                  本の両端の機能設定は自動生成されません。必要に応じて手動
                  Config を確認してください。
                </p>
              )}
            </section>
          )}
        </>
      )}
    </fieldset>
  );
}
