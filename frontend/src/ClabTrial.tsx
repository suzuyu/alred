import React, { useEffect, useState, useRef } from "react";
import { LabCompositionCanvas } from "./LabCompositionCanvas";
import type { ReactFlowInstance } from "@xyflow/react";
import { Alert } from "@patternfly/react-core";

import { trialTitles as titles } from "./jobKinds";
export { titles };
const tests: Record<string, string> = {
  linux: "Linux 2 台を直結し、left から right へ ping を 3 回送ります。",
  image:
    "保管済み Linux Image を転送して SHA256 を照合し、Linux 2 台で ping を 3 回送ります。",
  boot: "N9Kv 1 台で KVM の使用と NX-OS の show version 応答を確認します。データリンクの試験はありません。",
  link: "N9Kv 2 台で KVM、NX-OS、Ethernet1/1 の状態と LLDP による相互認識を確認し、固定 MAC と静的 ARP を使って nx1 から nx2 に ping を 3 回送ります。",
  l2: "N9Kv の KVM、NX-OS、VLAN 100 とポートの状態を確認し、両端の Linux 間で ping を 3 回送ります。",
};
function Diagram({
  view,
  phase,
  guests,
}: {
  view: any;
  phase?: string;
  guests?: Record<string, string>;
}) {
  const [wide, expand] = useState(false),
    [selected, pick] = useState(""),
    [pos, move] = useState<Record<string, { x: number; y: number }>>({});
  const flow = useRef<ReactFlowInstance | null>(null);
  const names = Object.keys(view.topology.nodes);
  if (names.includes("right"))
    names.push(...names.splice(names.indexOf("right"), 1));
  const done = phase === "removed",
    running = ["running", "checking", "sending", "tested"].includes(
      phase || "",
    );
  const nodes = names.map((id, i) => {
    const nx = id.startsWith("nx");
    const label = done
      ? "撤去済み"
      : phase === "stopped"
        ? "停止済み"
        : phase === "booting"
          ? guests?.[id] || "起動中"
          : running
            ? "起動済み"
            : phase === "starting"
              ? "起動中"
              : phase === "transferring" || phase === "prepared"
                ? "起動前"
                : phase === "stopping"
                  ? "停止中"
                  : phase === "removing"
                    ? "撤去中"
                    : phase
                      ? "記録を確認"
                      : "予定";
    const color =
      running || label === "確認済み"
        ? "#00835e"
        : phase && !done
          ? "#a15c00"
          : "#0672ce";
    return {
      id,
      position: pos[id] || { x: i * 310, y: 0 },
      type: "networkSwitch",
      data: {
        label: (
          <>
            <b>{id}</b>
            <br />
            {nx ? "N9Kv" : "Linux"}
            <br />
            {label}
            {view.topology.nodes[id]["mgmt-ipv4"] && (
              <>
                <br />
                {view.topology.nodes[id]["mgmt-ipv4"]}
              </>
            )}
          </>
        ),
      },
      style: {
        background:
          "var(--pf-t--global--background--color--primary--default, white)",
        border: "2px solid " + color,
        width: 132,
        boxShadow: selected === id ? "0 0 0 3px #73bcf7" : undefined,
      },
    };
  });
  const edges = view.topology.links.map(({ endpoints: [a, b] }: any) => ({
    id: a + " ↔ " + b,
    source: a.split(":")[0],
    target: b.split(":")[0],
    sourceHandle: "right",
    targetHandle: "left",
    label: a.split(":")[1] + " ↔ " + b.split(":")[1],
    animated: phase === "sending",
    style: {
      stroke: selected === a + " ↔ " + b ? "#06c" : "#677686",
      strokeWidth: 2,
    },
  }));
  function choose(id: string) {
    pick(id);
    if (names.includes(id))
      flow.current?.fitView({ nodes: [{ id }], duration: 250 });
  }
  const node = view.topology.nodes[selected];
  return (
    <div
      className={wide ? "lab-composition is-wide" : "lab-composition"}
      onKeyDown={(e) => {
        if (e.key === "Escape") expand(false);
      }}
    >
      <div className="composition-tools">
        <b>{phase ? "試験構成図" : "生成予定図"}</b>
        <button type="button" onClick={() => expand(!wide)}>
          {wide ? "全画面を終了" : "全画面"}
        </button>
        <button
          type="button"
          onClick={() => {
            move({});
            pick("");
            requestAnimationFrame(() => flow.current?.fitView());
          }}
        >
          配置を戻す
        </button>
        <small>機器をドラッグして移動できます。構成は変わりません。</small>
      </div>
      <div className={"composition-grid" + (selected ? " with-info" : "")}>
        <div>
          <strong>機器・リンク</strong>
          <div className="composition-list">
            {[...names, ...edges.map((e: any) => e.id)].map((id) => (
              <button
                key={id}
                type="button"
                aria-pressed={id === selected}
                onClick={() => choose(id)}
              >
                {id}
              </button>
            ))}
          </div>
        </div>
        <div className="composition-canvas" aria-label="動作試験の構成図">
          <LabCompositionCanvas
            key={String(wide)}
            nodes={nodes}
            edges={edges}
            onInit={(i) => {
              flow.current = i;
            }}
            onNodeClick={(_, n) => pick(n.id)}
            onPaneClick={() => pick("")}
            onEdgeClick={(_, e) => pick(e.id)}
            onNodesChange={(changes) => {
              for (const c of changes)
                if (c.type === "position" && c.position) {
                  const p = c.position;
                  move((old) => ({ ...old, [c.id]: p }));
                }
            }}
          />
        </div>
        {selected && (
          <div className="device-info">
            <b>{selected}</b>
            {node ? (
              <>
                <p>
                  {node.kind} ／ {node["mgmt-ipv4"] || "管理接続なし"}
                </p>
                <code>{node.image}</code>
                <pre>{view.configs[selected]}</pre>
              </>
            ) : (
              <p>データ用の直結リンク</p>
            )}
            <button type="button" onClick={() => pick("")}>
              詳細を閉じる
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
export function TrialView({
  view,
  phase,
  guests,
}: {
  view: any;
  phase?: string;
  guests?: Record<string, string>;
}) {
  const [tab, change] = useState("構成図");
  const r = view.resources;
  const external = Object.values<any>(view.topology.nodes).some(
    (n) => n["mgmt-ipv4"],
  );
  return (
    <div className="lab-composition">
      <div className="composition-tools">
        {[
          "構成図",
          "Containerlab YAML",
          "Config",
          "試験内容",
          "必要リソース",
        ].map((t) => (
          <button
            key={t}
            type="button"
            aria-pressed={t === tab}
            onClick={() => change(t)}
          >
            {t}
          </button>
        ))}
      </div>
      {tab === "構成図" ? (
        <Diagram view={view} phase={phase} guests={guests} />
      ) : tab === "Containerlab YAML" ? (
        <>
          <p>
            各 image の上に元の TAG
            をコメントで表示します。実行時は同じ内容を使えるように SHA256
            で固定します。
          </p>
          <p>
            {external
              ? "mgmt は登録済みの共有管理網です。mgmt-ipv4 は試験中だけ予約します。external-access を無効にしても同じ LAN からは接続できる場合があります。"
              : "mgmt は試験専用の管理ネットワークです。外部アクセスを無効にし、各ノードは network-mode: none で管理 IP を持ちません。"}
          </p>
          <pre>{view.yaml}</pre>
        </>
      ) : tab === "Config" ? (
        <>
          {Object.entries<string>(view.configs).map(([id, txt]) => (
            <div key={id}>
              <b>startup-config/{id}_run.txt</b>
              <pre>{txt}</pre>
            </div>
          ))}
          {view.topology.nodes.left && (
            <p>
              Linux の起動後に eth1 を設定します。left は 192.0.2.1/30、right は
              192.0.2.2/30 です。
            </p>
          )}
        </>
      ) : tab === "試験内容" ? (
        <>
          <p>{tests[view.pattern]}</p>
          {!external && ["link", "l2"].includes(view.pattern) && (
            <p>
              N9Kv コンテナ内に起動用のダミー eth0 を作成します。IP
              は設定せず、停止状態のまま外部に接続しません。
            </p>
          )}
          <p>
            {external
              ? "Alred から各管理 IP に ping を 3 回送ります。すべての応答が必要です。"
              : "外部接続と管理 IP は使いません。"}
            {view.pattern !== "boot" && "3 回とも応答が必要です。"}
            起動・検証・停止・撤去の全工程を確認すると合格です。結果が不明な場合は履歴から照会してください。
          </p>
        </>
      ) : (
        <p>
          目安　{r.cpu} vCPU ／ メモリ {r.memory_mib} MiB ／ Docker{" "}
          {r.docker_bytes / 2 ** 30} GiB ／ 作業先 {r.execution_bytes / 2 ** 30}{" "}
          GiB ／ KVM {r.kvm ? "必須" : "不要"}。Image
          導入時の空き容量は別途確認します。
        </p>
      )}
    </div>
  );
}
export function TrialPicker({
  server,
  project,
  get,
  onChange,
  busy,
}: {
  server: any;
  project: string;
  get: (path: string) => Promise<any>;
  onChange: (v: any) => void;
  busy: boolean;
}) {
  const [pattern, set] = useState("linux"),
    [external, setExternal] = useState(""),
    [method, mode] = useState("installed"),
    [linuxMethod, modeLinux] = useState("installed"),
    [choice, select] = useState(""),
    [linuxChoice, selectLinux] = useState(""),
    [cpu, setCpu] = useState(""),
    [memory, setMemory] = useState(""),
    [view, show] = useState<any>(),
    [error, fail] = useState(""),
    [refresh, reload] = useState(0);
  const nx = !["linux", "image"].includes(pattern);
  const ssh = server.transport === "ssh";
  const invalid = [cpu, memory].some(
    (v) => v !== "" && (!/^[1-9][0-9]*$/.test(v) || Number(v) > 2147483647),
  );
  const query = new URLSearchParams({
    server: server.id,
    ...(external ? { external_network: external } : {}),
    project,
    pattern,
    method,
    ...(choice ? { choice } : {}),
    ...(pattern === "l2"
      ? {
          linux_method: linuxMethod,
          ...(linuxChoice ? { linux_choice: linuxChoice } : {}),
        }
      : {}),
    ...(cpu ? { cpu } : {}),
    ...(memory ? { memory_mib: memory } : {}),
  }).toString();
  function reset() {
    onChange(null);
    show(null);
    select("");
    selectLinux("");
    fail("");
    setCpu("");
    setMemory("");
  }
  useEffect(() => {
    let active = true;
    onChange(null);
    fail("");
    show(null);
    if (invalid) return;
    const timer = window.setTimeout(
      () => {
        get("admin/clab-trials?" + query)
          .then((v) => {
            if (active) {
              show(v);
              onChange(v);
            }
          })
          .catch((e) => {
            if (active) fail(e.message);
          });
      },
      cpu || memory ? 200 : 0,
    );
    return () => {
      window.clearTimeout(timer);
      active = false;
    };
  }, [query, refresh]);
  function imageRow(linuxPair: boolean) {
    const title = linuxPair || !nx ? "Linux" : "N9Kv";
    const item = linuxPair ? view.selected.linux : view.selected;
    const candidates = linuxPair ? view.linux_choices : view.choices;
    const action = linuxPair ? linuxMethod : method;
    const bytes = action === "missing" && item.present ? 0 : item.size;
    return (
      <div className="trial-role">
        <div className="composition-fields">
          <label>
            {title} Image{linuxPair ? "（left・right 共通）" : ""}
            <select
              value={item.key}
              onChange={(e) => {
                onChange(null);
                if (linuxPair) selectLinux(e.target.value);
                else {
                  select(e.target.value);
                  setCpu("");
                  setMemory("");
                }
              }}
            >
              {candidates.map((c: any) => (
                <option key={c.key} value={c.key}>
                  {c.reference} {c.archive?.slice(0, 10)}
                </option>
              ))}
            </select>
          </label>
          {nx && ssh && (
            <label>
              {title} の準備方法
              <select
                value={action}
                onChange={(e) => {
                  onChange(null);
                  if (linuxPair) {
                    selectLinux("");
                    modeLinux(e.target.value);
                  } else {
                    select("");
                    mode(e.target.value);
                    setCpu("");
                    setMemory("");
                  }
                }}
              >
                <option value="installed">導入済みを使用</option>
                <option value="missing">不足時のみ転送・導入</option>
                <option value="transfer">毎回転送・照合し、不足時に導入</option>
              </select>
            </label>
          )}
        </div>
        {linuxPair && (
          <small>
            left と right には同じ Image を使います。承認済みの
            network-multitool のみ選択できます。
          </small>
        )}
        {item.blocked ? (
          <Alert isInline variant="warning" title={item.blocked} />
        ) : (
          <small>
            {item.present
              ? "導入済み"
              : item.archive
                ? "導入予定（試験後も保持）"
                : "起動前に再照合"}
            {bytes
              ? "　転送 " +
                (bytes / 2 ** 20).toFixed(1) +
                " MiB ／ 100 Mbps の場合は約 " +
                Math.ceil((bytes * 8) / 100000000) +
                " 秒（照合・導入時間を除く）"
              : "　転送なし"}
          </small>
        )}
      </div>
    );
  }
  return (
    <fieldset disabled={busy} className="lab-composition">
      <legend>Containerlab の動作試験</legend>
      <div className="composition-fields">
        <label>
          試験パターン
          <select
            id="clab-trial-pattern"
            value={pattern}
            onChange={(e) => {
              const value = e.target.value;
              reset();
              set(value);
              setExternal("");
              modeLinux(value === "l2" && ssh ? "missing" : "installed");
              mode(
                value === "image"
                  ? "transfer"
                  : value === "linux" || !ssh
                    ? "installed"
                    : "missing",
              );
            }}
          >
            {Object.entries(titles).map(([id, title]) => (
              <option key={id} value={id}>
                {title}
              </option>
            ))}
          </select>
        </label>
        {ssh &&
          ["linux", "boot", "l2"].includes(pattern) &&
          (!!view?.networks?.length || !!external) && (
            <label>
              試験の管理接続
              <select
                value={external}
                onChange={(e) => {
                  onChange(null);
                  setExternal(e.target.value);
                }}
              >
                <option value="">隔離（既定）</option>
                {(view?.networks || [external]).map((n: string) => (
                  <option key={n} value={n}>
                    外部　{n}
                  </option>
                ))}
              </select>
            </label>
          )}
        <button
          type="button"
          onClick={() => {
            reset();
            reload(refresh + 1);
          }}
        >
          候補を更新
        </button>
      </div>
      {nx && (
        <details className="trial-allocation">
          <summary>
            N9Kv 1 台の割り当て
            {view?.selected.allocation &&
              "　" +
                view.selected.allocation.cpu +
                " vCPU ／ " +
                view.selected.allocation.memory_mib +
                " MiB"}
            （今回のみ変更）
          </summary>
          <p>
            空欄では「仮想ラボ設定」の Image
            別設定、共通設定の順に使用します。選択する N9Kv Image
            や準備方法を変えると入力をリセットします。
          </p>
          <div className="composition-fields">
            <label>
              今回の vCPU
              <input
                inputMode="numeric"
                maxLength={10}
                value={cpu}
                onChange={(e) => {
                  onChange(null);
                  setCpu(e.target.value);
                }}
              />
            </label>
            <label>
              今回のメモリ（MiB）
              <input
                inputMode="numeric"
                maxLength={10}
                value={memory}
                onChange={(e) => {
                  onChange(null);
                  setMemory(e.target.value);
                }}
              />
            </label>
          </div>
          {view?.selected.sources && (
            <p>
              vCPU は {view.selected.sources.cpu}、メモリは{" "}
              {view.selected.sources.memory_mib} を使用します。
            </p>
          )}
        </details>
      )}
      {invalid ? (
        <Alert
          isInline
          variant="warning"
          title="1 ～ 2147483647 の整数を入力してください。"
        />
      ) : error ? (
        <Alert isInline variant="warning" title={error} />
      ) : view ? (
        <>
          {imageRow(false)}
          {pattern === "l2" && imageRow(true)}
          <p>
            <strong>目安　{view.patterns[pattern][2]}</strong>　{tests[pattern]}
          </p>
          {view.selected.external && (
            <Alert isInline variant="warning" title="外部管理網に接続します">
              <p>外部通信の自動許可　{view.selected.external.profile?.external_access ? "オン。SSH 以外も対象です。共有 Bridge への影響と接続元を確認してください。" : "オフ"}</p>
              {view.selected.external.profile?.docker_id === "auto" && (
                <p>初回起動時に Containerlab が共有網を作成します。管理回線への影響を確認してください。</p>
              )}
              {Object.entries<string>(view.selected.external.assignments).map(
                ([h, ip]) => (
                  <div key={h}>
                    {h}　{ip}
                  </div>
                ),
              )}
              Alred から各管理 IP へ ping を 3
              回送ります。機器の管理サービスにアクセスできるため、接続元を制限した試験用
              LAN で実施してください。撤去時も共有網は維持します。
            </Alert>
          )}
          <TrialView view={view} />
        </>
      ) : (
        <p role="status">試験の構成を読み込み中…</p>
      )}
    </fieldset>
  );
}
