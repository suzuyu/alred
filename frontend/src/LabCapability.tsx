import React from "react";

const official = {
  unknown: "不明",
  supported: "対応",
  limited: "制約あり",
  unsupported: "非対応",
};
const measured = {
  unknown: "未測定",
  pass: "成功",
  loss: "損失あり",
  fail: "失敗",
};
const scopes = {
  config: "Config 反映のみ",
  ipv4: "IPv4",
  ipv6: "IPv6",
  dual: "IPv4・IPv6",
};
const results = {
  unknown: "未検証",
  conflict: "根拠に矛盾あり・未検証",
  limited: "制約あり",
  observed: "指定範囲で実測済み",
};
const modes = {
  new_l3vni: "New L3VNI",
  traditional_vlan_svi: "VLAN・SVI 方式",
};
const keys = Object.keys(modes) as (keyof typeof modes)[];
type RecordRow = {
  official: keyof typeof official;
  measured: keyof typeof measured;
};
export type Capability = {
  version: string;
  checked: string;
  evidence: string;
  scope: keyof typeof scopes;
} & Record<keyof typeof modes, RecordRow>;
const blank: RecordRow = { official: "unknown", measured: "unknown" };
const empty: Capability = {
  version: "",
  checked: "",
  evidence: "",
  scope: "config",
  new_l3vni: blank,
  traditional_vlan_svi: blank,
};
function options(labels: Record<string, string>) {
  return Object.entries(labels).map(([k, label]) => (
    <option key={k} value={k}>
      {label}
    </option>
  ));
}
function summary(data?: Capability) {
  return data
    ? [
        data.version,
        data.checked,
        data.evidence,
        scopes[data.scope],
        ...keys.map(
          (k) =>
            modes[k] +
            " " +
            official[data[k].official] +
            " ／ " +
            measured[data[k].measured],
        ),
      ].join(" ・ ")
    : "未登録";
}
export function CapabilityEditor({
  current,
  history,
  value,
  change,
}: {
  current?: { revision: number; data: Capability };
  history?: {revision:number;data:Capability|null}[];
  value?: Capability;
  change: (data?: Capability) => void;
}) {
  return (
    <details open={!!value}>
      <summary>N9Kv の互換性を記録（任意）</summary>
      {!!history?.length && <details>
        <summary>この Image の変更履歴（全体の直近 100 回から表示）</summary>
        <ul>{history.map(h=><li key={h.revision}>版 {h.revision}　{h.data?summary(h.data):"解除"}</li>)}</ul>
      </details>}
      <p>
        変更前　{current && "版 " + current.revision + " ／ "}
        {summary(current?.data)}
      </p>
      <label>
        <input
          type="checkbox"
          checked={!!value}
          onChange={(e) =>
            change(e.target.checked ? (current?.data ?? empty) : undefined)
          }
        />{" "}
        この Image の確認結果を登録する
      </label>
      {value && (
        <>
          <p>
            実測は指定した範囲で確認した結果を選びます。シミュレーションだけの場合は「未測定」のままにします。
          </p>
          <div className="composition-fields">
            <label>
              NX-OS 版
              <input
                value={value.version}
                placeholder="10.6.4.M"
                maxLength={30}
                onChange={(e) => change({ ...value, version: e.target.value })}
              />
            </label>
            <label>
              確認日
              <input
                type="date"
                value={value.checked}
                onChange={(e) => change({ ...value, checked: e.target.value })}
              />
            </label>
            <label>
              根拠資料の管理番号（機密情報を除く）
              <input
                value={value.evidence}
                maxLength={48}
                placeholder="TEST-001"
                onChange={(e) => change({ ...value, evidence: e.target.value })}
              />
            </label>
            <label>
              検証範囲
              <select
                value={value.scope}
                onChange={(e) =>
                  change({
                    ...value,
                    scope: e.target.value as Capability["scope"],
                  })
                }
              >
                {options(scopes)}
              </select>
            </label>
            {keys.map((k) => (
              <React.Fragment key={k}>
                <label>
                  {modes[k]} の公式対応
                  <select
                    value={value[k].official}
                    onChange={(e) =>
                      change({
                        ...value,
                        [k]: { ...value[k], official: e.target.value },
                      })
                    }
                  >
                    {options(official)}
                  </select>
                </label>
                <label>
                  {modes[k]} の実測
                  <select
                    value={value[k].measured}
                    onChange={(e) =>
                      change({
                        ...value,
                        [k]: { ...value[k], measured: e.target.value },
                      })
                    }
                  >
                    {options(measured)}
                  </select>
                </label>
              </React.Fragment>
            ))}
          </div>
        </>
      )}
      <p>保存後　{summary(value)}。過去の生成結果は変更しません。</p>
    </details>
  );
}
type Profile = Capability & {
  status: string;
  revision: number;
  results: Record<keyof typeof modes, keyof typeof results>;
};
export function CapabilitySummary({ profile: p }: { profile?: Profile }) {
  return (
    <div>
      <strong>N9Kv の互換性</strong>
      {p?.status === "recorded" ? (
        <>
          <p>
            NX-OS {p.version} ／ 版 {p.revision} ／ {p.checked} ／{" "}
            {scopes[p.scope]}
          </p>
          {keys.map((k) => (
            <p key={k}>
              {modes[k]}　公式 {official[p[k].official]} ／ 実測{" "}
              {measured[p[k].measured]} ／ {results[p.results[k]]}
            </p>
          ))}
        </>
      ) : (
        <p>
          {p?.status === "ambiguous"
            ? "同じ TAG の候補が複数あります。"
            : "確認結果の登録がありません。"}
          互換性は未検証です。
        </p>
      )}
      <p>
        9000v 10.6(x) の公式対応表では L3VNI は非対応です。New
        方式での損失に注意してください。VLAN・SVI
        に変換しても疎通は別途確認が必要です。
      </p>
    </div>
  );
}
