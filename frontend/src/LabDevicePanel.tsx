import React, { useState, useEffect } from "react";
import type { Device, Cable } from "./LabComposition";
import type { APIError } from "./api-response";
import {
  canonicalPort,
  PortDetails,
  ConfigReview,
  type Port,
  type PlanView,
} from "./LabReview";
type Network = {
  has_svi: boolean;
  vlan: number;
  name: string | null;
  state: string;
  vrf: string | null;
  ipv4: string[];
  ipv6: string[];
  anycast: boolean;
  pairs: { left: string; right: string; vpc: number }[];
  reasons: string[];
};
type Info = {
  status: "PARSED" | "UNKNOWN";
  domain: string | null;
  peer: string | null;
  virtual: boolean;
  ports: Port[];
  vlans: Network[];
  reasons: string[];
};
export type NetworkStart = {
  peer: string;
  vlan: number;
  capacity: number;
  kind: "linux" | "control-plane";
};
export function useDeviceInfo(
  device: Device | undefined,
  scope: string,
  document: string,
  parameters: string,
  send: (input: object, mode: "device") => Promise<Info>,
) {
  const id = device?.id;
  const reason = !device
    ? ""
    : device.management === "simulation" || device.kind !== "cisco_n9kv"
      ? "模擬機器は結線のみ確認できます。"
      : !device.hostname
        ? "追加機器名を入力してください。"
        : device.config_mode && !device.config
          ? "基本設定・テンプレートの生成前は vPC と SVI を確認できません。"
          : "";
  const previousDevice = React.useRef<string>();
  const [version, refresh] = useState(0);
  const [result, set] = useState<{
    key: string;
    info?: Info;
    error?: string;
    waiting?: boolean;
  }>();
  const key =
    id && !reason
      ? JSON.stringify([scope, id, document, parameters, version])
      : "";
  useEffect(() => {
    const editing = previousDevice.current === id;
    previousDevice.current = id;
    set(undefined);
    if (!key || !id) {
      return;
    }
    let live = true;
    function load(n: number) {
      send({ document, left: id, lab_parameters: parameters }, "device")
        .then((info) => {
          if (live) set({ key, info });
        })
        .catch((err: APIError) => {
          if (!live) return;
          if (
            err.status === 503 &&
            err.code === "WEBUI_STORAGE_UNAVAILABLE" &&
            err.retryAfter === "1" &&
            n < 2
          ) {
            set({ key, waiting: true });
            timer = window.setTimeout(() => load(n + 1), 1000 * (n + 1));
            return;
          }
          set({ key, error: err.message });
        });
    }
    let timer = window.setTimeout(() => load(0), editing ? 300 : 40);
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [key]);
  return {
    ...(result?.key === key ? result : {}),
    reason,
    reload: () => refresh((n) => n + 1),
  };
}
const short = (s: string) =>
  s.replace(/^(?:Ethernet|Et|Eth)1\//i, "Eth1/").replace("port-channel", "Po");
type Props = {
  device: Device;
  added: boolean;
  initialVlan?: number;
  plan?: PlanView;
  remoteLookup: ReturnType<typeof useDeviceInfo>;
  lookup: ReturnType<typeof useDeviceInfo>;
  name: (id: string) => string;
  links: Cable[];
  removed: Set<string>;
  focused: string;
  configured: Record<string, string>;
  attachments: { port: string; name: string; id: string }[];
  select: (id: string) => void;
  focus: (id: string) => void;
  connect: (port: string) => void;
  drop: (l: Cable) => void;
  modify: (l: Cable) => void;
  parallel: (l: Cable) => void;
  launch: (choice: NetworkStart) => void;
  close: () => void;
};
export function LabDevicePanel({
  device: d,
  added,
  lookup,
  remoteLookup,
  initialVlan,
  plan,
  name,
  links,
  removed,
  focused,
  configured,
  attachments,
  select,
  focus,
  connect,
  drop,
  modify,
  parallel,
  launch,
  close,
}: Props) {
  const { info, error, reason, waiting, reload } = lookup;
  const panel = React.useRef<HTMLElement>(null);
  const [tab, show] = useState(initialVlan ? "VLAN・SVI" : "ポート・結線");
  const [filter, search] = useState("");
  const [vlan, choose] = useState<number | undefined>(initialVlan);
  const active = links.find((l) => l.id === focused);
  const ports = info?.ports ?? [];
  const vpc = ports.filter((p) => p.vpc || p.peer_link);
  const parsed = info?.status === "PARSED";
  const hasVpc = parsed && !!(info.domain || info.virtual || vpc.length);
  const hasVlans = parsed && !!info.vlans.length;
  const hasSvi = parsed && info.vlans.some((v) => v.has_svi);
  const tabs = [
    "ポート・結線",
    ...(hasVpc ? ["vPC"] : []),
    ...(hasVlans ? ["VLAN・SVI"] : []),
    ...(plan ? ["Config"] : []),
  ];
  const current = active || !tabs.includes(tab) ? "ポート・結線" : tab;
  React.useLayoutEffect(() => {
    const el = panel.current;
    el?.scrollTo(0, 0);
    if (
      el &&
      vlan !== undefined &&
      current === "VLAN・SVI" &&
      el.getBoundingClientRect().top < 0
    ) {
      el.scrollIntoView({ block: "center" });
    }
  }, [focused, current, vlan]);
  const match = (...fields: (string | number | null | undefined)[]) =>
    fields.join(" ").toLowerCase().includes(filter.trim().toLowerCase());
  const rows = links.map((link) => ({
    link,
    here: link.a.node === d.id ? link.a : link.b,
    remote: link.a.node === d.id ? link.b : link.a,
  }));
  const taken = new Set([
    ...rows
      .filter((r) => !removed.has(r.link.id))
      .map((r) => short(r.here.port)),
    ...attachments.map((a) => short(a.port)),
  ]);
  const prefix = d.kind === "arista_ceos" ? "eth" : "Ethernet1/";
  const unused = Array.from({ length: 64 }, (_, i) => prefix + (i + 1)).filter(
    (p) => !taken.has(short(p)),
  );
  const [from, setFrom] = useState("");
  const startPort =
    unused.includes(from) && !available(from)?.occupied
      ? from
      : unused.find((p) => !available(p)?.occupied) || "";
  const networks =
    info?.vlans.filter((v) =>
      match(v.vlan, v.name, v.vrf, ...v.ipv4, ...v.ipv6),
    ) ?? [];
  const network =
    networks.find((v) => v.vlan === vlan) ??
    (vlan === undefined
      ? (networks.find((v) => v.pairs.length) ?? networks[0])
      : undefined);
  const [limit, more] = useState(50);
  const peer = info?.peer;
  function switchTo(t: string) {
    focus("");
    show(t);
    search("");
    more(50);
  }
  function available(p: string) {
    return ports.find((n) => n.port === p);
  }
  function attach(kind: NetworkStart["kind"]) {
    if (peer && network)
      launch({
        kind,
        peer,
        vlan: network.vlan,
        capacity: network.pairs.length,
      });
  }
  return (
    <aside ref={panel} className="device-info" aria-label="機器情報">
      <div className="device-heading composition-tools">
        <h4>{name(d.id)}</h4>
        <button type="button" onClick={close} aria-label="機器情報を閉じる">
          閉じる
        </button>
      </div>
      <div>
        <div>
          {added ? "追加" : "再現"}機器 ·{" "}
          {d.kind === "arista_ceos" ? "cEOS" : "N9Kv"} · {d.role}
        </div>
        <div>
          Site {d.site || "未所属"} ／ Fabric {d.fabric || "未所属"}
        </div>
        <small>変換前 Config と生成予定の結線 · 稼働未確認</small>
        {peer && (
          <div>
            <button type="button" onClick={() => select(peer)}>
              vPC 対向 {name(peer)}
            </button>
          </div>
        )}
      </div>
      <div role="group" aria-label="機器情報の表示" className="device-tabs">
        {tabs.map((t) => (
          <button
            type="button"
            key={t}
            aria-pressed={current === t}
            onClick={() => switchTo(t)}
          >
            {t === "VLAN・SVI" && !hasSvi ? "VLAN" : t}
          </button>
        ))}
      </div>
      {parsed && (!hasVpc || !hasSvi) && (
        <small>
          変換前 Config に{" "}
          {[!hasVpc && "vPC", !hasSvi && (hasVlans ? "SVI" : "VLAN・SVI")]
            .filter(Boolean)
            .join(" と ")}{" "}
          の設定がありません。
        </small>
      )}
      {reason ? (
        <p>{reason}</p>
      ) : error ? (
        <p role="alert">
          {error}{" "}
          <button type="button" onClick={reload}>
            機器情報を再取得
          </button>
        </p>
      ) : !info ? (
        <p role="status">
          {waiting
            ? "管理データが使用中です。機器情報を再取得しています。"
            : "機器情報を照合中…"}
        </p>
      ) : info.status === "UNKNOWN" ? (
        <p role="alert">
          Config を完全に解析できません。{info.reasons.join(" ")}
        </p>
      ) : null}
      {current === "VLAN・SVI" && vlan !== undefined && info && !network && (
        <p>VLAN {vlan} の該当設定を表示できません。</p>
      )}
      {current === "Config" && plan ? (
        <ConfigReview plan={plan} hostname={d.hostname} />
      ) : current === "ポート・結線" ? (
        <>
          {active && (
            <div className="device-selection">
              <strong>
                {name(active.a.node)} {short(active.a.port)} ↔{" "}
                {name(active.b.node)} {short(active.b.port)}
              </strong>
              <p>変換前 Config の設定値</p>
              {[active.a, active.b].map((end) => {
                const side = end.node === d.id ? lookup : remoteLookup;
                return (
                  <div key={end.node}>
                    <b>
                      {name(end.node)} {short(end.port)}
                    </b>
                    {side.error && (
                      <p role="alert">
                        {side.error}{" "}
                        <button type="button" onClick={side.reload}>
                          再取得
                        </button>
                      </p>
                    )}
                    {side.reason ||
                      (!side.info && !side.error ? (
                        "照合中…"
                      ) : (
                        <PortDetails
                          port={side.info?.ports.find(
                            (p) => p.port === canonicalPort(end.port),
                          )}
                        />
                      ))}
                  </div>
                );
              })}
              <div className="composition-tools">
                {!removed.has(active.id) && (
                  <button type="button" onClick={() => parallel(active)}>
                    並列増設
                  </button>
                )}
                {!active.id.startsWith("base-") && (
                  <button type="button" onClick={() => modify(active)}>
                    両端のポートを編集
                  </button>
                )}
                <button type="button" onClick={() => drop(active)}>
                  {active.id.startsWith("base-")
                    ? removed.has(active.id)
                      ? "結線を復元"
                      : "結線を除外"
                    : "追加結線を削除"}
                </button>
              </div>
            </div>
          )}
          <table>
            <thead>
              <tr>
                <th>自機</th>
                <th>対向・ポート</th>
                <th>構成</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(({ link, here, remote }) => (
                <tr
                  key={link.id}
                  className={focused === link.id ? "marked" : ""}
                >
                  <td>
                    <button
                      aria-pressed={focused === link.id}
                      type="button"
                      onClick={() => focus(link.id)}
                    >
                      {short(here.port)}
                    </button>
                  </td>
                  <td>
                    {name(remote.node)}
                    <br />
                    {short(remote.port)}
                  </td>
                  <td>
                    {removed.has(link.id)
                      ? "除外"
                      : link.id.startsWith("base-")
                        ? "既存"
                        : "追加"}
                  </td>
                </tr>
              ))}
              {attachments.map((x) => (
                <tr key={x.id}>
                  <td>
                    <button type="button" onClick={() => select(x.id)}>
                      {short(x.port)}
                    </button>
                  </td>
                  <td>{x.name}</td>
                  <td>端点</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!rows.length && !attachments.length && (
            <p>図内に結線がありません。</p>
          )}
          <label>
            接続元の未結線ポート
            <select value={startPort} onChange={(e) => setFrom(e.target.value)}>
              {unused.map((p) => (
                <option key={p} value={p} disabled={available(p)?.occupied}>
                  {short(p)}
                  {available(p)?.occupied
                    ? "（範囲外で使用）"
                    : available(p)?.vpc
                      ? " · vPC " + available(p)?.vpc
                      : configured[p] || available(p)
                        ? " · 設定あり"
                        : ""}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            disabled={!startPort || available(startPort)?.occupied}
            onClick={() => connect(startPort)}
          >
            このポートから結線
          </button>
          {hasVpc && available(startPort)?.vpc && (
            <button type="button" onClick={() => switchTo("vPC")}>
              vPC を確認
            </button>
          )}
        </>
      ) : (
        <>
          {info && (
            <>
              {hasVpc && info.reasons.length > 0 && (
                <p>{info.reasons.join(" ")}</p>
              )}
              {current === "vPC" ? (
                <>
                  <h4>vPC Domain　{info.domain || "未確認"}</h4>
                  <p>
                    {info.virtual
                      ? "virtual peer-link"
                      : vpc.some((p) => p.peer_link)
                        ? "物理 peer-link"
                        : "peer-link 未確認"}{" "}
                    · {peer ? "対向設定を照合済み" : "対向未確認"}
                  </p>
                  {vpc.length ? (
                    <table>
                      <thead>
                        <tr>
                          <th>ポート</th>
                          <th>vPC / Po</th>
                          <th>設定</th>
                          <th>利用</th>
                        </tr>
                      </thead>
                      <tbody>
                        {vpc.map((p) => (
                          <tr key={p.port}>
                            <td>{short(p.port)}</td>
                            <td>
                              {p.peer_link ? "peer-link" : p.vpc}
                              <br />
                              {short(p.channel || "—")}
                            </td>
                            <td>
                              {p.mode} {p.lacp}
                              <br />
                              {p.errors.length
                                ? "解析不可"
                                : p.admin === "disabled"
                                  ? "停止設定"
                                  : ""}
                            </td>
                            <td>{p.occupied ? "使用中" : "未結線"}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  ) : (
                    <p>確認できた vPC メンバーはありません。</p>
                  )}
                </>
              ) : (
                <>
                  <input
                    aria-label="VLAN・VRF・IP で検索"
                    placeholder="VLAN・VRF・IP で検索"
                    value={filter}
                    onChange={(e) => {
                      search(e.target.value);
                      choose(undefined);
                      more(50);
                    }}
                  />
                  {network ? (
                    <>
                      <div className="device-selection">
                        <h4>
                          VLAN {network.vlan} ·{" "}
                          {!network.has_svi
                            ? "L2 のみ"
                            : network.anycast
                              ? "Anycast Gateway 設定"
                              : "SVI 情報"}
                        </h4>
                        {network.state !== "active" && (
                          <div>VLAN 状態　{network.state}</div>
                        )}
                        <div>VRF　{network.vrf || "—"}</div>
                        <div>IPv4　{network.ipv4.join("、") || "—"}</div>
                        <div>IPv6　{network.ipv6.join("、") || "—"}</div>
                        {network.pairs.length > 0 && (
                          <details key={network.vlan}>
                            <summary>
                              接続候補 {network.pairs.length} 組
                            </summary>
                            {network.pairs.map((p) => (
                              <div key={p.left}>
                                vPC {p.vpc}　{short(p.left)} ↔ {short(p.right)}
                              </div>
                            ))}
                          </details>
                        )}
                        {network.reasons.length > 0 && (
                          <p>{network.reasons.join(" ")}</p>
                        )}
                        {!network.pairs.length && !network.reasons.length && (
                          <p>両端で利用できるポートの組がありません。</p>
                        )}
                        {network.pairs.length === 1 && (
                          <p>
                            kind の一括設定には 2 組以上必要です。別の Leaf
                            も使う場合は個別設定を選べます。
                          </p>
                        )}
                      </div>
                      <div className="composition-tools">
                        <button
                          type="button"
                          disabled={!peer || !network.pairs.length}
                          onClick={() => attach("linux")}
                        >
                          ＋ Linux サーバー
                        </button>
                        <button
                          type="button"
                          disabled={!peer || !network.pairs.length}
                          onClick={() => attach("control-plane")}
                        >
                          ＋ kind クラスタ
                        </button>
                      </div>
                      <table className="device-vlans">
                        <thead>
                          <tr>
                            <th>VLAN</th>
                            <th>VRF</th>
                            <th>SVI</th>
                            <th>候補</th>
                          </tr>
                        </thead>
                        <tbody>
                          {networks.slice(0, limit).map((v) => (
                            <tr
                              className={network === v ? "marked" : ""}
                              key={v.vlan}
                            >
                              <td>
                                <button
                                  type="button"
                                  aria-pressed={network === v}
                                  onClick={() => {
                                    choose(v.vlan);
                                    panel.current?.scrollTo(0, 0);
                                  }}
                                >
                                  {v.vlan}
                                </button>
                                {v.name && <div>{v.name}</div>}
                              </td>
                              <td>{v.vrf || "—"}</td>
                              <td>{v.ipv4[0] || v.ipv6[0] || "—"}</td>
                              <td>{v.pairs.length} 組</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                      {networks.length > limit && (
                        <button type="button" onClick={() => more(limit + 50)}>
                          さらに表示
                        </button>
                      )}
                    </>
                  ) : (
                    <p>該当する VLAN はありません。</p>
                  )}
                </>
              )}
            </>
          )}
        </>
      )}
    </aside>
  );
}
