import { LabRoute, StaticRoutes, invalidRoutes, routeDraft, routeCSV } from "./LabRoute";
import React, { useEffect, useState } from "react";
import type { APIError } from "./api-response";
import { headers, quoted, workerName } from "./LabEndpoints";

type Hint = { prefix: string; gateway: string; ip: string };
type Vlan = { vlan: number; vrf: string; ipv4: Hint[]; ipv6: Hint[] };
type Pair = { left: string; right: string; vpc: number; vlans: Vlan[] };
type Choices = { pairs: Pair[]; reasons: string[] };
export type Server = {
  name: string;
  kind: "linux" | "control-plane" | "worker";
};
export type Append = (
  key: string,
  header: string,
  line: string,
  row: Record<string, string>,
  share?: boolean,
) => void;
export const serverName = (server: Server) =>
  server.kind === "linux" ? server.name : server.name + "-" + server.kind;

// A visual projection only. The existing CSV parser validates the generation.
export function plottedServers(endpoints: Record<string, string> = {}) {
  const result: {
    id: string;
    key: string;
    index: number;
    name: string;
    row: Record<string, string>;
  }[] = [];
  for (const key of ["linux_csv", "kind_cluster_csv"]) {
    const [head, ...lines] = (endpoints[key] || "").split(/\r?\n/);
    const fields = head.replaceAll('"', "").split(",");
    lines.forEach((line, index) => {
      if (!line.trim()) return;
      const cells = line
        .split(",")
        .map((v) => v.trim().replace(/^"([^"]*)"$/, "$1"));
      if (cells.length !== fields.length) return;
      const row = Object.fromEntries(fields.map((k, i) => [k, cells[i]]));
      if (!row.hostname || !row.LEAF1 || !row.LEAF2) return;
      result.push({
        id: "server:" + key + ":" + index,
        key,
        index: index + 1,
        name: row.cluster ? row.cluster + "-" + row.hostname : row.hostname,
        row,
      });
    });
  }
  return result;
}

type Row = Record<string, string>;
type Target = ReturnType<typeof plottedServers>[number];

// Keep the original row order, optional routes and other endpoints intact.
export function attachmentCSV(csv: string, target: Target, values?: Row) {
  const newline = csv.includes("\r\n") ? "\r\n" : "\n";
  const lines = csv.split(newline);
  if (!values) {
    lines.splice(target.index, 1);
    return lines.join(newline);
  }
  const fields = lines[0].replaceAll('"', "").split(",");
  const extra = ["IP_CIDR", "DEF_GW", "IPV6_CIDR", "DEF_GW6", "SET_DEFAULT_ROUTE", "ROUTES4", "ROUTES6"].filter(
    (k) => (values[k] || (k === "ROUTES4" && values.ROUTES6)) && !fields.includes(k),
  );
  if (extra.length) {
    lines[0] += "," + extra.join(",");
    for (let i = 1; i < lines.length; i++)
      if (lines[i].trim()) lines[i] += ",".repeat(extra.length);
  }
  const updated = { ...target.row, ...values };
  lines[target.index] = [...fields, ...extra]
    .map((k) => quoted(updated[k] || ""))
    .join(",");
  return lines.join(newline);
}

function addressHints(vlan: Vlan) {
  return { ipv4: vlan.ipv4[0]?.ip || "", ipv6: vlan.ipv6[0]?.ip || "" };
}

export function LabAttachment({
  editing,
  canShare,
  suspended,
  imageEditor,
  imageBlocked,
  document,
  parameters,
  left,
  right,
  host,
  send,
  server,
  update,
  append,
  taken,
  requiredVlan,
  initialCapacity,
  control,
  workers,
  setWorkers,
  cap,
  validCount,
  member,
  offset,
  staged,
  assigned,
  individual,
  setIndividual,
  back,
}: {
  editing?: Row;
  canShare: boolean;
  suspended: boolean;
  imageEditor: React.ReactNode;
  imageBlocked: boolean;
  workers: string;
  setWorkers: (n: string) => void;
  cap: number;
  validCount: boolean;
  member: string;
  offset: number;
  staged: Record<string, string>[];
  assigned: Record<string, string>[];
  requiredVlan?: string;
  initialCapacity?: number;
  control?: Record<string, string>;
  individual: boolean;
  setIndividual: (value: boolean) => void;
  back: () => void;
  document: string;
  parameters: string;
  left: string;
  right: string;
  host: (id: string) => string;
  send: (input: object, attachments?: boolean) => Promise<Choices>;
  server: Server;
  update: (s: Server) => void;
  append: Append;
  taken: Set<string>;
}) {
  const [custom, setCustom] = useState<ReturnType<typeof routeDraft>>();
  const routes = custom ?? routeDraft(editing ?? control);
  const [share, setShare] = useState(false);
  const [viaLab, route] = useState(editing ? editing.SET_DEFAULT_ROUTE === "true" : true);
  const [replaced, warn] = useState(false);
  const [choices, setChoices] = useState<Choices & { source: Pair[] }>();
  const [pairIdx, pairIndex] = useState(0);
  const [vlanIdx, vlanIndex] = useState(0);
  const [ip, fill] = useState({ ipv4: "", ipv6: "" });
  const [attempt, retry] = useState(0);
  const [ack, confirm] = useState(false);
  const [retrying, setRetrying] = useState(0);
  // Preserve an already loaded form when editing an earlier kind member.
  const pause = suspended && !choices;
  useEffect(() => {
    if (!left || !right || pause) return;
    let active = true;
    setChoices(undefined);
    confirm(false);
    setRetrying(0);
    let timer: number;
    function lookup(retries: number) {
      send({ document, left, right, lab_parameters: parameters }, true)
        .then((value) => {
          if (!active) return;
          const pairs = requiredVlan
            ? value.pairs
                .map((pair) => ({
                  ...pair,
                  vlans: pair.vlans.filter(
                    (v) => String(v.vlan) === requiredVlan,
                  ),
                }))
                .filter((pair) => pair.vlans.length)
            : value.pairs;
          setChoices({
            source: value.pairs,
            pairs,
            reasons:
              requiredVlan && !pairs.length
                ? [
                    initialCapacity !== undefined
                      ? "選択した VLAN の接続候補が変わりました。機器情報で確認してください。"
                      : "同じ VLAN で worker を接続できる別のポートの組がありません。個別設定に切り替えるか、control-plane の接続を見直してください。",
                    ...value.reasons,
                  ]
                : value.reasons,
          });
          const match =
            editing &&
            editing.LEAF1 === host(left) &&
            editing.LEAF2 === host(right)
              ? pairs.findIndex(
                  (p) =>
                    p.left === editing.LEAF1_IF && p.right === editing.LEAF2_IF,
                )
              : -1;
          const ports = pairs[Math.max(0, match)];
          const vi =
            ports?.vlans.findIndex(
              (v) => String(v.vlan) === editing?.VLAN_ID,
            ) ?? -1;
          const network = ports?.vlans[Math.max(0, vi)];
          if (!network) return;
          pairIndex(Math.max(0, match));
          vlanIndex(Math.max(0, vi));
          const gatewayIndex = (
            family: "ipv4" | "ipv6",
            ip?: string,
            gateway?: string,
          ) =>
            !ip || (!gateway && network[family].length === 1)
              ? 0
              : network[family].findIndex((h) => h.gateway === gateway);
          const ipv4 = gatewayIndex("ipv4", editing?.IP_CIDR, editing?.DEF_GW);
          const ipv6 = gatewayIndex(
            "ipv6",
            editing?.IPV6_CIDR,
            editing?.DEF_GW6,
          );
          const restore = editing && vi >= 0 && ipv4 >= 0 && ipv6 >= 0;
          warn(!!editing && (match < 0 || !restore));
          prefix(restore ? { ipv4, ipv6 } : { ipv4: 0, ipv6: 0 });
          fill(
            restore
              ? { ipv4: editing.IP_CIDR || "", ipv6: editing.IPV6_CIDR || "" }
              : addressHints(network),
          );
        })
        .catch((error: APIError) => {
          if (!active) return;
          // Only this candidate lookup is repeatable. Never retry a draft save.
          if (
            error.status === 503 &&
            error.code === "WEBUI_STORAGE_UNAVAILABLE" &&
            error.retryAfter === "1" &&
            retries < 2
          ) {
            setRetrying(retries + 1);
            timer = window.setTimeout(
              () => lookup(retries + 1),
              (retries + 1) * 1000,
            );
            return;
          }
          setChoices({ source: [], pairs: [], reasons: [error.message] });
        });
    }
    timer = window.setTimeout(() => lookup(0), 250);
    return () => {
      window.clearTimeout(timer);
      active = false;
    };
  }, [document, left, right, parameters, attempt, requiredVlan, pause]);
  const pair = choices?.pairs[pairIdx];
  const vlan = pair?.vlans[vlanIdx];
  const candidates = Array.from(new Set((choices?.source ?? []).flatMap(p =>
    p.vlans.filter(v => v.vrf === vlan?.vrf && v.vlan !== vlan?.vlan)
      .flatMap(v => [...v.ipv4, ...v.ipv6].map(h => h.prefix))))).sort().slice(0, 32);
  const linux = server.kind === "linux";
  const name = serverName(server);
  const worker = server.kind === "worker";
  const step = staged.length + 1;
  const total = Number(workers);
  const last = worker && step === total;
  const need = worker ? total - step + 1 : total + 1;
  const capacity =
    requiredVlan && choices
      ? Array.from(new Set(choices.pairs.map((p) => p.vpc))).reduce(
          (sum, id) => {
            const ports = choices.pairs.filter((p) => p.vpc === id);
            return (
              sum +
              Math.min(
                new Set(ports.map((p) => p.left)).size,
                new Set(ports.map((p) => p.right)).size,
              )
            );
          },
          0,
        )
      : initialCapacity;
  const shortage =
    !editing &&
    !linux &&
    !individual &&
    validCount &&
    capacity !== undefined &&
    need > capacity;
  const duplicate =
    (!offset && taken.has(server.name)) ||
    (!linux &&
      ((!offset && taken.has(server.name + "-control-plane")) ||
        (validCount &&
          Array.from({ length: total }, (_, i) =>
            workerName(offset + i + 1),
          ).some((role) => taken.has(server.name + "-" + role)))));
  const badAddress =
    (ip.ipv4.trim() && !/^[0-9.]+\/\d+$/.test(ip.ipv4.trim())) ||
    (ip.ipv6.trim() && !/^[a-fA-F0-9:.]+\/\d+$/.test(ip.ipv6.trim()));
  const repeated =
    !linux &&
    [
      ...assigned.filter((r) => r.cluster === server.name),
      ...(control ? [control] : []),
      ...staged,
    ].some((previous) =>
      [
        [ip.ipv4, previous.IP_CIDR],
        [ip.ipv6, previous.IPV6_CIDR],
      ].some(
        ([next, prev]) =>
          next.trim() &&
          next.trim().split("/")[0].toLowerCase() ===
            prev?.split("/")[0].toLowerCase(),
      ),
    );

  const valid =
    !!editing ||
    (/^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$/.test(server.name) &&
      (linux ? name : server.name + "-control-plane").length <= 63 &&
      !duplicate &&
      (linux || validCount));
  const [idx, prefix] = useState({ ipv4: 0, ipv6: 0 });
  const missingGateway = !!vlan && (
    (!!ip.ipv4.trim() && !vlan.ipv4[idx.ipv4]?.gateway) ||
    (!!ip.ipv6.trim() && !vlan.ipv6[idx.ipv6]?.gateway)
  );
  function selectVlan(next: Vlan) {
    prefix({ ipv4: 0, ipv6: 0 });
    fill(addressHints(next));
    confirm(false);
  }
  function add() {
    if (!pair || !vlan || missingGateway) return;
    const fields = linux ? headers.linux : headers.kind;
    const values: Record<string, string> = {
      cluster: server.name,
      hostname: linux ? server.name : member,
      LEAF1: host(left),
      LEAF1_IF: pair.left,
      LEAF2: host(right),
      LEAF2_IF: pair.right,
      VLAN_ID: String(vlan.vlan),
      ...routeCSV(routes),
      ...(linux ? { SET_DEFAULT_ROUTE: String(viaLab) } : {}),
      IP_CIDR: ip.ipv4.trim(),
      IPV6_CIDR: ip.ipv6.trim(),
      DEF_GW: ip.ipv4.trim() ? vlan.ipv4[idx.ipv4].gateway : "",
      DEF_GW6: ip.ipv6.trim() ? vlan.ipv6[idx.ipv6].gateway : "",
    };
    append(
      linux ? "linux_csv" : "kind_cluster_csv",
      fields.join(","),
      fields.map((f) => quoted(values[f] || "")).join(","),
      values,
      share,
    );
  }
  if (suspended) return null;
  return (
    <div className="server-connect">
      <h4>
        {editing
          ? "接続設定を編集"
          : linux
            ? "Linux サーバーの設定"
            : "kind クラスタの設定"}
        {server.name && " — " + server.name}
        {editing && !linux && " / " + member}
      </h4>
      {editing && (
        <p>
          変更前　{editing.LEAF1} {editing.LEAF1_IF} ／ {editing.LEAF2}{" "}
          {editing.LEAF2_IF}　VLAN {editing.VLAN_ID}　{editing.IP_CIDR}{" "}
          {editing.IPV6_CIDR}
        </p>
      )}
      {!editing && !linux && (
        <>
          <div className="composition-fields">
            <strong>
              {worker ? offset + step + 1 : 1} /{" "}
              {validCount ? offset + total + 1 : "—"}　{member}
            </strong>
            <label>
              {offset ? "追加する worker 台数" : "worker 台数"}
              <input
                type="number"
                min={1}
                max={cap}
                step={1}
                value={workers}
                readOnly={!!staged.length || (worker && !offset)}
                onChange={(e) => {
                  setWorkers(e.target.value);
                  confirm(false);
                }}
              />
            </label>
            {!validCount && (
              <span role="alert">
                {cap
                  ? "worker 台数は 1～" + cap + " の整数で指定してください。"
                  : "追加定義が上限の 1000 行に達しています。"}
              </span>
            )}
            <label>
              接続方法
              <select
                value={individual ? "individual" : "shared"}
                onChange={(e) => setIndividual(e.target.value === "individual")}
              >
                <option value="shared">一括設定（同じ Leaf ペア・VLAN）</option>
                <option value="individual">個別設定（ノードごとに選択）</option>
              </select>
            </label>
            {worker && (!offset || !!staged.length) && (
              <button type="button" onClick={back}>
                {staged.length
                  ? workerName(offset + staged.length) + " に戻る"
                  : "control-plane に戻る"}
              </button>
            )}
          </div>
          {capacity !== undefined && validCount && !individual && (
            <p role={shortage ? "alert" : undefined}>
              一括設定の残り {need} 組 ／ 接続候補 {capacity} 組。
              {shortage &&
                "ポートが不足しています。台数を見直すか、個別設定で他の Leaf を選択してください。"}
            </p>
          )}
          {control && (
            <p>
              control-plane　{control.LEAF1} {control.LEAF1_IF} ／{" "}
              {control.LEAF2} {control.LEAF2_IF}　VLAN {control.VLAN_ID}　
              {control.IP_CIDR} {control.IPV6_CIDR}
            </p>
          )}
          {staged.length > 0 && (
            <details>
              <summary>仮設定済みの worker（{staged.length} 台）</summary>
              {staged.map((w) => (
                <p key={w.hostname}>
                  {w.hostname}　{w.LEAF1} {w.LEAF1_IF} ／ {w.LEAF2} {w.LEAF2_IF}
                  　VLAN {w.VLAN_ID}　{w.IP_CIDR} {w.IPV6_CIDR}
                </p>
              ))}
            </details>
          )}
          <p>
            {!left
              ? member +
                " は自動選択済みです。図で 1 台目の Leaf をクリックしてください。"
              : !right
                ? "次に 2 台目の Leaf をクリックしてください。"
                : "IP の使用可否を確認し、下のボタンで進んでください。"}
            {worker
              ? "仮設定済みのノードは図でクリックして編集できます。"
              : "全ノードを確定するまで下書き・生成には含まれません。"}
          </p>
        </>
      )}
      {!editing && (
        <div className="composition-fields">
          <label>
            {linux ? "Linux 名" : "kind クラスタ名"}
            <input
              readOnly={worker}
              value={server.name}
              placeholder={linux ? "例 app-01" : "例 demo"}
              onChange={(e) => update({ ...server, name: e.target.value })}
            />
          </label>

          {server.name && (linux || validCount) && !valid && (
            <span role="alert">
              {duplicate
                ? "同名の機器があります。"
                : "小文字英字で始まる英数字・ハイフンで、機器名を 63 文字以内にしてください。"}
            </span>
          )}
        </div>
      )}
      {imageEditor}
      {left &&
        right &&
        (!choices ? (
          <p role="status">
            {retrying
              ? "管理データが使用中です。接続候補を自動で再取得しています（" +
                retrying +
                " / 2）。"
              : "両 Leaf の vPC と SVI を照合中…"}
          </p>
        ) : !vlan ? (
          <div role="alert">
            {choices.reasons.join(" ")}{" "}
            <button type="button" onClick={() => retry(attempt + 1)}>
              候補を再取得
            </button>
          </div>
        ) : (
          <>
            {replaced && (
              <p role="alert">
                変更前の接続条件と異なる候補です。ポート・VLAN・IP・Gateway
                を確認してください。
              </p>
            )}
            <div className="composition-fields">
              <label>
                接続ポートの組
                <select
                  value={pairIdx}
                  onChange={(e) => {
                    const n = +e.target.value;
                    pairIndex(n);
                    vlanIndex(0);
                    selectVlan(choices.pairs[n].vlans[0]);
                  }}
                >
                  {choices.pairs.map((p, i) => (
                    <option value={i} key={i}>
                      vPC {p.vpc} · {p.left} ／ {p.right}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                共通 VLAN
                <select
                  value={vlanIdx}
                  onChange={(e) => {
                    const n = +e.target.value;
                    vlanIndex(n);
                    selectVlan(pair.vlans[n]);
                  }}
                >
                  {pair.vlans.map((v, i) => (
                    <option value={i} key={i}>
                      VLAN {v.vlan} · VRF {v.vrf}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            {(["ipv4", "ipv6"] as const).map((f) => {
              const hint = vlan[f][idx[f]];
              if (!hint) return null;
              const label = f === "ipv4" ? "IPv4" : "IPv6";
              return (
                <div className="composition-fields" key={f}>
                  <label>
                    SVI サブネット（{label}）
                    <select
                      value={idx[f]}
                      onChange={(e) => {
                        const n = +e.target.value;
                        prefix({ ...idx, [f]: n });
                        fill({ ...ip, [f]: vlan[f][n].ip });
                        confirm(false);
                      }}
                    >
                      {vlan[f].map((v, i) => (
                        <option key={i} value={i}>
                          {v.prefix}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    サーバー {label} / prefix
                    <input
                      value={ip[f]}
                      onChange={(e) => {
                        fill({ ...ip, [f]: e.target.value });
                        confirm(false);
                      }}
                    />
                  </label>
                  <label>
                    Gateway（{label}）
                    <input value={ip[f].trim() ? hint.gateway : ""} readOnly />
                  </label>
                </div>
              );
            })}
            <p>
              IP
              は設定資料からの候補です。実際の利用状況と予約を確認してください。使用しないアドレスファミリーは空欄にします。
            </p>
            <LabRoute linux={linux} viaLab={viaLab} change={(v) => { route(v); confirm(false); }} />
            <StaticRoutes value={routes} update={(next) => { setCustom(next); confirm(false); }}
              ipv4={ip.ipv4} ipv6={ip.ipv6}
              gateways={[vlan.ipv4[idx.ipv4]?.gateway, vlan.ipv6[idx.ipv6]?.gateway]}
              candidates={candidates}
              note={linux || editing ? "" : worker ? "control-plane の宛先を引き継ぎます。この worker だけ変更できます。" : "新しい worker にもこの宛先を使います。"}>
              {canShare && <label><input type="checkbox" checked={share}
                onChange={(e) => { setShare(e.target.checked); confirm(false); }} />{" "}
                {server.name} の全ノードの静的経路をこの宛先で置き換える（空欄は削除）
              </label>}
            </StaticRoutes>
            {missingGateway && <p role="alert">指定した IP に対応する VLAN Gateway を確認してください。</p>}
            {badAddress && (
              <p role="alert">IP と prefix の形式を確認してください。</p>
            )}
            {repeated && (
              <p role="alert">
                同じクラスタの他のノードと異なる IP を指定してください。
              </p>
            )}
            <label>
              <input
                type="checkbox"
                checked={ack}
                onChange={(e) => confirm(e.target.checked)}
              />{" "}
              指定した IP が使用可能であることを確認した
            </label>
            <button
              type="button"
              disabled={
                !valid ||
                imageBlocked ||
                shortage ||
                missingGateway ||
                invalidRoutes(routes, ip.ipv4, ip.ipv6) ||
                !!badAddress ||
                !!repeated ||
                !ack ||
                (!ip.ipv4.trim() && !ip.ipv6.trim())
              }
              onClick={add}
            >
              {editing
                ? "変更を反映"
                : linux
                  ? "サーバーと結線を確定"
                  : last
                    ? offset
                      ? "worker と結線を追加"
                      : "クラスタと結線を確定"
                    : worker
                      ? workerName(offset + step + 1) + " の接続へ"
                      : "worker の接続へ"}
            </button>
          </>
        ))}
    </div>
  );
}
