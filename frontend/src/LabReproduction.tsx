import React, { useState } from "react";
import { Button, Alert } from "@patternfly/react-core";
export type Purpose = {
  purpose: "traffic" | "config" | "custom";
  pool?: string[];
  exclude?: string[];
  choices?: Record<string, string>;
  vlans?: Record<string, number>;
};
type Row = {
  vrf: string;
  vni: number;
  mode: string;
  reason?: string;
  af: string[];
  line: number;
  target?: number;
  vlan?: number;
};
type Rows = Record<string, Row[]>;
export type Reviewed = { key: string; rows: Rows; profile_sha256: string };
export function LabReproduction({
  observed,
  options,
  change,
  review,
  locked,
  check,
}: {
  observed: Rows;
  options?: Purpose;
  change: (next: Purpose) => void;
  review?: Reviewed;
  locked: boolean;
  check: () => Promise<void>;
}) {
  const [error, setError] = useState("");
  const [busy, wait] = useState(false);
  const vrfs = Array.from(
    new Set(
      Object.values(observed)
        .flat()
        .filter((r) => r.mode === "new_l3vni")
        .map((r) => r.vrf),
    ),
  ).sort();
  const rows = review?.rows ?? observed;
  const entries = Object.values(rows).flat();
  const any = entries.length > 0;
  const existingOnly =
    any && entries.every((r) => r.mode === "traditional_vlan_svi");
  return (
    <fieldset className="lab-summary" disabled={locked || busy}>
      <legend>再現できる範囲と検証目的</legend>
      <label>
        検証目的
        <select
          value={options?.purpose ?? ""}
          onChange={(e) => {
            setError("");
            change({ purpose: e.target.value as Purpose["purpose"] });
          }}
        >
          {!options && (
            <option value="" disabled>
              以前の条件を維持（変換なし）
            </option>
          )}
          <option value="traffic">通信・動作試験</option>
          <option value="config">Config 検証</option>
          <option value="custom">VRF ごとに指定</option>
        </select>
      </label>
      <p>
        {options?.purpose === "traffic"
          ? (existingOnly
              ? `既存の VLAN・SVI を ${entries.length} 件維持します。VLAN 範囲の入力は不要です。`
              : "New L3VNI のみを VLAN・SVI に変換します。") +
            "通信試験では全応答が必要です。"
          : options?.purpose === "config"
            ? "設定方式を維持します。反映を確認し、対象の L3VNI 経路に限って疎通を参考にできます。"
            : "設定方式と対象を確認してください。"}
        生成だけでは通信試験を行いません。
      </p>
      {!any ? (
        <p>選択した機器で L3VNI の指定を検出していません。</p>
      ) : (
        <>
          <div
            style={{ display: "grid", gap: "0.4rem", overflowWrap: "anywhere" }}
          >
            {Object.entries(rows).map(([h, list]) =>
              list.map((r) => (
                <p style={{ margin: 0 }} key={h + "-" + r.vrf + "-" + r.vni}>
                  {h} ／ {r.line ?? "不明"} 行 ／ {r.vrf} ／ VNI {r.vni} ／{" "}
                  {r.af.join("・")}
                  {"　"}
                  {r.mode === "unknown"
                    ? "判定不可。" +
                      (r.reason || "元資料と NVE、SVI、AF を確認してください。")
                    : r.vlan
                      ? "既存 VLAN " + r.vlan
                      : "New L3VNI"}{" "}
                  {review &&
                    (r.target
                      ? "→ VLAN " + r.target + " と SVI を追加"
                      : "→ 維持")}
                </p>
              )),
            )}
          </div>
          {options && options.purpose !== "config" && !!vrfs.length && (
            <>
              <p>
                全機器と vPC ペアで共通に使える VLAN を指定します。既存 VLAN
                は除きます。
              </p>
              <div className="composition-fields">
                {(["pool", "exclude"] as const).map((k) => (
                  <label key={k}>
                    {k === "pool"
                      ? "使用可能な VLAN 範囲"
                      : "除外する VLAN（任意）"}
                    <input
                      value={(options[k] ?? []).join(",")}
                      placeholder={k === "pool" ? "3001-3010,3020" : "3005"}
                      onChange={(e) =>
                        change({
                          ...options,
                          [k]: e.target.value ? e.target.value.split(",") : [],
                        })
                      }
                    />
                  </label>
                ))}
                {vrfs.map((v) => (
                  <React.Fragment key={v}>
                    {options.purpose === "custom" && (
                      <label>
                        {v} の方式
                        <select
                          value={options.choices?.[v] ?? ""}
                          onChange={(e) => {
                            const vlans = { ...options.vlans };
                            delete vlans[v];
                            change({
                              ...options,
                              choices: {
                                ...options.choices,
                                [v]: e.target.value,
                              },
                              vlans,
                            });
                          }}
                        >
                          <option value="" disabled>
                            選択してください
                          </option>
                          <option value="keep">維持</option>
                          <option value="svi">SVI に変換</option>
                        </select>
                      </label>
                    )}
                    {(options.purpose === "traffic" ||
                      options.choices?.[v] === "svi") && (
                      <label>
                        {v} の VLAN（任意）
                        <input
                          inputMode="numeric"
                          placeholder="空きから自動割当"
                          value={options.vlans?.[v] ?? ""}
                          onChange={(e) => {
                            if (!/^\d{0,4}$/.test(e.target.value)) return;
                            const vlans = { ...options.vlans };
                            if (e.target.value)
                              vlans[v] = Number(e.target.value);
                            else delete vlans[v];
                            change({ ...options, vlans });
                          }}
                        />
                      </label>
                    )}
                  </React.Fragment>
                ))}
              </div>
            </>
          )}
          {options && (
            <>
              <Button
                variant="secondary"
                isDisabled={locked || busy}
                onClick={async () => {
                  wait(true);
                  setError("");
                  try {
                    await check();
                  } catch (e) {
                    setError((e as Error).message);
                  } finally {
                    wait(false);
                  }
                }}
              >
                L3VNI の変換案を確認
              </Button>
              <p>
                {review
                  ? "上記の割当で生成できます。変更すると再確認が必要です。"
                  : "生成の前に変換案を確認してください。"}
              </p>
            </>
          )}
          {error && <Alert variant="danger" isInline title={error} />}
        </>
      )}
    </fieldset>
  );
}
