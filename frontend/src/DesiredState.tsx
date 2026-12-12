import React, { useCallback, useEffect, useRef, useState } from "react";
import { VlanAssociation, VlanExtension } from "./VlanPolicy";
import { DesiredAuxiliary } from "./DesiredAuxiliary";
import { DesiredDiscard } from "./DesiredDiscard";
import { DesiredPlan } from "./DesiredPlan";
import { DesiredForwarding } from "./DesiredForwarding";
import { yaml } from "./yamlText";
import { AFCell, BGPCell, DesiredAF } from "./DesiredAF";
import {
  Alert,
  Button,
  Checkbox,
  FormGroup,
  FormSelect,
  FormSelectOption,
  Label,
  Tabs,
  Tab,
  TabTitleText,
  TextArea,
  TextInput,
  Title,
} from "@patternfly/react-core";
import {
  OverlayResources,
  resourceSpec,
  resourceError,
  segment,
  Segment,
  Routing,
} from "./OverlayResources";

import { OverlayAllocation, AllocationSelection } from "./ResourceAllocation";

type Request = (path: string, body?: object) => Promise<any>;
function CancelRestoredRoutes({ count, submit }: { count: number; submit: (reason: string) => Promise<void> }) {
  const [reason, setReason] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function cancel() {
    setBusy(true);
    setError("");
    try { await submit(reason); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  return <fieldset disabled={busy}>
    <legend>切り戻したルートリークの希望状態</legend>
    <p>この候補で追加した {count} 件が対象です。希望状態を維持する場合は操作不要です。取消は切り戻し作業の終了後に実行できます。</p>
    <FormGroup label="管理を取り消す理由" fieldId="ds-cancel-routes-reason" isRequired>
      <TextInput id="ds-cancel-routes-reason" value={reason} maxLength={500} onChange={(_, v) => setReason(v)} />
    </FormGroup>
    <Checkbox id="ds-cancel-routes-confirm" isChecked={confirmed}
      label="対象の関係を確認し、希望状態から取り消します" onChange={(_, v) => setConfirmed(v)} />
    {error && <Alert isInline variant="danger" title={error} />}
    <Button variant="danger" isDisabled={busy || !confirmed || !reason.trim()} onClick={() => void cancel()}>
      切り戻した関係の管理を取り消す
    </Button>
  </fieldset>;
}

const names: Record<string, string> = {
  l2vnis: "L2 セグメント",
  l3vnis: "L3VNI・VRF",
  route_leaks: "ルートリーク",
};
const statuses: Record<string, string> = {
  MATCH: "一致",
  DIFFERENT: "差分あり",
  UNKNOWN: "未確認",
  EXTERNAL: "未取込（管理外）",
  PENDING: "適用待ち",
  DRIFT: "実機側の変更",
  DIVERGED: "希望・実機の双方に変更",
};
const show = (v: any) =>
  v == null ? "—" : typeof v === "object" ? JSON.stringify(v) : String(v);
const jst = (v?: string) =>
  v
    ? new Date(v)
        .toLocaleString("sv-SE", { timeZone: "Asia/Tokyo" })
        .replace(" ", "T")
    : "未取得";
function download(text: string, filename: string) {
  const url = URL.createObjectURL(
    new Blob([text], { type: "text/plain;charset=utf-8" }),
  );
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function CandidateValue({ value }: { value: any }) {
  if (!value) return <span>なし</span>;
  const devices = Object.entries(value.targets?.devices || {});
  return (
    <div>
      {value.vni != null && <p>VNI：{value.vni}</p>}
      {value.vrf && <p>VRF：{show(value.vrf?.name || value.vrf)}</p>}
      {value.peer_vrf && (
        <>
          <p>対向 VRF：{value.peer_vrf.name}</p>
          <p>
            {value.address_family} ／ {value.policy?.type} ／ prefix{" "}
            {value.prefixes?.length || 0} 件
          </p>
        </>
      )}
      <p>配置：{devices.length} 台</p>
      {devices.slice(0, 4).map(([host, raw]) => {
        const d = raw as any;
        return (
          <p key={host}>
            {host}
            {!value.peer_vrf && (
              <>：VLAN {show(d.vlan ?? value.default_vlan)}</>
            )}
            {(d.vlan_name || value.vlan_name) &&
              ` / ${d.vlan_name || value.vlan_name}`}
          </p>
        );
      })}
      {devices.length > 4 && <p>ほか {devices.length - 4} 台</p>}
      <details>
        <summary>機器別の全設定を確認</summary>
        <pre
          style={{
            whiteSpace: "pre-wrap",
            overflowWrap: "anywhere",
            maxHeight: 360,
            overflowY: "auto",
          }}
        >
          {JSON.stringify(value, null, 2)}
        </pre>
      </details>
    </div>
  );
}

function ConsistencyWarnings({ warnings = [] }: { warnings?: any[] }) {
  if (!warnings.length) return null;
  const fields: Record<string, string> = {
    vrf: "所属 VRF",
    l3vni: "参照 L3VNI",
    vlan: "VLAN",
    "svi.gateway_mode": "Gateway 方式",
    "svi.ipv4_addresses": "IPv4 Gateway",
    "svi.ipv6_addresses": "IPv6 Gateway",
    "svi.ipv6_link_local": "IPv6 link-local",
    "svi.mtu": "SVI MTU",
    "svi.ipv6_nd_suppress_ra": "IPv6 RA 抑止",
  };
  return (
    <Alert isInline variant="warning" title="配置の整合性を確認してください">
      <p>
        解析できた設定差は機器別に保持して取り込めます。管理状態との一致は正常性の合格を意味しません。修正が必要なら変更候補を作成し、修正後の
        Config で再確認してください。
      </p>
      <details>
        <summary>
          構成上の警告（{warnings.length} 件・先頭 100 件を表示）
        </summary>
        <Table
          columns={["資源", "確認項目", "機器別の値", "確認・対処"]}
          rows={warnings.slice(0, 100).map((w: any) => [
            `${names[w.kind] || w.kind}：${w.key}`,
            <>
              {fields[w.field] || w.field}
              <br />
              <small>{w.code}</small>
            </>,
            <>
              {Object.entries(w.values || {}).map(([h, v]) => (
                <div key={h}>
                  {h}：
                  {v == null
                    ? "未設定"
                    : Array.isArray(v)
                      ? v.join("、")
                      : show(v)}
                </div>
              ))}
            </>,
            w.message,
          ])}
        />
      </details>
    </Alert>
  );
}
function PlacementGroups({ row, field }: { row: any; field: "vrf" | "vlan" }) {
  if (row.placement_summary) {
    const summary = row.placement_summary.fields[field];
    return (
      <span>
        {summary?.values.join(" / ")}
        {summary?.total > 3 ? ` ほか ${summary.total - 3} パターン` : ""}
      </span>
    );
  }
  const groups = new Map<string, string[]>();
  for (const p of row.placements) {
    const value = p.desired || p.observed;
    const label =
      value?.[field] != null
        ? field === "vlan"
          ? `VLAN ${value[field]}`
          : String(value[field])
        : !value || p.status === "UNKNOWN"
          ? field === "vrf"
            ? "VRF 未確認"
            : "VLAN 未確認"
          : field === "vrf"
            ? value.svi
              ? "VRF 未確認"
              : "SVI なし（L2 のみ）"
            : value.mode === "new_l3vni"
              ? "VLAN 不要（new L3VNI）"
              : "VLAN 未確認";
    groups.set(label, [...(groups.get(label) || []), p.hostname]);
  }
  return (
    <div className="desired-cell-groups">
      {[...groups].map(([label, hosts]) => (
        <details key={label}>
          <summary>
            {label} <small>（{hosts.length} 台）</small>
          </summary>
          <ul>
            {hosts.map((h) => (
              <li key={h}>{h}</li>
            ))}
          </ul>
        </details>
      ))}
    </div>
  );
}
function AddressCell({ row, af }: { row: any; af: "ipv4" | "ipv6" }) {
  const label = af === "ipv4" ? "IPv4" : "IPv6";
  const subnets: string[] = row.subnets?.[af] || [];
  type Group = { value: string; targets: string[] };
  function groups(side: "desired" | "observed", local: boolean): Group[] {
    const grouped = new Map<string, string[]>();
    for (const p of row.placements) {
      const value = p[side];
      let text: string;
      if (!value) text = side === "observed" ? "観測未取得" : "希望配置なし";
      else if (side === "observed" && p.status === "UNKNOWN")
        text = "観測未確認";
      else if (!value.svi) text = "SVI なし";
      else if (local)
        text =
          value.svi.ipv6_link_local ||
          (side === "observed"
            ? "明示設定なし（自動生成値は未確認）"
            : "未指定");
      else {
        const addresses = [
          ...new Set<string>(value.svi[`${af}_addresses`] || []),
        ].sort();
        text = addresses.length
          ? addresses.join(" / ")
          : side === "observed"
            ? "Config に明示設定なし"
            : "未指定";
      }
      grouped.set(text, [
        ...(grouped.get(text) || []),
        `${p.hostname}${value?.vlan != null ? ` / VLAN ${value.vlan}` : ""}`,
      ]);
    }
    return [...grouped]
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([value, targets]) => ({ value, targets: targets.sort() }));
  }
  function field(local: boolean) {
    const title = local ? "link-local（Config）" : "Gateway";
    const desired = groups("desired", local),
      observed = groups("observed", local);
    const same = JSON.stringify(desired) === JSON.stringify(observed);
    const sides = same
      ? [{ label: "希望・観測", values: desired }]
      : [
          { label: "希望", values: desired },
          { label: "観測", values: observed },
        ];
    return (
      <div className="desired-cell-groups" aria-label={`${label} ${title}`}>
        {sides.map((side) => (
          <div key={side.label}>
            <strong>
              {title}（{side.label}）
            </strong>
            {side.values.length > 1 && (
              <p>複数の設定値あり（設定値・取得状況が異なります）</p>
            )}
            {side.values.map((g) =>
              side.values.length === 1 ? (
                <div key={g.value}>{g.value}</div>
              ) : (
                <details key={g.value}>
                  <summary>
                    {g.value}（対象 {g.targets.length} 台）
                  </summary>
                  <ul>
                    {g.targets.map((target) => (
                      <li key={target}>{target}</li>
                    ))}
                  </ul>
                </details>
              ),
            )}
          </div>
        ))}
      </div>
    );
  }
  return (
    <div className="desired-cell-groups">
      {subnets.length ? (
        subnets.map((s) => <div key={s}>{s}</div>)
      ) : (
        <div>サブネットなし／未確認</div>
      )}
      <details>
        <summary>{label} アドレス詳細</summary>
        {field(false)}
        {af === "ipv6" && field(true)}
      </details>
    </div>
  );
}
function ResourceStatus({ status }: { status: string }) {
  return (
    <Label
      color={
        status === "MATCH"
          ? "green"
          : status === "UNKNOWN" || status === "DIFFERENT"
            ? "orange"
            : "grey"
      }
    >
      {statuses[status] || status}
    </Label>
  );
}
function Table({
  columns,
  rows,
  selectionHeader,
}: {
  columns: string[];
  rows: React.ReactNode[][];
  selectionHeader?: React.ReactNode;
}) {
  return (
    <div
      className="alred-table-scroll desired-table-scroll"
      role="region"
      tabIndex={0}
      aria-label="資源の表（横にスクロールできます）"
    >
      <table
        className={`alred-data-table desired-table${columns.at(-1) === "操作" ? " desired-resource-table" : ""}`}
        style={{ minWidth: columns.length > 6 ? 1440 : 640 }}
      >
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c} scope="col">
                {c}
                {c === "取込選択" && selectionHeader}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i}>
              {row.map((c, j) => (
                <td
                  key={j}
                  style={{
                    padding: 10,
                    verticalAlign: "top",
                    overflowWrap: "anywhere",
                  }}
                  data-label={columns[j]}
                >
                  {c}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Bounded server-side pages; no filtered subset is exported as a full State. */
export function DesiredState({
  project,
  scope,
  request,
}: {
  project: string;
  scope: string;
  request: Request;
}) {
  const [extensionAllocation, setExtensionAllocation] = useState<any>(null);
  const [afDetail, setAFDetail] = useState<any>(null);
  const [showBGP, setShowBGP] = useState(false);
  const [fabrics, setFabrics] = useState<any[]>([]),
    [fabric, setFabric] = useState("");
  const [kind, setKind] = useState("l2vnis"),
    [query, setQuery] = useState(""),
    [vrf, setVrf] = useState(""),
    [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0),
    [limit, setLimit] = useState(25),
    [descending, setDescending] = useState(false);
  const [data, setData] = useState<any>(null),
    [detail, setDetail] = useState<any>(null),
    [error, setError] = useState("");
  const [busy, setBusy] = useState(false),
    [refresh, setRefresh] = useState(0),
    [candidate, setCandidate] = useState<any>(null);
  const [yamlText, setYaml] = useState(""),
    [exported, setExported] = useState(""),
    [reason, setReason] = useState(""),
    [confirmed, setConfirmed] = useState(false);
  const [editorError, setEditorError] = useState("");
  const editorFeedback = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (editorError) {
      editorFeedback.current?.scrollIntoView({ block: "center" });
      editorFeedback.current?.focus({ preventScroll: true });
    }
  }, [editorError]);
  const [saved, setSaved] = useState<any[]>([]);
  const [includeDiscarded, setIncludeDiscarded] = useState(false);
  const [discardNotice, setDiscardNotice] = useState("");
  useEffect(() => {
    setDiscardNotice("");
    setIncludeDiscarded(false);
  }, [project, scope, fabric]);
  const [configReview, setConfigReview] = useState<any>(null);
  const [configError, setConfigError] = useState("");
  const configFeedback = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (configError) {
      configFeedback.current?.scrollIntoView({ block: "center" });
      configFeedback.current?.focus({ preventScroll: true });
    }
  }, [configError]);
  const [placementMode, setPlacementMode] = useState(""),
    [placementHosts, setPlacementHosts] = useState<string[]>([]);
  const [placementVlan, setPlacementVlan] = useState(0);
  const [extensionPool, setExtensionPool] = useState("");
  const [extensionPools, setExtensionPools] = useState<any[]>([]);
  const [selectedImports, setSelectedImports] = useState<Record<string, any>>(
    {},
  );
  const [selectionNotice, setSelectionNotice] = useState("");
  const [excludedImports, setExcludedImports] = useState<any[]>([]);
  const selectionBasis = useRef<{
    source_hash: string;
    revision: number;
  } | null>(null);
  const selectionVersion = useRef(0);
  const [adoptionState, setAdoptionState] = useState<{
    source: "bulk" | "single";
    pending: boolean;
    error?: string;
  } | null>(null);
  const candidatePanel = useRef<HTMLElement>(null);
  const adoptionFeedbackPanel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (candidate) {
      candidatePanel.current?.scrollIntoView({ block: "start" });
      candidatePanel.current?.focus({ preventScroll: true });
    }
  }, [candidate]);
  useEffect(() => {
    if (adoptionState?.error) {
      adoptionFeedbackPanel.current?.scrollIntoView({ block: "center" });
      adoptionFeedbackPanel.current?.focus({ preventScroll: true });
    }
  }, [adoptionState]);
  function clearSelection() {
    setAdoptionState(null);
    setSelectedImports({});
    selectionBasis.current = null;
    setSelectionNotice("");
    setExcludedImports([]);
  }
  useEffect(() => {
    selectionVersion.current++;
    if (Object.keys(selectedImports).length) resetCandidate();
    clearSelection();
  }, [project, scope, fabric, kind, query, vrf, status, refresh]);
  useEffect(() => {
    setAFDetail(null);
  }, [
    project,
    scope,
    fabric,
    kind,
    refresh,
    data?.source_hash,
    data?.revision,
  ]);
  useEffect(() => {
    if (
      data &&
      selectionBasis.current &&
      (data.source_hash !== selectionBasis.current.source_hash ||
        data.revision !== selectionBasis.current.revision)
    ) {
      selectionVersion.current++;
      clearSelection();
      setSelectionNotice(
        "観測データまたは希望 revision が変わったため、選択を解除しました。再選択してください。",
      );
    }
  }, [data]);
  const detailPanel = useRef<HTMLElement>(null);
  useEffect(() => {
    setPlacementMode("");
    setPlacementHosts([]);
    if (detail) {
      detailPanel.current?.scrollIntoView({ block: "start" });
      detailPanel.current?.focus({ preventScroll: true });
    }
  }, [detail]);
  useEffect(() => {
    setConfigReview(null);
    setConfigError("");
    setExtensionPool("");
    setExtensionPools([]);
  }, [candidate]);
  const [allocation, setAllocation] = useState<AllocationSelection | null>(
    null,
  );
  const [groupId, setGroupId] = useState("");
  const allocationPanel = useRef<HTMLDetailsElement>(null);
  const [poolRequest, setPoolRequest] = useState<{
    vrf: string;
    nonce: number;
  } | null>(null);
  const [creating, setCreating] = useState(false),
    [segments, setSegments] = useState<Segment[]>([]),
    [routing, setRouting] = useState<Routing[]>([]);
  const [hosts, setHosts] = useState<string[]>([]),
    [groups, setGroups] = useState<any[]>([]);
  const generation = useRef(0),
    requestId = useRef(crypto.randomUUID());
  const base = `projects/${encodeURIComponent(project)}/desired`;
  const scopeQuery = `scope_id=${encodeURIComponent(scope || project)}`;
  const endpoint = `${base}/${encodeURIComponent(fabric)}`;
  function resetCandidate() {
    setEditorError("");
    setAdoptionState(null);
    setCandidate(null);
    setConfigReview(null);
    setConfirmed(false);
    requestId.current = crypto.randomUUID();
  }
  function edit(value: string) {
    setYaml(value);
    resetCandidate();
  }
  useEffect(() => {
    let live = true;
    generation.current++;
    setFabric("");
    setFabrics([]);
    setData(null);
    setDetail(null);
    setCandidate(null);
    setConfigReview(null);
    setYaml("");
    setExported("");
    setCreating(false);
    setPoolRequest(null);
    setAllocation(null);
    setGroupId("");
    setSaved([]);
    if (project)
      request(`${base}?${scopeQuery}`)
        .then((v) => {
          if (live) {
            setFabrics(v.fabrics);
            setFabric(v.fabrics[0]?.id || "");
          }
        })
        .catch((e) => {
          if (live) setError(e.message);
        });
    return () => {
      live = false;
      generation.current++;
    };
  }, [project, scope]);
  useEffect(() => {
    let live = true;
    setData(null);
    setDetail(null);
    setError("");
    if (!fabric) return;
    setBusy(true);
    const timer = setTimeout(() => {
      request(
        `${endpoint}?${scopeQuery}&kind=${kind}&offset=${offset}&limit=${limit}&query=${encodeURIComponent(query)}&vrf=${encodeURIComponent(vrf)}&status=${status}&descending=${descending}&compact_l3=true`,
      )
        .then((v) => {
          if (live) setData(v);
        })
        .catch((e) => {
          if (live) setError(e.message);
        })
        .finally(() => {
          if (live) setBusy(false);
        });
    }, 150);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [
    project,
    scope,
    fabric,
    kind,
    query,
    vrf,
    status,
    offset,
    limit,
    descending,
    refresh,
  ]);
  useEffect(() => {
    let live = true;
    setGroups([]);
    const selected = fabrics.find((f) => f.id === fabric);
    if (selected)
      request(
        `projects/${project}/device-groups?scope_id=${encodeURIComponent(selected.scope_id)}`,
      )
        .then((v) => {
          if (live) setGroups(v.items);
        })
        .catch((e) => {
          if (live) setError(e.message);
        });
    return () => {
      live = false;
    };
  }, [fabric, project, scope]);
  async function act(
    fn: () => Promise<void>,
    feedback: "page" | "yaml" | "config" = "page",
  ) {
    const ticket = generation.current;
    setBusy(true);
    setError("");
    setEditorError("");
    setConfigError("");
    if (feedback === "config") setConfigReview(null);
    if (feedback === "yaml") {
      setCandidate(null);
      setConfigReview(null);
      setConfirmed(false);
    }
    try {
      await fn();
    } catch (e) {
      if (ticket === generation.current) {
        if (feedback === "yaml") setEditorError((e as Error).message);
        else if (feedback === "config") setConfigError((e as Error).message);
        else setError((e as Error).message);
      }
    } finally {
      if (ticket === generation.current) setBusy(false);
    }
  }
  const scopedRequest = useCallback(async (path: string, body?: object) => {
    const ticket = generation.current;
    const result = await request(path, body);
    if (ticket !== generation.current)
      throw new Error("表示範囲が変更されました。");
    return result;
  }, [request]);
  function reasonInput(id: string, label: string, help: string) {
    return (
      <FormGroup label={label} fieldId={id} isRequired>
        <TextInput
          id={id}
          isRequired
          isDisabled={busy}
          value={reason}
          maxLength={1000}
          aria-describedby={`${id}-help`}
          onChange={(_, v) => {
            setReason(v);
            requestId.current = crypto.randomUUID();
          }}
        />
        <p id={`${id}-help`}>{help}（必須・1,000 文字以内）</p>
      </FormGroup>
    );
  }
  async function createAdoption(
    source: "bulk" | "single",
    selection: any[],
    sourceHash: string,
  ) {
    const version = selectionVersion.current;
    setCandidate(null);
    setConfirmed(false);
    setAdoptionState({ source, pending: true });
    await act(async () => {
      try {
        const result = await scopedRequest(`${endpoint}/adoption-candidates`, {
          scope_id: scope,
          selection,
          source_hash: sourceHash,
          request_id: requestId.current,
          reason,
        });
        if (version !== selectionVersion.current) return;
        setAdoptionState(null);
        setCandidate(result);
      } catch (e) {
        if (version === selectionVersion.current)
          setAdoptionState({
            source,
            pending: false,
            error: (e as Error).message,
          });
      }
    });
  }
  function adoptionFeedback(source: "bulk" | "single") {
    if (adoptionState?.source !== source) return null;
    return (
      <div
        ref={adoptionFeedbackPanel}
        tabIndex={-1}
        style={{ scrollMarginTop: 160 }}
      >
        {adoptionState.pending ? (
          <p role="status">
            管理開始候補を作成しています。保存済み Config
            と取込条件を確認しています。
          </p>
        ) : (
          <Alert
            isInline
            variant="danger"
            title="管理開始候補を作成できませんでした"
          >
            <p>{adoptionState.error}</p>
            <p>
              表示された資源・理由を確認してください。対象や理由を見直して再試行できます。観測データが変わった場合は一覧を更新し、再選択してください。希望状態への登録は行っていません。
            </p>
          </Alert>
        )}
      </div>
    );
  }
  async function full() {
    return scopedRequest(`${endpoint}/export?${scopeQuery}`);
  }
  function patchEnvelope(state: any, spec: object) {
    const publicSpec = JSON.parse(JSON.stringify(spec));
    const bindings: Record<string, string> = {};
    for (const rows of Object.values(publicSpec) as any[][]) {
      for (const row of rows) {
        for (const key of ["targets", "add_targets"]) {
          for (const [host, raw] of Object.entries(row[key]?.devices || {})) {
            const placement = raw as any;
            if (placement.device_id) {
              bindings[host] = placement.device_id;
              delete placement.device_id;
            }
          }
        }
      }
    }
    return {
      api_version: "alred/v1",
      kind: "OverlayDesiredStatePatch",
      metadata: {
        project: state.metadata.project,
        fabric,
        base_revision: state.metadata.revision,
        ...(Object.keys(bindings).length ? { device_bindings: bindings } : {}),
      },
      spec: publicSpec,
    };
  }
  async function editRow(row: any, action: "update" | "remove") {
    const state = (await full()).document;
    const source = state.spec[row.kind].find((v: any) => v.id === row.id);
    if (!source)
      throw new Error("管理状態が変わりました。一覧を更新してください。");
    edit(
      yaml(
        patchEnvelope(state, {
          [row.kind]: [
            { ...(action === "update" ? source : { id: source.id }), action },
          ],
        }),
      ),
    );
    setCreating(false);
    setAllocation(null);
    setPoolRequest(null);
    setGroupId("");
  }
  async function placementPatch() {
    const state = (await full()).document;
    const source = state.spec[detail.kind].find((v: any) => v.id === detail.id);
    if (!source)
      throw new Error("管理状態が変わりました。一覧を更新してください。");
    const currentHosts = Object.keys(source.targets.devices);
    let change: any;
    if (placementMode === "remove") {
      change =
        placementHosts.length === currentHosts.length
          ? { action: "remove", id: source.id }
          : { action: "update", id: source.id, remove_targets: placementHosts };
    } else {
      const template =
        detail.placements.find((p: any) => p.desired)?.desired || {};
      const fields: any = {};
      for (const name of [
        "vlan",
        "vlan_name",
        "svi",
        "vrf",
        "l3vni",
        "rd",
        "address_families",
      ]) {
        if (
          template[name] !== undefined &&
          !(detail.kind === "l3vnis" && ["vrf", "vlan_name"].includes(name))
        )
          fields[name] = template[name];
      }
      if (detail.kind === "l2vnis") {
        const excluded: string[] = [];
        for (const name of ["vrf", "l3vni", "svi"]) {
          if (source[name] !== undefined && template[name] === undefined)
            excluded.push(name);
        }
        if (source.svi && template.svi && typeof template.svi === "object") {
          for (const name of Object.keys(source.svi))
            if (template.svi[name] === undefined) excluded.push(`svi.${name}`);
        }
        if (excluded.length) fields.inherit_exclusions = excluded;
      }
      if (detail.kind === "l2vnis" || fields.vlan !== undefined)
        fields.vlan = placementVlan;
      change = {
        action: "update",
        id: source.id,
        add_targets: {
          devices: Object.fromEntries(placementHosts.map((h) => [h, fields])),
        },
      };
    }
    edit(yaml(patchEnvelope(state, { [detail.kind]: [change] })));
    setPlacementMode("");
  }
  const candidateActions = Object.keys(names).flatMap(
    (k) => candidate?.source?.spec?.[k] || [],
  );
  const isAdoption =
    candidateActions.length > 0 &&
    candidateActions.every((r: any) => r.action === "adopt");
  const entries = data?.items || [];
  const values = (row: any, field: string) =>
    row.placement_summary
      ? row.placement_summary.fields[field]?.values.join(" / ")
      : [
          ...new Set(
            row.placements.map((p: any) =>
              show((p.desired || p.observed || {})[field]),
            ),
          ),
        ].join(" / ");
  async function openDetail(row: any) {
    if (!row.placement_summary) {
      setDetail(row);
      return;
    }
    try {
      const result = await scopedRequest(
        `${endpoint}?${scopeQuery}&kind=l3vnis&resource_key=${encodeURIComponent(row.key)}&limit=1`,
      );
      if (!result.items.length)
        throw new Error("対象 VRF がありません。一覧を更新してください。");
      setDetail(result.items[0]);
    } catch (e: any) {
      setError(e.message);
    }
  }
  const actions = (row: any) => (
    <div className="desired-cell-groups">
      <Button
        variant="link"
        onClick={() => {
          void openDetail(row);
          setConfirmed(false);
        }}
      >
        {kind === "route_leaks" ? "詳細・リークセグメント編集" : "詳細"}
      </Button>
      {!row.id && data?.can_edit && row.can_adopt && (
        <Button
          variant="secondary"
          isDisabled={busy}
          onClick={() => {
            resetCandidate();
            void openDetail(row);
          }}
        >
          取込手順を開く
        </Button>
      )}
    </div>
  );
  const desiredCount = (row: any) =>
    row.id
      ? `${row.placement_summary?.counts.desired ?? row.placements.filter((p: any) => p.desired).length} 台`
      : "未取込";
  const observedCount = (row: any) =>
    `${row.placement_summary?.counts.observed ?? row.placements.filter((p: any) => p.observed).length} 台`;
  const selectionKey = (row: any) => JSON.stringify([row.kind, row.key]);
  const selectedCount = Object.keys(selectedImports).length;
  async function selectAllImports(allKinds = false) {
    const version = selectionVersion.current;
    const filter = allKinds
      ? "kind=all"
      : `kind=${kind}&query=${encodeURIComponent(query)}&vrf=${encodeURIComponent(vrf)}&status=${status}`;
    const result = await scopedRequest(
      `${endpoint}/adoption-selection?${scopeQuery}&${filter}`,
    );
    if (version !== selectionVersion.current) return;
    if (
      result.source_hash !== data.source_hash ||
      result.revision !== data.revision
    ) {
      clearSelection();
      throw new Error(
        "観測データまたは希望 revision が変わりました。一覧を更新してから選択してください。",
      );
    }
    resetCandidate();
    selectionBasis.current = {
      source_hash: result.source_hash,
      revision: result.revision,
    };
    setSelectedImports(
      Object.fromEntries(
        result.selection.map((r: any) => [selectionKey(r), r]),
      ),
    );
    setExcludedImports(result.excluded_items || []);
    setSelectionNotice(
      `${allKinds ? "Fabric 全体の L2・L3" : "検索条件に一致する"} ${result.total} 件中 ${result.selection.length} 件を選択しました。未確認・管理済み等の ${result.excluded} 件は対象外です。候補作成時に参照関係も検証します。`,
    );
  }
  const pageEligible = entries.filter((r: any) => r.can_adopt);
  const pageSelected = pageEligible.filter(
    (r: any) => selectedImports[selectionKey(r)],
  ).length;
  const selectionHeader = (
    <Checkbox
      id={`import-page-${kind}`}
      aria-label="このページの取込可能な行を全選択"
      isDisabled={busy || !pageEligible.length}
      isChecked={
        pageSelected && pageSelected < pageEligible.length
          ? null
          : !!pageSelected
      }
      onChange={(_, checked) => {
        resetCandidate();
        selectionBasis.current = {
          source_hash: data.source_hash,
          revision: data.revision,
        };
        setSelectedImports((previous) => {
          const next = { ...previous };
          for (const r of pageEligible) {
            if (checked) next[selectionKey(r)] = { kind: r.kind, key: r.key };
            else delete next[selectionKey(r)];
          }
          return next;
        });
      }}
    />
  );
  const importCheck = (row: any) =>
    row.can_adopt ? (
      <Checkbox
        id={`import-${kind}-${encodeURIComponent(String(row.key))}`}
        aria-label={`${row.key} を取込対象に選択`}
        isDisabled={busy}
        isChecked={!!selectedImports[selectionKey(row)]}
        onChange={(_, checked) => {
          resetCandidate();
          selectionBasis.current = {
            source_hash: data.source_hash,
            revision: data.revision,
          };
          setSelectedImports((previous) => {
            const next = { ...previous };
            if (checked)
              next[selectionKey(row)] = { kind: row.kind, key: row.key };
            else delete next[selectionKey(row)];
            return next;
          });
        }}
      />
    ) : row.id ? (
      <small>取込済み</small>
    ) : (
      <details>
        <summary>対象外</summary>
        {(
          row.adoption_reasons || ["取得状況・未確認の理由を確認してください。"]
        ).map((text: string, i: number) => (
          <p key={i}>{text}</p>
        ))}
      </details>
    );
  return (
    <section aria-label="Overlay 資源・希望状態" style={{ minWidth: 0 }}>
      <Title headingLevel="h2">Overlay 資源・希望状態</Title>
      <p>
        採用済みの希望状態と保存済み Config
        を比較します。構成の一致、正常性の合否、設定保存は別の結果です。編集は未採用候補として保存します。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {busy && <p role="status">管理状態を確認しています。</p>}
      <FormGroup label="管理する Fabric" fieldId="ds-fabric">
        <FormSelect
          id="ds-fabric"
          value={fabric}
          onChange={(_, v) => {
            generation.current++;
            setFabric(v);
            setOffset(0);
            setYaml("");
            setExported("");
            setCreating(false);
            setAllocation(null);
            setPoolRequest(null);
            setGroupId("");
            setSaved([]);
            resetCandidate();
          }}
        >
          <FormSelectOption value="" label="Fabric を選択" />
          {fabrics.map((f) => (
            <FormSelectOption key={f.id} value={f.id} label={f.name} />
          ))}
        </FormSelect>
      </FormGroup>
      <Tabs
        activeKey={kind}
        onSelect={(_, v) => {
          setKind(String(v));
          setOffset(0);
        }}
      >
        {Object.entries(names).map(([k, name]) => (
          <Tab
            key={k}
            eventKey={k}
            title={<TabTitleText>{name}</TabTitleText>}
          />
        ))}
      </Tabs>
      <p>
        希望 revision：{data?.revision ?? "—"} ／ {data?.total ?? 0}{" "}
        件。取得日時は各機器の根拠で確認できます。
      </p>
      {data?.revision === 0 && (
        <Alert
          isInline
          variant="info"
          title="保存済み Config は、まだ希望状態へ取り込まれていません"
        >
          <p>
            「未取込（管理外）」は正常性の異常を意味しません。観測配置は保存済み
            Config で確認した機器数です。
          </p>
          <p>
            {data.can_edit
              ? "各行の「取込手順を開く」から内容と理由を確認し、候補を作成してください。確認チェック後に「観測した設定の管理を開始」を押すと、希望状態へ登録されます。機器への設定投入は行いません。"
              : "取込には編集権限が必要です。権限を持つ担当者へ管理開始を依頼してください。"}
          </p>
        </Alert>
      )}
      <div
        style={{ display: "flex", flexWrap: "wrap", gap: 12, margin: "12px 0" }}
      >
        <FormGroup label="検索" fieldId="ds-query">
          <TextInput
            id="ds-query"
            value={query}
            onChange={(_, v) => {
              setQuery(v);
              setOffset(0);
            }}
          />
        </FormGroup>
        <FormGroup label="所属 VRF で絞り込み" fieldId="ds-vrf">
          <FormSelect
            id="ds-vrf"
            value={vrf}
            onChange={(_, v) => {
              setVrf(v);
              setOffset(0);
            }}
          >
            <FormSelectOption value="" label="すべての VRF" />
            {(data?.vrfs || []).map((v: string) => (
              <FormSelectOption key={v} value={v} label={v} />
            ))}
          </FormSelect>
        </FormGroup>
        <FormGroup label="構成照合" fieldId="ds-status">
          <FormSelect
            id="ds-status"
            value={status}
            onChange={(_, v) => {
              setStatus(v);
              setOffset(0);
            }}
          >
            <FormSelectOption value="" label="すべて" />
            {["MATCH", "DIFFERENT", "UNKNOWN", "EXTERNAL"].map((v) => (
              <FormSelectOption key={v} value={v} label={statuses[v]} />
            ))}
          </FormSelect>
        </FormGroup>
        <Button
          variant="secondary"
          isDisabled={busy || !fabric}
          onClick={() => setRefresh((v) => v + 1)}
        >
          観測・管理状態を更新
        </Button>
        <Button
          variant="secondary"
          isDisabled={busy || !fabric}
          onClick={() =>
            act(async () => {
              const result = await scopedRequest(
                `${endpoint}/table.csv?${scopeQuery}&kind=${kind}&query=${encodeURIComponent(query)}&vrf=${encodeURIComponent(vrf)}&status=${status}&descending=${descending}`,
              );
              download(result.csv_text, "overlay-resources.csv");
            })
          }
        >
          絞り込んだ一覧を CSV 取得
        </Button>
        <Button
          variant="link"
          onClick={() => {
            setDescending(!descending);
            setOffset(0);
          }}
        >
          {descending ? "昇順にする" : "降順にする"}
        </Button>
      </div>
      {data?.issues?.length > 0 && (
        <details>
          <summary>
            取得状況・未確認の理由（{data.issues.length} 件・先頭 100 件を表示）
          </summary>
          {data.issues.slice(0, 100).map((i: any, n: number) => (
            <p key={n}>
              {i.hostname}
              {i.section ? ` / ${i.section}` : ""}：{i.message}
            </p>
          ))}
        </details>
      )}
      <ConsistencyWarnings warnings={data?.consistency_warnings} />
      {kind === "route_leaks" && (
        <Alert
          isInline
          variant="info"
          title={
            data?.route_leaks_note || "ルートリークの実機照合は未対応です。"
          }
        />
      )}
      {kind === "route_leaks" && !!data?.route_leak_notes?.length && (
        <details>
          <summary>
            保持する設定・取込できない理由（{data.route_leak_notes.length} 件）
          </summary>
          {data.route_leak_notes.map((n: any, i: number) => (
            <p key={i}>
              {n.hostname} / {n.section}：{n.message}
            </p>
          ))}
        </details>
      )}
      {!!data?.preserved_dependencies?.length && (
        <Alert
          isInline
          variant="info"
          title="既存ポリシー・BGP 隣接設定を保持して VRF 本体を取り込みます"
        >
          <p>
            これらの設定は今回の管理対象外です。構成照合の一致はルートリークや
            BGP の正常性を保証しません。
          </p>
          <details>
            <summary>
              保持する設定（{data.preserved_dependencies.length} 件）
            </summary>
            {data.preserved_dependencies
              .slice(0, 100)
              .map((d: any, i: number) => (
                <p key={i}>
                  {d.hostname} / {d.key}：{d.message}
                </p>
              ))}
          </details>
        </Alert>
      )}
      <p>
        表は横にスクロールできます。VRF・VLAN
        の台数を開くと対象機器を確認できます。取込選択は希望配置の隣、個別の取込手順は右端にあります。
      </p>
      {data?.can_edit && kind !== "route_leaks" && (
        <section aria-label="複数資源の取込" className="desired-bulk-import">
          <Title headingLevel="h3">保存済み Config からまとめて取り込む</Title>
          <p>
            対象：現在の
            Fabric・タブ・検索条件。未確認・管理済みの資源は選択対象外です。ページを移動しても選択は保持します。
          </p>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 12 }}>
            <Button
              variant="secondary"
              isDisabled={busy}
              onClick={() => act(() => selectAllImports(true))}
            >
              L2・L3 をまとめて選択
            </Button>
            <Button
              variant="secondary"
              isDisabled={busy || !entries.some((r: any) => r.can_adopt)}
              onClick={() => {
                resetCandidate();
                selectionBasis.current = {
                  source_hash: data.source_hash,
                  revision: data.revision,
                };
                setSelectedImports((previous) => ({
                  ...previous,
                  ...Object.fromEntries(
                    entries
                      .filter((r: any) => r.can_adopt)
                      .map((r: any) => [
                        selectionKey(r),
                        { kind: r.kind, key: r.key },
                      ]),
                  ),
                }));
                setSelectionNotice(
                  "このページの未取込資源を選択しました。取込はまだ行っていません。",
                );
              }}
            >
              このページの未取込を選択
            </Button>
            <Button
              variant="secondary"
              isDisabled={busy}
              onClick={() => act(() => selectAllImports())}
            >
              検索条件に一致する未取込を全件選択
            </Button>
            <Button
              variant="link"
              isDisabled={busy || !selectedCount}
              onClick={() => {
                clearSelection();
                resetCandidate();
              }}
            >
              選択を解除
            </Button>
          </div>
          <p>
            「L2・L3 をまとめて選択」は同じ Fabric
            全体が対象です。現在のタブ・検索条件は適用しません。
          </p>
          <p role="status">取込対象：{selectedCount} 件</p>
          {!!selectedCount && (
            <p>
              L2：
              {
                Object.values(selectedImports).filter(
                  (r) => r.kind === "l2vnis",
                ).length
              }{" "}
              件 ／ L3：
              {
                Object.values(selectedImports).filter(
                  (r) => r.kind === "l3vnis",
                ).length
              }{" "}
              件
            </p>
          )}
          {selectionNotice && <p>{selectionNotice}</p>}
          {!!excludedImports.length && (
            <details>
              <summary>選択対象外の理由（先頭 100 件まで）</summary>
              {excludedImports.map((r: any, i: number) => (
                <p key={i}>
                  {names[r.kind]} / {r.key}：{r.reasons.join(" / ")}
                </p>
              ))}
            </details>
          )}
          <Button
            isDisabled={busy || !selectedCount}
            onClick={() => {
              detailPanel.current?.scrollIntoView({ block: "start" });
              document
                .getElementById("ds-reason")
                ?.focus({ preventScroll: true });
            }}
          >
            選択した資源の取込へ進む
          </Button>
        </section>
      )}
      {kind === "l2vnis" ? (
        <Table
          selectionHeader={selectionHeader}
          columns={[
            kind === "l2vnis" ? "L2VNI" : kind === "l3vnis" ? "VRF 名" : "関係",
            "所属 VRF",
            "IPv4 サブネット／Gateway",
            "IPv6 サブネット／Gateway",
            "VLAN 配置",
            "VLAN 名（任意）",
            "SVI Description（任意）",
            "希望配置",
            ...(data?.can_edit ? ["取込選択"] : []),
            "観測配置",
            "構成照合",
            "操作",
          ]}
          rows={entries.map((row: any) => [
            show(row.key),
            <PlacementGroups row={row} field="vrf" />,
            <AddressCell row={row} af="ipv4" />,
            <AddressCell row={row} af="ipv6" />,
            <PlacementGroups row={row} field="vlan" />,
            `${show(row.display?.vlan_name?.value)}${row.display?.vlan_name?.different ? "（機器差あり）" : ""}`,
            `${show(row.display?.description?.value)}${row.display?.description?.different ? "（機器差あり）" : ""}`,
            desiredCount(row),
            ...(data?.can_edit ? [importCheck(row)] : []),
            observedCount(row),
            <ResourceStatus status={row.status} />,
            actions(row),
          ])}
        />
      ) : (
        <>
          {kind === "l3vnis" && (
            <Checkbox
              id="desired-show-bgp"
              label="BGP 設定の概要列を表示"
              isChecked={showBGP}
              onChange={(_, checked) => setShowBGP(checked)}
            />
          )}
          <Table
            selectionHeader={selectionHeader}
            columns={
              kind === "l3vnis"
                ? [
                    "VRF 名",
                    "L3VNI",
                    "方式",
                    "VLAN 配置",
                    "IPv4 AF",
                    "IPv6 AF",
                    ...(showBGP ? ["BGP 設定概要"] : []),
                    "希望配置",
                    ...(data?.can_edit ? ["取込選択"] : []),
                    "観測配置",
                    "構成照合",
                    "操作",
                  ]
                : [
                    "自 VRF",
                    "対向 VRF",
                    "AF",
                    "方向",
                    "prefix 条件",
                    "希望配置",
                    ...(data?.can_edit ? ["取込選択"] : []),
                    "観測配置",
                    "構成照合",
                    "操作",
                  ]
            }
            rows={entries.map((row: any) =>
              kind === "l3vnis"
                ? [
                    show(row.key),
                    values(row, "vni"),
                    values(row, "mode"),
                    <PlacementGroups row={row} field="vlan" />,
                    ...["ipv4", "ipv6"].map((af) => (
                      <AFCell
                        summary={row.af_summary?.[af]}
                        open={() => setAFDetail({ key: row.key, af })}
                      />
                    )),
                    ...(showBGP
                      ? [<BGPCell summaries={row.af_summary} />]
                      : []),
                    desiredCount(row),
                    ...(data?.can_edit ? [importCheck(row)] : []),
                    observedCount(row),
                    <ResourceStatus status={row.status} />,
                    actions(row),
                  ]
                : [
                    row.key[0],
                    row.key[1],
                    row.key[2] === "ipv4" ? "IPv4" : "IPv6",
                    row.key[3],
                    `${(row.resource?.prefixes || row.placements[0]?.observed?.prefixes || []).length} 件`,
                    desiredCount(row),
                    ...(data?.can_edit ? [importCheck(row)] : []),
                    observedCount(row),
                    <ResourceStatus status={row.status} />,
                    actions(row),
                  ],
            )}
          />
        </>
      )}

      {afDetail && data && (
        <DesiredAF
          key={`${fabric}:${afDetail.key}:${afDetail.af}`}
          request={scopedRequest}
          initialAF={afDetail.af}
          resourceName={afDetail.key}
          path={`${endpoint}/af?${scopeQuery}&resource_key=${encodeURIComponent(afDetail.key)}&source_hash=${encodeURIComponent(data.source_hash)}&revision=${data.revision}`}
          close={() => setAFDetail(null)}
        />
      )}
      {!busy && !entries.length && (
        <p>
          {data?.issues?.length
            ? "資源を表示できません。上の「取得状況・未確認の理由」を確認してください。解析未対応の設定は、同じ Config の再収集では解消しません。"
            : "該当する資源はありません。Fabric・検索条件と、保存済み Config の対象設定を確認してください。"}
        </p>
      )}
      <div
        style={{ display: "flex", flexWrap: "wrap", gap: 12, margin: "12px 0" }}
      >
        <Button
          variant="secondary"
          isDisabled={busy || offset === 0}
          onClick={() => setOffset(Math.max(0, offset - limit))}
        >
          前のページ
        </Button>
        <span>
          {offset + (entries.length ? 1 : 0)}～{offset + entries.length}
        </span>
        <Button
          variant="secondary"
          isDisabled={busy || offset + limit >= (data?.total || 0)}
          onClick={() => setOffset(offset + limit)}
        >
          次のページ
        </Button>
        <FormSelect
          aria-label="1 ページの件数"
          value={limit}
          onChange={(_, v) => {
            setLimit(Number(v));
            setOffset(0);
          }}
        >
          {[25, 50, 100].map((n) => (
            <FormSelectOption key={n} value={n} label={`${n} 件`} />
          ))}
        </FormSelect>
      </div>
      <section
        ref={detailPanel}
        tabIndex={-1}
        aria-label="資源の確認・取込操作"
      >
        {!!selectedCount && data?.can_edit && (
          <section aria-label="選択した資源の取込確認">
            <p>
              取込対象：{selectedCount}{" "}
              件。理由を入力して候補を作成し、内容を確認してから一括で管理を開始します。1
              件でも検証に失敗した場合は全体を停止します。
            </p>
            <details>
              <summary>選択した資源を確認（先頭 100 件）</summary>
              <ul>
                {Object.values(selectedImports)
                  .slice(0, 100)
                  .map((r: any) => (
                    <li key={selectionKey(r)}>
                      {names[r.kind]}：{r.key}
                    </li>
                  ))}
              </ul>
            </details>
            {selectedCount > 10000 && (
              <p>一度に取り込む資源を 10,000 件以内にしてください。</p>
            )}
            {reasonInput(
              "ds-reason",
              "候補作成・取込の理由",
              "選択した資源の管理開始候補を保存する理由を入力してください。",
            )}
            <Button
              isDisabled={busy || !reason.trim() || selectedCount > 10000}
              isLoading={
                adoptionState?.source === "bulk" && adoptionState.pending
              }
              onClick={() =>
                createAdoption(
                  "bulk",
                  Object.values(selectedImports),
                  selectionBasis.current?.source_hash || "",
                )
              }
            >
              選択した {selectedCount} 件の管理開始候補を作る
            </Button>
            {!reason.trim() && (
              <p>候補作成には「候補作成・取込の理由」を入力してください。</p>
            )}
            {adoptionFeedback("bulk")}
          </section>
        )}
        {detail && (
          <section aria-label="Overlay 資源の詳細">
            <Title headingLevel="h3">
              {names[detail.kind]}：{show(detail.key)}
            </Title>
            <Button variant="link" onClick={() => setDetail(null)}>
              詳細を閉じる
            </Button>
            {detail.id && detail.kind === "l2vnis" && (
              <VlanAssociation
                key={`${fabric}:${detail.id}`}
                project={project}
                scope={scope}
                fabric={fabric}
                ident={detail.id}
                canEdit={!!data?.can_edit}
                request={scopedRequest}
              />
            )}
            {!detail.id && (
              <p>
                保存済み Config
                を管理対象に登録します。理由を入力し、下の機器別の観測値を確認してから候補を作成してください。候補作成だけでは登録されません。
              </p>
            )}
            {detail.status === "UNKNOWN" && (
              <Alert
                isInline
                variant="warning"
                title="この資源には未確認の設定があります"
              >
                「取得状況・未確認の理由」と機器別の根拠を確認してください。未確認のままでは取込できません。
              </Alert>
            )}
            {!detail.id && data?.can_edit && detail.can_adopt && (
              <>
                {reasonInput(
                  "ds-single-reason",
                  "候補作成・取込の理由",
                  "この資源の管理開始候補を保存する理由を入力してください。",
                )}
                <Button
                  variant="secondary"
                  isDisabled={busy || !reason.trim()}
                  isLoading={
                    adoptionState?.source === "single" && adoptionState.pending
                  }
                  onClick={() =>
                    createAdoption(
                      "single",
                      [{ kind: detail.kind, key: detail.key }],
                      data.source_hash,
                    )
                  }
                >
                  この資源の管理開始候補を作る
                </Button>
              </>
            )}
            {adoptionFeedback("single")}
            <Table
              columns={[
                "機器",
                "照合",
                "取得日時（JST+9）",
                "参照 Config / 解析箇所",
              ]}
              rows={detail.placements.map((p: any) => [
                p.hostname,
                statuses[p.status],
                jst(p.source?.collected_at),
                <>
                  {p.source?.record_id}
                  <br />
                  {(p.evidence || [])
                    .map((e: any) => `${e.section}（${e.line ?? "—"} 行）`)
                    .join(" / ")}
                </>,
              ])}
            />
            {detail.placements.map((p: any) => (
              <details key={p.hostname} open={kind !== "route_leaks"}>
                <summary>{p.hostname} の希望・観測・適用基準</summary>
                {p.applied_evidence && (
                  <>
                    <p>
                      適用基準の記録：revision {p.applied_evidence.revision} ／
                      {(
                        {
                          adoption: "既存 Config の明示取込",
                          after: "After 構成照合",
                          rollback: "切り戻し構成照合",
                        } as Record<string, string>
                      )[p.applied_evidence.origin] || p.applied_evidence.origin}
                    </p>
                    <p>
                      この記録は構成照合の基準です。現在の正常性・設定保存・作業完了を示すものではありません。
                    </p>
                    <details>
                      <summary>適用基準の取得根拠</summary>
                      <Table
                        columns={["項目", "値"]}
                        rows={Object.entries(p.applied_evidence.source).map(
                          ([key, value]) => [key, show(value)],
                        )}
                      />
                    </details>
                  </>
                )}
                <Table
                  columns={["項目", "希望", "観測", "適用基準"]}
                  rows={[
                    ...new Set([
                      ...Object.keys(p.desired || {}),
                      ...Object.keys(p.observed || {}),
                    ]),
                  ].map((k: string) => [
                    k,
                    show(p.desired?.[k]),
                    show(p.observed?.[k]),
                    show(p.applied?.[k]),
                  ])}
                />
              </details>
            ))}
            {detail.id && data?.can_edit && kind === "route_leaks" && (
              <LeakRelationEditor
                key={`${detail.id}:${data.revision}`}
                resource={detail.resource}
                busy={busy}
                endpoint={endpoint}
                scopeQuery={scopeQuery}
                scopeId={scope}
                request={scopedRequest}
                edit={edit}
                create={(change: any) =>
                  act(async () => {
                    const state = (await full()).document;
                    edit(yaml(patchEnvelope(state, { route_leaks: [change] })));
                  })
                }
              />
            )}
            {detail.id && data?.can_edit && kind !== "route_leaks" && (
              <>
                <Button
                  variant="secondary"
                  isDisabled={busy}
                  onClick={() => act(() => editRow(detail, "update"))}
                >
                  設定・配置を編集
                </Button>
                <Button
                  variant="danger"
                  isDisabled={busy}
                  onClick={() => act(() => editRow(detail, "remove"))}
                >
                  Fabric 内の削除候補を作る
                </Button>
                <p>
                  配置の追加は add_targets、選択した Leaf の削除は
                  remove_targets に指定します。候補作成では機器へ接続しません。
                </p>
              </>
            )}
            {detail.id && data?.can_edit && kind !== "route_leaks" && (
              <>
                <Button
                  variant="secondary"
                  isDisabled={busy}
                  onClick={() => {
                    setPlacementMode("add");
                    setPlacementHosts([]);
                    setPlacementVlan(
                      detail.placements.find((p: any) => p.desired)?.desired
                        ?.vlan || 0,
                    );
                  }}
                >
                  未設定 Leaf への配置を追加
                </Button>
                <Button
                  variant="secondary"
                  isDisabled={busy}
                  onClick={() => {
                    setPlacementMode("remove");
                    setPlacementHosts([]);
                  }}
                >
                  選択した Leaf の配置を削除
                </Button>
                {placementMode && (
                  <section aria-label="配置の編集">
                    <Title headingLevel="h4">
                      {placementMode === "add"
                        ? "追加する Leaf を選択"
                        : "削除する Leaf を選択"}
                    </Title>
                    <p>
                      {placementMode === "add"
                        ? "先頭の管理済み Leaf の設定を基に追加候補を作ります。VLAN と機器ごとの差異を YAML で確認してください。"
                        : "選択した Leaf の配置を削除候補にします。最後の配置を選ぶ場合は資源全体の削除候補になります。"}
                    </p>
                    {(data.devices || [])
                      .filter((d: any) =>
                        placementMode === "add"
                          ? !detail.placements.some(
                              (p: any) =>
                                p.hostname === d.hostname && p.desired,
                            )
                          : detail.placements.some(
                              (p: any) =>
                                p.hostname === d.hostname && p.desired,
                            ),
                      )
                      .map((d: any) => (
                        <Checkbox
                          key={d.hostname}
                          id={`placement-${d.hostname}`}
                          label={d.hostname}
                          isChecked={placementHosts.includes(d.hostname)}
                          onChange={(_, v) =>
                            setPlacementHosts(
                              v
                                ? [...placementHosts, d.hostname]
                                : placementHosts.filter(
                                    (h) => h !== d.hostname,
                                  ),
                            )
                          }
                        />
                      ))}
                    {placementMode === "add" &&
                      (kind === "l2vnis" || placementVlan > 0) && (
                        <FormGroup
                          label="追加配置の VLAN ID"
                          fieldId="ds-placement-vlan"
                        >
                          <TextInput
                            id="ds-placement-vlan"
                            type="number"
                            min={1}
                            max={4094}
                            value={placementVlan}
                            onChange={(_, v) => setPlacementVlan(Number(v))}
                          />
                        </FormGroup>
                      )}
                    <Button
                      isDisabled={
                        busy ||
                        !placementHosts.length ||
                        (placementMode === "add" &&
                          kind === "l2vnis" &&
                          !(placementVlan >= 1 && placementVlan <= 4094))
                      }
                      onClick={() => act(placementPatch)}
                    >
                      選択した配置を YAML 候補へ反映
                    </Button>
                    <Button variant="link" onClick={() => setPlacementMode("")}>
                      配置編集を閉じる
                    </Button>
                  </section>
                )}
              </>
            )}
          </section>
        )}
      </section>
      {data?.can_edit && (
        <>
          {kind !== "route_leaks" && (
            <Button
              variant="secondary"
              isDisabled={busy}
              onClick={() => {
                setCreating(!creating);
                setSegments([segment()]);
                setRouting([]);
                setPoolRequest(null);
                setHosts([]);
                setAllocation(null);
                setGroupId("");
              }}
            >
              L2／L3 を新規作成
            </Button>
          )}
          {creating && kind !== "route_leaks" && (
            <section aria-label="Overlay 資源を新規作成">
              <FormSelect
                aria-label="デバイスグループ"
                value={groupId}
                isDisabled={!!allocation}
                onChange={(_, v) => {
                  setGroupId(v);
                  setHosts(groups.find((g) => g.id === v)?.hosts || []);
                }}
              >
                <FormSelectOption value="" label="個別に選択" />
                {groups.map((g) => (
                  <FormSelectOption key={g.id} value={g.id} label={g.name} />
                ))}
              </FormSelect>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 12 }}>
                {(data.devices || []).map((d: any) => (
                  <Checkbox
                    key={d.hostname}
                    id={`ds-host-${d.hostname}`}
                    label={d.hostname}
                    isDisabled={!!allocation}
                    isChecked={hosts.includes(d.hostname)}
                    onChange={(_, v) =>
                      setHosts(
                        v
                          ? [...hosts, d.hostname]
                          : hosts.filter((h) => h !== d.hostname),
                      )
                    }
                  />
                ))}
              </div>
              <details ref={allocationPanel}>
                <summary>許可プールから IP・VNI・VLAN を自動割当</summary>
                <p>
                  予約は共通の IP・VNI・VLAN
                  管理に保存します。候補保存だけでは作業計画へ固定しません。
                </p>
                <OverlayAllocation
                  project={project}
                  scope={
                    fabrics.find((f) => f.id === fabric)?.scope_id || scope
                  }
                  request={scopedRequest}
                  targets={hosts}
                  administrator={
                    !!fabrics.find((f) => f.id === fabric)?.can_configure_pools
                  }
                  routing={routing}
                  poolRequest={poolRequest}
                  reservation={allocation}
                  enabled={!!hosts.length}
                  deviceGroup={groupId || undefined}
                  onSelected={(v) => {
                    resetCandidate();
                    setAllocation(v);
                    setHosts(v.targets);
                    setSegments(v.segments);
                    setRouting(v.routing);
                  }}
                  onReleased={() => {
                    resetCandidate();
                    setAllocation(null);
                  }}
                />
              </details>
              <OverlayResources
                lockedResources={!!allocation}
                segments={segments}
                routing={routing}
                changeSegments={setSegments}
                changeRouting={setRouting}
              />
              {routing.length > 0 && (
                <section aria-label="新規 VRF の任意 IP プール">
                  <h3>IP 割当プール（任意）</h3>
                  <p>
                    VRF／L3VNI
                    の作成にプール設定は必須ではありません。レンジの設定はプール管理権限を持つ利用者が行います。設定だけでは
                    SVI／Gateway を作成しません。
                  </p>
                  {!!fabrics.find((f) => f.id === fabric)
                    ?.can_configure_pools &&
                    routing
                      .filter((r) => r.vrf.trim())
                      .map((r, i) => (
                        <Button
                          key={i}
                          variant="secondary"
                          isDisabled={!!allocation || busy}
                          onClick={() => {
                            if (allocationPanel.current) {
                              allocationPanel.current.open = true;
                              allocationPanel.current.scrollIntoView({
                                block: "start",
                              });
                            }
                            setPoolRequest({ vrf: r.vrf, nonce: Date.now() });
                          }}
                        >
                          {r.vrf} の IP 割当プールを設定
                        </Button>
                      ))}
                </section>
              )}
              <Button
                isDisabled={
                  busy || !hosts.length || !!resourceError(segments, routing)
                }
                onClick={() =>
                  act(async () => {
                    const state = (await full()).document;
                    const spec = resourceSpec(segments, routing, {
                      devices: Object.fromEntries(hosts.map((h) => [h, {}])),
                    });
                    edit(
                      yaml(
                        patchEnvelope(state, {
                          l2vnis: spec.l2vnis.map((r) => ({
                            ...r,
                            action: "add",
                          })),
                          l3vnis: spec.l3vnis.map((r) => ({
                            ...r,
                            action: "add",
                          })),
                        }),
                      ),
                    );
                  })
                }
              >
                入力を YAML 候補へ反映
              </Button>
            </section>
          )}
          <details open={!!yamlText}>
            <summary>変更する全体 YAML／Patch</summary>
            <Button
              variant="link"
              isDisabled={busy}
              onClick={() => act(async () => edit((await full()).yaml_text))}
            >
              現在の全体 YAML を編集欄へ読み込む
            </Button>
            <p>
              全体 YAML
              の資源・配置の省略は削除候補です。任意項目の省略は保持します。
            </p>
            <TextArea
              aria-label="希望状態 YAML の編集"
              value={yamlText}
              rows={16}
              onChange={(_, v) => edit(v)}
            />
            <Button
              variant="secondary"
              isDisabled={busy || !yamlText.trim()}
              onClick={() =>
                act(
                  async () =>
                    setCandidate(
                      await scopedRequest(`${endpoint}/preview`, {
                        scope_id: scope,
                        yaml_text: yamlText,
                      }),
                    ),
                  "yaml",
                )
              }
            >
              変更差分を確認
            </Button>
            {reasonInput(
              "ds-save-reason",
              "未採用候補の保存理由",
              "変更内容を保存する理由を入力してください。変更差分の確認には理由は不要です。",
            )}
            <Button
              isDisabled={busy || !yamlText.trim() || !reason.trim()}
              onClick={() =>
                act(
                  async () =>
                    setCandidate(
                      await scopedRequest(`${endpoint}/candidates`, {
                        scope_id: scope,
                        yaml_text: yamlText,
                        request_id: requestId.current,
                        reason,
                        allocation_id: allocation?.id || null,
                      }),
                    ),
                  "yaml",
                )
              }
            >
              未採用候補を保存
            </Button>
            {editorError && (
              <div
                ref={editorFeedback}
                tabIndex={-1}
                role="region"
                aria-label="YAML 入力の確認結果"
                aria-live="polite"
              >
                <Alert
                  isInline
                  variant="danger"
                  title="変更候補を確認・保存できませんでした"
                >
                  <p>{editorError}</p>
                  <p>
                    編集内容は保持しています。入力を修正して「変更差分を確認」を再実行してください。
                  </p>
                </Alert>
              </div>
            )}
          </details>
        </>
      )}
      <details>
        <summary>保存した変更候補</summary>
        {discardNotice && (
          <Alert isInline variant="success" title={discardNotice} />
        )}
        <Checkbox
          id="ds-show-discarded"
          label="破棄済みも表示"
          isChecked={includeDiscarded}
          isDisabled={busy}
          onChange={(_, value) => {
            setIncludeDiscarded(value);
            act(async () => {
              const result = await scopedRequest(
                `${endpoint}/candidates?${scopeQuery}&include_discarded=${value}`,
              );
              setSaved(result.items);
            });
          }}
        />
        <Button
          variant="link"
          isDisabled={busy || !fabric}
          onClick={() =>
            act(async () =>
              setSaved(
                (
                  await scopedRequest(
                    `${endpoint}/candidates?${scopeQuery}&include_discarded=${includeDiscarded}`,
                  )
                ).items,
              ),
            )
          }
        >
          最新 25 件を確認
        </Button>
        {saved.map((v) => (
          <div
            key={v.id}
            style={{ borderBottom: "1px solid #ddd", padding: "12px 0" }}
          >
            {v.discarded ? (
              <>
                <p>
                  {jst(v.created_at)}：{v.reason} ／ 破棄済み
                </p>
                <p>
                  破棄日時（JST+9）：{jst(v.discarded.created_at)} ／ 理由：
                  {v.discarded.reason}
                </p>
                <Button
                  variant="link"
                  onClick={() =>
                    act(async () => {
                      const result = await scopedRequest(
                        `${endpoint}/candidates/${v.id}?${scopeQuery}&include_discarded=true`,
                      );
                      download(
                        result.yaml_text,
                        `discarded-candidate-${v.id}.yaml`,
                      );
                    })
                  }
                >
                  破棄した候補の YAML を取得
                </Button>
              </>
            ) : (
              <>
                <Button
                  variant="link"
                  onClick={() =>
                    act(async () => {
                      setCandidate(
                        await scopedRequest(
                          `${endpoint}/candidates/${v.id}?${scopeQuery}`,
                        ),
                      );
                      setConfirmed(false);
                      setConfigReview(null);
                    })
                  }
                >
                  {jst(v.created_at)}：{v.reason}
                </Button>
                {data?.can_edit && (
                  <DesiredDiscard
                    endpoint={`${endpoint}/candidates/${v.id}`}
                    scope={scope || null}
                    request={scopedRequest}
                    onDone={async () => {
                      setDiscardNotice(
                        "候補を破棄しました。履歴は「破棄済みも表示」で確認できます。",
                      );
                      if (candidate?.id === v.id) {
                        setCandidate(null);
                        setConfigReview(null);
                        setConfirmed(false);
                      }
                      requestId.current = crypto.randomUUID();
                      setSaved(
                        (
                          await scopedRequest(
                            `${endpoint}/candidates?${scopeQuery}&include_discarded=${includeDiscarded}`,
                          )
                        ).items,
                      );
                    }}
                  />
                )}
              </>
            )}
          </div>
        ))}
      </details>
      {candidate && (
        <section
          ref={candidatePanel}
          tabIndex={-1}
          aria-label="変更候補"
          style={{ scrollMarginTop: 160 }}
        >
          <Alert
            isInline
            variant="info"
            title={
              candidate.persistent
                ? "未採用候補を保存しました"
                : "変更候補の確認（未保存）"
            }
          >
            管理状態の revision は変更していません。差分は{" "}
            {candidate.changes.length} 件です。表は先頭 100
            件まで表示し、全体は候補 YAML で確認できます。
          </Alert>
          {isAdoption && (
            <p>
              次に変更候補の内容を確認し、下の確認チェックと「観測した設定の管理を開始」で登録してください。候補作成だけでは登録されません。
            </p>
          )}
          <ConsistencyWarnings warnings={candidate.consistency_warnings} />
          <Table
            columns={["資源", "変更", "変更前", "変更後"]}
            rows={candidate.changes
              .slice(0, 100)
              .map((c: any) => [
                names[c.kind],
                (
                  { add: "追加", update: "変更", remove: "削除" } as Record<
                    string,
                    string
                  >
                )[c.action] || c.action,
                <CandidateValue value={c.before} />,
                <CandidateValue value={c.after} />,
              ])}
          />
          <details>
            <summary>解決済み候補 YAML（未採用）</summary>
            <p>
              共通設定と機器別の例外を分けて表示します。inherit_exclusions
              は共通設定を継承しない項目で、SVI や link-local
              の未設定を保持します。機器 ID は metadata.device_bindings
              にまとめています。
            </p>
            <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
              {candidate.yaml_text}
            </pre>
          </details>
          <Button
            variant="link"
            onClick={() =>
              download(candidate.yaml_text, "desired-candidate.yaml")
            }
          >
            候補 YAML を取得
          </Button>
          {candidate.persistent &&
            !isAdoption &&
            !candidate.allocation_id &&
            candidate.changes.length === 1 &&
            candidate.changes[0].before &&
            candidate.changes[0].after &&
            Object.keys(candidate.changes[0].after.targets.devices).some(
              (host) => !(host in candidate.changes[0].before.targets.devices),
            ) && (
              <details>
                <summary>既存資源の追加配置・VLAN 方針</summary>
                <VlanExtension
                  key={candidate.id}
                  project={project}
                  scope={scope}
                  fabric={fabric}
                  ident={candidate.id}
                  request={scopedRequest}
                  onSelect={(v) =>
                    setExtensionAllocation({ id: candidate.id, value: v })
                  }
                />
                <details>
                  <summary>従来の予約方式・明示先行予約</summary>
                  <Button
                    variant="link"
                    isDisabled={busy}
                    onClick={() =>
                      act(async () => {
                        const snapshot = await scopedRequest(
                          `projects/${project}/allocations?scope_id=${encodeURIComponent(scope)}`,
                        );
                        setExtensionPools(
                          snapshot.pools.find(
                            (p: any) => p.fabric_id === fabric,
                          )?.vlan_pools || [],
                        );
                      })
                    }
                  >
                    利用する VLAN プールを確認
                  </Button>
                  <label>
                    追加配置の VLAN 割当プール
                    <FormSelect
                      aria-label="追加配置の VLAN 割当プール"
                      value={extensionPool}
                      onChange={(_, v) => setExtensionPool(v)}
                    >
                      <FormSelectOption
                        value=""
                        label="管理者設定の既定を使用"
                      />
                      <FormSelectOption
                        value="legacy"
                        label="Fabric 既定（従来範囲）"
                      />
                      {extensionPools.map((p: any) => (
                        <FormSelectOption
                          key={p.id}
                          value={p.id}
                          label={`${p.name} / ${p.scope} / ${p.ranges.join(", ")}`}
                        />
                      ))}
                    </FormSelect>
                  </label>
                  <p>
                    既存の VNI・アドレスを維持して未設定 Leaf
                    へ展開します。既存配置の編集・削除は別の候補にしてください。予約後も機器への投入は開始しません。
                  </p>
                  {reasonInput(
                    "ds-reserve-reason",
                    "追加配置の予約理由",
                    "追加配置を予約し、候補へ関連付ける理由を入力してください。",
                  )}
                  <Button
                    variant="secondary"
                    isDisabled={busy || !data?.can_edit || !reason.trim()}
                    onClick={() =>
                      act(async () => {
                        const reservation = await scopedRequest(
                          `${endpoint}/candidates/${candidate.id}/reserve-placement`,
                          {
                            scope_id: scope,
                            reason,
                            vlan_pool_id: extensionPool || null,
                          },
                        );
                        setCandidate(
                          await scopedRequest(`${endpoint}/candidates`, {
                            scope_id: scope,
                            yaml_text: candidate.yaml_text,
                            reason,
                            request_id: crypto.randomUUID(),
                            allocation_id: reservation.id,
                          }),
                        );
                      })
                    }
                  >
                    追加配置を予約して候補へ関連付ける
                  </Button>
                </details>
              </details>
            )}
          {candidate.persistent && !isAdoption && (
            <Button
              variant="secondary"
              isDisabled={busy || !data?.can_edit}
              onClick={() =>
                act(
                  async () =>
                    setConfigReview(
                      await scopedRequest(
                        `${endpoint}/candidates/${candidate.id}/config-review?${scopeQuery}`,
                      ),
                    ),
                  "config",
                )
              }
            >
              投入・切り戻し Config の生成確認
            </Button>
          )}
          {configError && (
            <div
              ref={configFeedback}
              tabIndex={-1}
              role="region"
              aria-label="Config 生成確認のエラー"
              aria-live="polite"
            >
              <Alert
                isInline
                variant="danger"
                title="投入・切り戻し Config を生成できませんでした"
              >
                <p>{configError}</p>
                <p>
                  未採用候補は保持しています。機器への投入は行っていません。表示された参照関係・対象を確認して候補を修正してください。
                </p>
              </Alert>
            </div>
          )}
          {configReview && (
            <section aria-label="Config 生成確認">
              <Alert
                isInline
                variant="warning"
                title="生成確認用です。承認済みの投入計画ではありません。"
              >
                {candidate.changes.some(
                  (c: any) => c.kind === "route_leaks",
                ) ? (
                  "保存 Config の参照関係と prefix 差分を確認してください。実行計画を作成するには、下の「FIB 確認条件のレビュー」で作業前の Before と宛先 IP を指定します。"
                ) : (
                  <>
                    保存 Config と機種・OS
                    情報から新規配置、管理項目の更新、依存のない L2／L3
                    の削除を確認します。 利用中
                    SVI・経路・共有設定は連鎖削除しません。実行用の変更計画は下の
                    Before 選択から作成します。
                  </>
                )}
              </Alert>
              {configReview.warnings?.some((w: any) => ["SERVER_TRUNK_ALL_VLANS", "VERIFIED_VPC_PEER_LINK"].includes(w.code)) && (
                <Alert isInline variant="info" title="撤去対象 VLAN を通す trunk">
                  <ul>
                    {configReview.warnings.filter((w: any) => ["SERVER_TRUNK_ALL_VLANS", "VERIFIED_VPC_PEER_LINK"].includes(w.code)).map((w: any) => (
                      <li key={w.hostname + w.message}>{w.hostname}　{w.message}</li>
                    ))}
                  </ul>
                </Alert>
              )}
              <DesiredAuxiliary
                key={configReview.hash}
                review={configReview}
                required={candidate.changes.some(
                  (c: any) => c.kind === "route_leaks",
                )}
                request={scopedRequest}
                endpoint={`${endpoint}/candidates/${candidate.id}`}
                scope={scope || null}
                onChange={setConfigReview}
                download={download}
              />
              {Object.entries(configReview.devices).map(
                ([host, value]: [string, any]) => (
                  <details key={host} open>
                    <summary>{host}</summary>
                    <Table
                      columns={["投入 Config", "切り戻し Config"]}
                      rows={[
                        [
                          <pre
                            style={{
                              whiteSpace: "pre-wrap",
                              overflowWrap: "anywhere",
                            }}
                          >
                            {value.forward_config}
                          </pre>,
                          <pre
                            style={{
                              whiteSpace: "pre-wrap",
                              overflowWrap: "anywhere",
                            }}
                          >
                            {value.rollback_config}
                          </pre>,
                        ],
                      ]}
                    />
                  </details>
                ),
              )}
              {configReview.route_leak_health && (
                <section aria-label="ルートリークの保存ログ根拠">
                  <h3>保存ログの確認結果</h3>
                  <Alert
                    isInline
                    variant="warning"
                    title="正常性全体は未確認です"
                  >
                    Config と同じ収集世代を確認します。BGP の一部 PASS
                    だけでは、作業後の正常性・転送確認・保存の条件を満たしません。
                  </Alert>
                  {configReview.route_leak_health.devices.map((device: any) => (
                    <details key={device.hostname} open>
                      <summary>{device.hostname}</summary>
                      <Table
                        columns={["確認面", "判定", "対象・理由", "根拠"]}
                        rows={device.checks.map((check: any) => [
                          check.plane,
                          check.result,
                          <>
                            {check.vrf && (
                              <div>
                                {check.vrf} ／ {check.af} ／{" "}
                                {check.prefix || "全体"}
                              </div>
                            )}
                            {check.message}
                          </>,
                          check.source ? (
                            <details>
                              <summary>{check.source.command_id}</summary>
                              <p>
                                取得日時（JST+9）：
                                {jst(check.source.collected_at)}
                              </p>
                              <p>記録：{check.source.record_id}</p>
                              <p>
                                本文 byte 範囲：{check.source.start_byte}～
                                {check.source.end_byte}
                              </p>
                              <pre
                                style={{
                                  whiteSpace: "pre-wrap",
                                  overflowWrap: "anywhere",
                                }}
                              >
                                {JSON.stringify(check.paths || [], null, 2)}
                              </pre>
                            </details>
                          ) : (
                            "根拠なし／未取得"
                          ),
                        ])}
                      />
                    </details>
                  ))}
                </section>
              )}
            </section>
          )}
          {candidate.persistent &&
            !isAdoption &&
            data?.can_edit &&
            candidate.changes.some((c: any) => c.kind === "route_leaks") && (
              <DesiredForwarding
                key={`${project}:${fabric}:${candidate.id}`}
                project={project}
                fabric={fabric}
                scope={fabrics.find((f) => f.id === fabric)?.scope_id || scope}
                candidate={candidate}
                request={scopedRequest}
              />
            )}
          {candidate.persistent &&
            !isAdoption &&
            data?.can_edit &&
            !candidate.changes.some((c: any) => c.kind === "route_leaks") && (
              <DesiredPlan
                key={`${project}:${fabric}:${candidate.id}`}
                project={project}
                scope={fabrics.find((f) => f.id === fabric)?.scope_id || scope}
                candidate={candidate}
                allocationCandidate={
                  extensionAllocation?.id === candidate.id
                    ? extensionAllocation.value
                    : allocation?.candidate
                }
                request={scopedRequest}
              />
            )}
          {candidate.cancel_restored_revision && data?.can_edit && (
            <CancelRestoredRoutes key={candidate.id} count={candidate.changes.length}
              submit={async (message) => {
                await scopedRequest(`${endpoint}/candidates/${candidate.id}/cancel-restored-routes`, {
                  scope_id: scope, candidate_hash: candidate.candidate_hash, revision: candidate.cancel_restored_revision,
                  reason: message, confirm_management: true,
                });
                setCandidate(null);
                setDetail(null);
                setDiscardNotice("切り戻したルートリークの管理を取り消しました。");
                setRefresh((value) => value + 1);
              }}
            />
          )}
          {candidate.persistent && isAdoption && (
            <>
              <Checkbox
                id="ds-adopt-confirm"
                label="機器別の観測値と管理対象を確認しました。設定投入は行いません"
                isChecked={confirmed}
                onChange={(_, v) => setConfirmed(v)}
              />
              {reasonInput(
                "ds-adopt-reason",
                "管理開始の理由",
                "確認した観測 Config を希望状態として登録する理由を入力してください。",
              )}
              <Button
                isDisabled={busy || !confirmed || !reason.trim()}
                onClick={() =>
                  act(async () => {
                    await scopedRequest(
                      `${endpoint}/candidates/${candidate.id}/adopt`,
                      {
                        scope_id: scope,
                        candidate_hash: candidate.candidate_hash,
                        reason,
                        confirm_management: true,
                      },
                    );
                    setCandidate(null);
                    setDetail(null);
                    setRefresh((v) => v + 1);
                    requestId.current = crypto.randomUUID();
                  })
                }
              >
                観測した設定の管理を開始
              </Button>
            </>
          )}
        </section>
      )}
      <details>
        <summary>採用済みの全体 YAML</summary>
        <Button
          variant="link"
          isDisabled={busy || !fabric}
          onClick={() => act(async () => setExported((await full()).yaml_text))}
        >
          全体 YAML を表示
        </Button>
        {exported && (
          <>
            <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
              {exported}
            </pre>
            <Button
              variant="link"
              onClick={() => download(exported, "desired-edit.yaml")}
            >
              desired-edit.yaml を取得
            </Button>
          </>
        )}
      </details>
    </section>
  );
}

function LeakRelationEditor(props: any) {
  const { resource, endpoint, scopeQuery, request, edit, scopeId } = props;
  const [ctx, setCtx] = useState<any>(null);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [owners, setOwners] = useState<Record<number, string>>({});
  const [confirmed, setConfirmed] = useState(false);
  const [mode, setMode] = useState("shared");
  const [acceptOverlap, setAcceptOverlap] = useState(false);
  const path = `${endpoint}/route-leaks/${encodeURIComponent(resource.id)}`;
  useEffect(() => {
    if (resource.policy?.type !== "import") return;
    let active = true;
    request(`${path}/edit-context?${scopeQuery}`)
      .then((result: any) => {
        if (!active) return;
        setCtx(result);
        const ownerMap: Record<number, string> = {};
        const key = (r: any) => JSON.stringify([r.prefix, r.ge, r.le]);
        result.rules.forEach((r: any, i: number) => {
          ownerMap[i] =
            result.relations.find((rel: any) =>
              result.assignments[rel.id].some((a: any) => key(a) === key(r)),
            )?.id || "";
        });
        setOwners(ownerMap);
        setConfirmed(result.confirmed);
      })
      .catch((e: Error) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [path, scopeQuery]);
  if (resource.policy?.type !== "import")
    return <LeakPrefixEditor {...props} />;
  if (!ctx)
    return (
      <section aria-label="対向別 prefix 確認">
        {error ? (
          <Alert isInline variant="danger" title={error} />
        ) : (
          <p>共有参照と保存済み Config の所属情報を確認しています。</p>
        )}
      </section>
    );
  if (!ctx.shared && !resource.intent_prefixes)
    return <LeakPrefixEditor {...props} />;
  const assigned = Object.fromEntries(
    ctx.relations.map((rel: any) => [
      rel.id,
      ctx.rules.filter((_: any, i: number) => owners[i] === rel.id),
    ]),
  );
  const complete =
    ctx.rules.every((_: any, i: number) => owners[i]) &&
    ctx.relations.every((rel: any) => assigned[rel.id].length > 0);
  return (
    <section aria-label="対向別 prefix 確認">
      <Title headingLevel="h4">対向 VRF ごとのリークセグメント</Title>
      <p>
        <strong>
          編集対象：{resource.vrf.name} ← {resource.peer_vrf.name}（
          {resource.address_family === "ipv4" ? "IPv4" : "IPv6"}）
        </strong>
      </p>
      <Alert
        isInline
        variant="info"
        title="実 Config は共有フィルタです。対向別の意図と分けて確認してください。"
      >
        保存済み SVI
        の所属を候補として表示します。未観測の経路が存在しないことの証明ではありません。
        共有を維持する場合、実 Config は全対向の条件を許可し続けます。
      </Alert>
      <details open={!ctx.confirmed}>
        <summary>共有フィルタ全体と対向 VRF の対応</summary>
        <p>
          prefix-list：{ctx.prefix_list} ／ {ctx.relations.length} 関係
        </p>
        <Table
          columns={[
            "既存の許可条件",
            "意図する対向 VRF",
            "保存済み SVI の根拠",
          ]}
          rows={ctx.rules.map((r: any, i: number) => [
            `${r.prefix}${r.ge != null ? ` ge ${r.ge}` : ""}${r.le != null ? ` le ${r.le}` : ""}`,
            <FormSelect
              aria-label={`${r.prefix} の対向 VRF`}
              value={owners[i] || ""}
              onChange={(_, value) => {
                setOwners({ ...owners, [i]: value });
                setConfirmed(false);
              }}
            >
              <FormSelectOption value="" label="対応を選択してください" />
              {ctx.relations.map((rel: any) => (
                <FormSelectOption
                  key={rel.id}
                  value={rel.id}
                  label={rel.peer_vrf}
                />
              ))}
            </FormSelect>,
            <details>
              <summary>{ctx.suggestions[i].evidence.length} 件</summary>
              {ctx.suggestions[i].evidence.map((e: any, j: number) => (
                <p key={j}>
                  {e.vrf}：{e.subnet} ／ {e.hostname} ／ {jst(e.collected_at)}
                </p>
              ))}
              {!ctx.suggestions[i].evidence.length && (
                <p>
                  所属を判断できる SVI
                  は未取得です。運用上の対応を確認してください。
                </p>
              )}
            </details>,
          ])}
        />
      </details>
      <Checkbox
        id="leak-intent-confirm"
        label="全共有関係の対向 VRF と prefix の対応を確認しました"
        isDisabled={!complete}
        isChecked={confirmed}
        onChange={(_, v) => setConfirmed(v)}
      />
      <FormGroup label="共有フィルタの変更方式" fieldId="leak-edit-mode">
        <FormSelect
          id="leak-edit-mode"
          value={mode}
          onChange={(_, v) => setMode(v)}
        >
          <FormSelectOption
            value="shared"
            label="共有を維持：全対向の条件をまとめて更新"
          />
          <FormSelectOption
            value="separate"
            label="対向別に分離：RT と prefix の両方で制限"
          />
        </FormSelect>
      </FormGroup>
      <p>
        影響する関係：
        {ctx.relations
          .map((rel: any) => `${rel.vrf} ← ${rel.peer_vrf}`)
          .join("、")}
      </p>
      {mode === "separate" && (
        <Alert
          isInline
          variant="warning"
          title="全 import 関係を新しい map と対向別 list へ切り替える候補を作成します。"
        >
          元の map・list は保持します。生成 Config と切り戻し Config
          で影響を確認してください。
        </Alert>
      )}
      <Checkbox
        id="leak-overlap-confirm"
        label="包含する prefix がある場合、より具体的な経路の転送先と影響を確認しました"
        isChecked={acceptOverlap}
        onChange={(_, v) => setAcceptOverlap(v)}
      />
      {error && <Alert isInline variant="danger" title={error} />}
      {confirmed && complete ? (
        <LeakPrefixEditor
          key={JSON.stringify(assigned[resource.id])}
          resource={{ ...resource, prefixes: assigned[resource.id] }}
          busy={props.busy || pending}
          allowUnchanged
          create={async (change: any) => {
            setError("");
            setPending(true);
            try {
              const result = await request(`${path}/edit-patch`, {
                scope_id: scopeId || undefined,
                revision: ctx.revision,
                source_hash: ctx.source_hash,
                assignments: assigned,
                prefixes_add: change.prefixes_add || [],
                prefixes_remove:
                  change.action === "remove"
                    ? assigned[resource.id]
                    : change.prefixes_remove || [],
                remove_relation: change.action === "remove",
                mode,
                confirmed: true,
                accept_overlap: acceptOverlap,
              });
              edit(result.yaml_text);
            } catch (e) {
              setError((e as Error).message);
            } finally {
              setPending(false);
            }
          }}
        />
      ) : (
        <p>
          対応を確認すると、{resource.peer_vrf.name}{" "}
          のリークセグメントだけを編集できます。
        </p>
      )}
    </section>
  );
}

function LeakPrefixEditor({
  resource,
  busy,
  create,
  allowUnchanged = false,
}: any) {
  const [prefix, setPrefix] = useState("");
  const [ge, setGe] = useState("");
  const [le, setLe] = useState("");
  const [removed, setRemoved] = useState<number[]>([]);
  const rows = resource.prefixes || [];
  const [confirmRemoval, setConfirmRemoval] = useState(false);
  const last =
    rows.length > 0 && removed.length === rows.length && !prefix.trim();
  const canRemove = resource.policy?.type === "import";
  return (
    <section aria-label="リークセグメント編集">
      <Title headingLevel="h4">リークセグメント編集</Title>
      <p>
        既存の名前・seq と共有参照を確認して差分 Config
        を作成します。候補作成だけでは機器へ接続しません。
      </p>
      <Table
        columns={["prefix", "ge", "le", "期待値", "削除候補"]}
        rows={rows.map((r: any, i: number) => [
          r.prefix,
          r.ge ?? "—",
          r.le ?? "—",
          r.expectation || "allowed",
          <Checkbox
            id={`leak-remove-${i}`}
            aria-label={`${r.prefix} を削除候補にする`}
            isChecked={removed.includes(i)}
            onChange={(_, checked) => {
              setConfirmRemoval(false);
              setRemoved(
                checked ? [...removed, i] : removed.filter((v) => v !== i),
              );
            }}
          />,
        ])}
      />
      <FormGroup label="追加する prefix（CIDR）" fieldId="leak-prefix">
        <TextInput
          id="leak-prefix"
          value={prefix}
          onChange={(_, v) => {
            setPrefix(v);
            setConfirmRemoval(false);
          }}
        />
      </FormGroup>
      <FormGroup label="ge（省略可）" fieldId="leak-ge">
        <TextInput
          id="leak-ge"
          type="number"
          value={ge}
          onChange={(_, v) => setGe(v)}
        />
      </FormGroup>
      <FormGroup label="le（省略可）" fieldId="leak-le">
        <TextInput
          id="leak-le"
          type="number"
          value={le}
          onChange={(_, v) => setLe(v)}
        />
      </FormGroup>
      {last && (
        <Alert
          isInline
          variant="warning"
          title={
            canRemove
              ? "最後の prefix を削除するため、このルートリーク関係の削除候補を作成します。"
              : "export 関係の削除は未対応です。"
          }
        >
          <p>
            対象：{resource.vrf.name} ← {resource.peer_vrf.name} ／{" "}
            {resource.address_family}
          </p>
          <p>
            VRF・VNI・VLAN 本体は削除しません。ほかの対向の条件と参照中の
            map・list は保持します。 関係削除と map
            の分離は同時に行いません。候補を保存後、投入・切り戻し Config
            を確認してください。
          </p>
          {canRemove && (
            <Checkbox
              id="leak-remove-relation-confirm"
              label="この対向 VRF・AF のルートリーク関係を削除することを確認しました"
              isChecked={confirmRemoval}
              onChange={(_, checked) => setConfirmRemoval(checked)}
            />
          )}
        </Alert>
      )}
      <Button
        isDisabled={
          busy ||
          (!allowUnchanged && !prefix.trim() && !removed.length) ||
          (last && (!canRemove || !confirmRemoval))
        }
        onClick={() =>
          last
            ? create({ action: "remove", id: resource.id })
            : create({
                action: "update",
                id: resource.id,
                ...(prefix.trim()
                  ? {
                      prefixes_add: [
                        {
                          prefix: prefix.trim(),
                          ...(ge !== "" ? { ge: Number(ge) } : {}),
                          ...(le !== "" ? { le: Number(le) } : {}),
                          expectation: "allowed",
                        },
                      ],
                    }
                  : {}),
                ...(removed.length
                  ? {
                      prefixes_remove: removed.map((i) => ({
                        prefix: rows[i].prefix,
                        ...(rows[i].ge != null ? { ge: rows[i].ge } : {}),
                        ...(rows[i].le != null ? { le: rows[i].le } : {}),
                      })),
                    }
                  : {}),
              })
        }
      >
        {last
          ? "このルートリーク関係の削除候補を確認"
          : "prefix の変更候補を確認"}
      </Button>
    </section>
  );
}
