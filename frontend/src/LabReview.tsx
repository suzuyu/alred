import React, { useEffect, useState } from "react";
import { ConfigDiff } from "./ConfigDiff";
import { TopologyCanvas } from "./TopologyCanvas";

export type PlanView = {
  plan_id: string;
  generation_id: string;
  base: string;
  request: (path: string, body?: object) => Promise<any>;
};
export type Port = {
  port: string;
  channel: string | null;
  vpc: number | null;
  peer_link: boolean;
  mode: string | null;
  lacp: string | null;
  admin: string;
  occupied?: boolean;
  errors: string[];
  allowed: string | null;
  native: number | null;
  access: number | null;
  speed: string | null;
  mtu: string | null;
  addresses: string[];
};
type View = { sha256: string | null; text: string | null; ports: Port[]; status: string };
type Comparison = {
  hostname: string;
  generation_id: string;
  source: View | null;
  generated: View;
  source_ip: string | null;
  lab_ip: string | null;
  diff: string | null;
};

export const canonicalPort = (v: string) =>
  v.replace(/^(?:Eth|Et)1\//i, "Ethernet1/");
export function PortDetails({ port: p }: { port?: Port }) {
  if (!p) return <p>ポート設定は未確認です。</p>;
  return (
    <div className="lab-port-facts">
      {p.errors.length > 0 && <p>{p.errors.join(" ")}</p>}
      <div>
        {p.mode || "方式未確認"} ／{" "}
        {p.admin === "enabled"
          ? "no shutdown"
          : p.admin === "disabled"
            ? "shutdown"
            : "管理状態未指定"}
      </div>
      <div>
        {"Speed " +
          (p.speed ? (p.speed === "auto" ? "auto" : p.speed + " Mbps") : "—") +
          " ／ MTU " +
          (p.mtu || "—")}
      </div>
      <div>IP　{p.addresses.join("、") || "—"}</div>
      <div>
        {[
          "Po " + (p.channel?.replace("port-channel", "") || "—"),
          p.lacp && "LACP " + p.lacp,
          p.peer_link ? "peer-link" : "vPC " + (p.vpc ?? "—"),
        ]
          .filter(Boolean)
          .join(" ／ ")}
      </div>
      <div>Allowed VLAN　{p.allowed || "—"}</div>
      {(p.native || p.access) && (
        <div>
          Native　{p.native ?? "—"}　Access　{p.access ?? "—"}
        </div>
      )}
    </div>
  );
}

function useComparison(plan: PlanView, hostname: string, portsOnly = false) {
  const params = new URLSearchParams({
    plan_id: plan.plan_id,
    generation_id: plan.generation_id,
    hostname,
  });
  if (portsOnly) params.set("ports_only", "true");
  const path = plan.base + "/lab-device-comparison?" + params;
  const [result, set] = useState<{
    path: string;
    value?: Comparison;
    error?: string;
  }>();
  const [version, retry] = useState(0);
  useEffect(() => {
    let live = true;
    set(undefined);
    plan
      .request(path)
      .then((v: Comparison) => {
        if (
          v.hostname !== hostname ||
          v.generation_id !== plan.generation_id ||
          (portsOnly ? v.diff !== null : typeof v.diff !== "string")
        )
          throw Error("計画の機器を選び直してください。");
        if (live) set({ path, value: v });
      })
      .catch((e) => {
        if (live) set({ path, error: e.message });
      });
    return () => {
      live = false;
    };
  }, [path, version]);
  const current = result?.path === path ? result : undefined;
  return {
    value: current?.value,
    notice: current?.error ? (
      <p role="alert">
        {current.error}{" "}
        <button type="button" onClick={() => retry((n) => n + 1)}>
          比較を再取得
        </button>
      </p>
    ) : (
      <p role="status">固定した計画を確認中…</p>
    ),
  };
}

function ConfigExport({ view, hostname }: { view: View; hostname: string }) {
  const [notice, report] = useState("");
  if (!view.text || !view.sha256) return null;
  const text = view.text;
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      report("確認用 Config をコピーしました。");
    } catch {
      report("コピーできませんでした。ダウンロードをご利用ください。");
    }
  }
  function save() {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
    link.download = hostname.replace(/[^a-zA-Z0-9_.-]/g, "_") + ".preview.txt";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }
  return <>
    <p>起動には配布ファイルを使用してください。</p>
    <small style={{overflowWrap: "anywhere"}}>確認用 Config の SHA-256　{view.sha256}</small>
    <div className="lab-review-tabs">
      <button type="button" onClick={copy}>確認用 Config をコピー</button>
      <button type="button" onClick={save}>確認用 Config をダウンロード</button>
    </div>
    {notice && <p role="status">{notice}</p>}
  </>;
}

export function ConfigReview({
  plan,
  hostname,
}: {
  plan: PlanView;
  hostname: string;
}) {
  const { value: v, notice } = useComparison(plan, hostname);
  const [tab, select] = useState("差分比較");
  if (!v || v.diff === null) return notice;
  const mode = !v.source && tab === "収集元" ? "Lab 生成後" : tab;
  return (
    <section className="lab-config-review" aria-label="機器別 Config 比較">
      <strong>
        {hostname} ／ 生成世代 {v.generation_id}
      </strong>
      <p>
        管理 IP　{v.source_ip || "収集元なし"} → {v.lab_ip}
      </p>
      {!v.source && <p>追加機器です。生成した設定を追加行として表示します。</p>}
      <div className="lab-review-tabs">
        {["差分比較", "収集元", "Lab 生成後"].map((t) => (
          <button
            type="button"
            key={t}
            disabled={t === "収集元" && !v.source}
            aria-pressed={mode === t}
            onClick={() => select(t)}
          >
            {t}
          </button>
        ))}
      </div>
      <small>秘密値を除去した表示用 Config です。</small>
      {mode === "Lab 生成後" && <ConfigExport key={v.generation_id + hostname} hostname={hostname} view={v.generated} />}
      {mode === "差分比較" ? (
        <ConfigDiff
          key={hostname}
          diff={v.diff}
          leftLabel="元 Config（収集元）"
          rightLabel="変換後 Config（Lab）"
          shortLabels={["元", "変換後"]}
          emptyMessage="元 Config と変換後 Config に表示上の差分はありません。"
        />
      ) : (
        <pre tabIndex={0}>
          {mode === "収集元" ? v.source?.text : v.generated.text}
        </pre>
      )}
    </section>
  );
}

type ConfigChange = {
  hostname: string;
  status: "ADDED" | "CHANGED" | "REMOVED" | "UNCHANGED";
  raw_changed: boolean;
  truncated: boolean;
  diff: string;
};

const generationStatus = {
  ADDED: "追加",
  CHANGED: "変更",
  REMOVED: "削除",
  UNCHANGED: "変更なし",
};

export function LabConfigChanges({
  plan,
  configs,
  hasPrevious,
  comparison = false,
}: {
  plan: PlanView;
  configs: ConfigChange[];
  hasPrevious: boolean;
  comparison?: boolean;
}) {
  const [selected, select] = useState("");
  if (!configs.length) return null;
  return (
    <section className="lab-config-changes" aria-label="変換 Config の比較">
      <h3>変換 Config の比較</h3>
      <p>{comparison ? "機器を選ぶと、比較元と比較先の生成 Config を左右に表示します。" :
        "機器を選ぶと、収集元の設定とラボ用の起動時 Config を比較できます。"}</p>
      {configs.map((item) => {
        const { hostname, status } = item;
        const removed = status === "REMOVED";
        const open = selected === hostname;
        return (
          <div className="lab-config-device" key={hostname}>
            <button
              type="button"
              aria-expanded={open}
              onClick={() => select(open ? "" : hostname)}
            >
              <strong>{hostname}</strong>
              <span>
                {hasPrevious
                  ? `${comparison ? "比較元" : "前回生成"}からの変更　${generationStatus[status]}`
                  : "初回生成"}
              </span>
              {item.truncated && <span>生成差分の表示上限を超過</span>}
            </button>
            {open && (
              <>
                {comparison ? null : removed ? (
                  <p>
                    今回の生成対象外です。前回の生成から削除された行を表示します。
                  </p>
                ) : (
                  <ConfigReview plan={plan} hostname={hostname} />
                )}
                <GenerationDiff item={item} hasPrevious={hasPrevious} comparison={comparison} />
              </>
            )}
          </div>
        );
      })}
    </section>
  );
}

function GenerationDiff({
  item,
  hasPrevious,
  comparison,
}: {
  item: ConfigChange;
  hasPrevious: boolean;
  comparison: boolean;
}) {
  const [open, setOpen] = useState(comparison || item.status === "REMOVED");
  return (
    <details
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>
        {comparison ? "選択した 2 世代の生成 Config の差分" : hasPrevious
          ? "前回と今回の生成 Config の差分"
          : "初回生成の差分（全行を追加として表示）"}
        {item.raw_changed && hasPrevious && "（原文変更あり）"}
      </summary>
      {open && (
        <>
          {item.truncated && (
            <p role="alert">
              差分の表示上限を超えています。表示範囲だけで変更の有無を判断しないでください。
            </p>
          )}
          <ConfigDiff
            diff={item.diff}
            leftLabel={comparison ? "比較元の生成 Config" : hasPrevious ? "前回の生成 Config" : "生成前（なし）"}
            rightLabel={comparison ? "比較先の生成 Config" : "今回の生成 Config"}
            shortLabels={comparison ? ["元","先"] : [hasPrevious ? "前回" : "生成前", "今回"]}
            emptyMessage={
              item.truncated
                ? "表示できる範囲がありません。"
                : "秘密値を除去した生成 Config に表示上の差分はありません。"
            }
          />
        </>
      )}
    </details>
  );
}

type EdgeInfo = {
  source_host: string;
  target_host: string;
  source_interface: string;
  target_interface: string;
};
function PortComparison({
  plan,
  host,
  port,
  observation,
}: {
  plan: PlanView;
  host: string;
  port: string;
  observation?: any;
}) {
  const { value: v, notice } = useComparison(plan, host, true);
  const key = canonicalPort(port);
  const actual = observation?.interfaces?.[key];
  return (
    <div>
      <strong>
        {host}　{port}
      </strong>
      {observation && (
        <p>
          点検時　
          {actual
            ? actual.admin_state +
              " / " +
              actual.operational_state +
              " (" +
              actual.status +
              ")"
            : "未確認"}
          　{observation.completed_at}
        </p>
      )}
      {v ? (
        <>
          {[v.source, v.generated].map((part, i) => (
            <div key={i}>
              <h5>{i ? "生成後" : "収集元"}</h5>
              <PortDetails port={part?.ports.find((p) => p.port === key)} />
            </div>
          ))}
        </>
      ) : (
        notice
      )}
    </div>
  );
}
const linkNames: Record<string, string> = {
  MATCH: "一致",
  CONFLICT: "競合",
  NOT_OBSERVED: "観測なし",
  ONE_WAY: "片方向",
  UNKNOWN: "判定不能",
  EXTRA: "計画外",
};
function pairKey(host: string, port: string, other: string, remote: string) {
  return JSON.stringify(
    [
      [host, canonicalPort(port)],
      [other, canonicalPort(remote)],
    ].sort((a, b) => a[0].localeCompare(b[0]) || a[1].localeCompare(b[1])),
  );
}
export function ReviewDiagram({
  addresses,
  model,
  runtime,
  plan,
  hosts,
  inspection,
  onSelect,
  children,
}: {
  runtime?: any;
  addresses?: Record<string, string>;
  model: any;
  plan: PlanView;
  hosts: string[];
  inspection?: any;
  onSelect?: (host: string) => void;
  children?: React.ReactNode;
}) {
  const [host, pick] = useState("");
  const [edge, line] = useState<EdgeInfo>();
  const [showAddresses, toggleAddresses] = useState(false);
  const [open, expand] = useState(false);
  const links = new Map<string, string>();
  for (const l of inspection?.links || [])
    links.set(pairKey(l.left[0], l.left[1], l.right[0], l.right[1]), l.status);
  const status = (e: EdgeInfo) =>
    e.source_host && e.target_host && e.source_interface && e.target_interface
      ? links.get(
          pairKey(
            e.source_host,
            e.source_interface,
            e.target_host,
            e.target_interface,
          ),
        )
      : undefined;
  const observed = new Map<string, any>(
    (runtime?.nodes ?? []).map((n: any) => [n.hostname, n]),
  );
  const missing = new Set(runtime?.missing_nodes);
  function state(h: string) {
    const n = observed.get(h);
    if (!n) return missing.has(h) ? "未検出" : "対象外";
    if (n.state === "running" && n.management_ip_matches === false)
      return "IP 要確認";
    if (n.health === "unhealthy") return "異常";
    return n.state === "running"
      ? "稼働中"
      : n.state === "exited"
        ? "停止中"
        : n.state;
  }
  const node = observed.get(host);
  const use = runtime?.usage?.find(
    (u: any) => u.container_id === node?.container_id,
  );
  const seconds = runtime?.uptime_seconds?.[node?.container_id];
  const mapped = model && {
    ...model,
    nodes: model.nodes.map((n: any) =>
      n.data.kind === "device"
        ? {
            ...n,
            data: {
              ...n.data,
              ...(runtime || (showAddresses && addresses?.[n.data.hostname])
                ? {
                    label: (
                      <>
                        {n.data.label}
                        <small style={{ display: "block", fontSize: 12 }}>
                          {runtime && state(n.data.hostname)}{" "}
                          {showAddresses && addresses?.[n.data.hostname]}
                        </small>
                      </>
                    ),
                  }
                : {}),
              picked:
                host === n.data.hostname ||
                (!!edge &&
                  [edge.source_host, edge.target_host].includes(
                    n.data.hostname,
                  )),
            },
          }
        : n,
    ),
    edges: model.edges.map((e: any) => {
      const s = status(e.data);
      return !s
        ? e
        : {
            ...e,
            data: {
              ...e.data,
              stroke:
                s === "MATCH"
                  ? "#087648"
                  : s === "CONFLICT"
                    ? "#be2525"
                    : s === "UNKNOWN"
                      ? "#8294a9"
                      : "#a05d00",
              width: 3,
            },
          };
    }),
  };
  function select(h: string) {
    pick(h);
    line(undefined);
    expand(false);
    onSelect?.(h);
  }
  function chooseEdge(data?: EdgeInfo) {
    select("");
    line(data);
  }
  const choices = (model?.edges || [])
    .map((e: any) => e.data as EdgeInfo)
    .filter(
      (e: EdgeInfo) =>
        e.source_host &&
        e.target_host &&
        e.source_interface &&
        e.target_interface,
    );
  return (
    <div className="lab-plan-review">
      {mapped && (
        <>
          <p>機器を選ぶと詳細、線を選ぶと両端のポート設定を確認できます。</p>
          {addresses && (
            <label>
              <input
                type="checkbox"
                checked={showAddresses}
                onChange={(e) => toggleAddresses(e.target.checked)}
              />
              構成図に管理 IP を表示
            </label>
          )}
          <TopologyCanvas
            model={mapped}
            onHost={select}
            onLink={(e) => chooseEdge(e.data)}
          />
        </>
      )}
      <div className="lab-review-tabs">
        <label>
          機器の詳細　
          <select
            aria-label="機器の詳細"
            value={host}
            onChange={(e) => select(e.target.value)}
          >
            <option value="">機器を選択</option>
            {Array.from(
              new Set([
                ...hosts,
                ...(model?.nodes || [])
                  .filter((n: any) => n.data.kind === "device")
                  .map((n: any) => String(n.data.hostname)),
              ]),
            ).map((h) => (
              <option key={h}>{h}</option>
            ))}
          </select>
        </label>
        {choices.length > 0 && (
          <label>
            結線の詳細　
            <select
              aria-label="結線の詳細"
              value={choices.findIndex(
                (c: EdgeInfo) =>
                  edge &&
                  c.source_host === edge.source_host &&
                  c.target_host === edge.target_host &&
                  c.source_interface === edge.source_interface &&
                  c.target_interface === edge.target_interface,
              )}
              onChange={(e) => chooseEdge(choices[Number(e.target.value)])}
            >
              <option value="-1">結線を選択</option>
              {choices.map((c: EdgeInfo, i: number) => (
                <option key={i} value={i}>
                  {c.source_host} {c.source_interface} ↔ {c.target_host}{" "}
                  {c.target_interface}
                </option>
              ))}
            </select>
          </label>
        )}
        {host && plan.plan_id && hosts.includes(host) && (
          <button type="button" onClick={() => expand(!open)}>
            {open ? "Config 比較を閉じる" : "収集元と生成後を比較"}
          </button>
        )}
        {host && plan.plan_id && !hosts.includes(host) && (
          <span>台帳外のノードです。Config 比較は対象外です。</span>
        )}
      </div>
      {runtime && host && (
        <section
          aria-label="選択した機器の稼働記録"
          style={{ overflowWrap: "anywhere" }}
        >
          <strong>
            {host}　{state(host)}
          </strong>
          {node && (
            <>
              <p>
                管理 IP　予定 {node.management_ip ?? "指定なし"} ／ 実測{" "}
                {node.networks.flatMap((n: any) => n.addresses).join(", ") ||
                  "未取得"}
                （SSH 接続は未確認）
              </p>
              <p>
                CPU ／ メモリ　{use ? use.cpu + " ／ " + use.memory : "未取得"}
                　稼働時間{" "}
                {seconds == null ? "未取得" : Math.floor(seconds / 60) + " 分"}
                　Health {node.health}
              </p>
              <p>
                Image　{node.image} ／ {node.image_id}
              </p>
            </>
          )}
        </section>
      )}
      {children}
      {host && open && hosts.includes(host) && (
        <ConfigReview plan={plan} hostname={host} />
      )}
      {edge && !plan.plan_id && (
        <p>
          {edge.source_host} {edge.source_interface} ↔ {edge.target_host}{" "}
          {edge.target_interface}
        </p>
      )}
      {edge && plan.plan_id && (
        <section aria-label="生成結線の両端">
          <h4>
            結線の詳細　
            {inspection &&
              "LLDP " + (linkNames[status(edge) || ""] || "未確認")}
          </h4>
          <div className="lab-link-ends">
            {[
              [edge.source_host, edge.source_interface],
              [edge.target_host, edge.target_interface],
            ].map(([h, p], i) =>
              h && p && hosts.includes(h) ? (
                <PortComparison
                  key={i}
                  plan={plan}
                  host={h}
                  port={p}
                  observation={inspection?.nodes[h]}
                />
              ) : (
                <p key={i}>
                  {h} {p}　設定の照合対象外
                </p>
              ),
            )}
          </div>
        </section>
      )}
    </div>
  );
}
