import { cidrBound } from "./LabNetworkInput";
import React from "react";

export function LabRoute({
  linux,
  viaLab,
  change,
}: {
  linux: boolean;
  viaLab: boolean;
  change: (value: boolean) => void;
}) {
  const name = React.useId();
  if (!linux)
    return (
      <p>
        kind は外部からの Image 取得用に管理側の経路を維持します。Alred
        の自動起動には対応していません。
      </p>
    );
  return (
    <fieldset className="lab-delivery lab-route">
      <legend>デフォルトルート</legend>
      <label>
        <input
          type="radio"
          name={name}
          checked={viaLab}
          onChange={() => change(true)}
        />{" "}
        仮想ラボ側（推奨）
      </label>
      <label>
        <input
          type="radio"
          name={name}
          checked={!viaLab}
          onChange={() => change(false)}
        />{" "}
        管理ネットワーク側（mgmt）
      </label>
      <small>
        {viaLab
          ? "指定した IPv4・IPv6 の VLAN Gateway を使います。別セグメントから管理 IP への SSH の戻り経路も変わる場合があります。"
          : "既存の経路を維持します。管理側にデフォルトルートがない場合も新設しません。"}
      </small>
    </fieldset>
  );
}

type Routes = { ROUTES4: string; ROUTES6: string };
const fields = ["ROUTES4", "ROUTES6"] as const;
const split = (value = "") => value.trim().split(/\s+/).filter(Boolean);
export function routeDraft(row?: Partial<Routes>): Routes {
  return {
    ROUTES4: split(row?.ROUTES4).join("\n"),
    ROUTES6: split(row?.ROUTES6).join("\n"),
  };
}
export function routeCSV(row: Partial<Routes>) {
  return {
    ROUTES4: split(row.ROUTES4).join(" "),
    ROUTES6: split(row.ROUTES6).join(" "),
  };
}

function problem(key: keyof Routes, raw: string, address?: string) {
  const values = split(raw);
  if (!values.length) return "";
  if (!address?.trim())
    return "この系統の IP を入力するか、宛先を削除してください。";
  if (values.length > 32) return "宛先は 32 件までです。";
  const ranges = [];
  const local = cidrBound(address);
  for (const value of values) {
    const range = cidrBound(value, true);
    if (!range || range[2] !== (key === "ROUTES4" ? 32 : 128))
      return "既定経路以外のネットワークを CIDR で指定してください。";
    if (local && range[0] >= local[0] && range[1] <= local[1])
      return "直接接続先と同じ範囲やその一部は指定できません。";
    for (const [start, end] of ranges)
      if (range[0] <= end && range[1] >= start)
        return "宛先の範囲が重複しています。";
    ranges.push(range);
  }
  return "";
}

export function invalidRoutes(row: Partial<Routes>, v4?: string, v6?: string) {
  return !!(
    problem("ROUTES4", row.ROUTES4 || "", v4) ||
    problem("ROUTES6", row.ROUTES6 || "", v6)
  );
}

export function StaticRoutes({
  value,
  update,
  ipv4,
  ipv6,
  gateways,
  candidates,
  note,
  children,
}: {
  value: Partial<Routes>;
  update: (next: Routes) => void;
  ipv4?: string;
  ipv6?: string;
  gateways?: (string | undefined)[];
  candidates?: string[];
  note?: string;
  children?: React.ReactNode;
}) {
  const id = React.useId();
  const count = fields.reduce((n, k) => n + split(value[k]).length, 0);
  const row = { ROUTES4: value.ROUTES4 || "", ROUTES6: value.ROUTES6 || "" };
  const [expanded, setExpanded] = React.useState(count > 0);
  return (
    <details
      className="lab-static-routes"
      open={expanded}
      onToggle={(e) => setExpanded(e.currentTarget.open)}
    >
      <summary>静的経路（任意）　{count ? count + " 件" : "未設定"}</summary>
      <p>
        宛先 CIDR を 1 行に 1 件、各 32 件まで入力できます。Gateway は接続先
        VLAN から自動取得します。{note}
      </p>
      {children}
      <div>
        {fields.map((key, i) => {
          const address = i ? ipv6 : ipv4;
          const error = problem(key, row[key], address);
          const used = split(row[key]);
          const hints = candidates?.filter(
            (p) => p.includes(":") === !!i && !used.includes(p),
          );
          return (
            <section key={key}>
              <label htmlFor={id + key}>IPv{i ? 6 : 4} 静的経路の宛先</label>
              <textarea
                id={id + key}
                aria-describedby={error ? id + key + "-error" : undefined}
                rows={2}
                spellCheck={false}
                aria-invalid={!!error}
                placeholder={i ? "2001:db8:2::/64" : "198.51.100.0/24"}
                value={row[key]}
                onChange={(e) => update({ ...row, [key]: e.target.value })}
              />
              {error && (
                <p id={id + key + "-error"} role="alert">
                  {error}
                </p>
              )}
              {!address && !error && (
                <small>IPv{i ? 6 : 4} の IP を指定すると追加できます。</small>
              )}
              {address && gateways?.[i] && (
                <small>Gateway　{gateways[i]}</small>
              )}
              {address && !!hints?.length && (
                <div>
                  <small>同じ VRF のほかの SVI から追加</small>
                  {hints.map((p) => (
                    <button
                      key={p}
                      type="button"
                      onClick={() =>
                        update({ ...row, [key]: [...used, p].join("\n") })
                      }
                    >
                      ＋ {p}
                    </button>
                  ))}
                </div>
              )}
            </section>
          );
        })}
      </div>
      <small>管理網や他の経路との競合は生成前に検査します。</small>
    </details>
  );
}
