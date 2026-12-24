import React from "react";

type Observation = {
  counters?: [string, string, string, string][];
  incomplete?: boolean;
  interface?: string;
  values?: Record<string, number | string>;
  configured?: boolean;
  synchronized?: boolean;
};
export type Result = {
  rows: [string, string, string, string][];
  skipped: number;
  observations?: Record<number, Observation>;
  identities?: Record<number, string>;
  completed?: string;
};

function uniqueRows(data: Result) {
  const rows = new Map<string, number>();
  for (const [i, key] of Object.entries(data.identities ?? {}))
    rows.set(key, rows.has(key) ? -1 : Number(i));
  return rows;
}

export function comparison(data: Result, earlier: Result) {
  const current = uniqueRows(data);
  const prior = uniqueRows(earlier);
  const pairs = new Map<number, number>();
  const time = (t?: string) =>
    t && /(Z|[+-]\d\d:\d\d)$/.test(t) ? Date.parse(t) : NaN;
  if (time(earlier.completed) < time(data.completed))
    current.forEach((i, k) => {
      const j = prior.get(k);
      if (i >= 0 && j !== undefined && j >= 0) pairs.set(i, j);
    });
  return pairs;
}

const units: Record<string, string> = {
  percent: "実測",
  warn_percent: "警告閾値",
  fail_percent: "異常閾値",
  direction: "方向",
  seconds: "測定秒数",
  mbps: "Mbps",
  peers: "ピア数",
  not_established: "未確立",
};
function Measurements({ obs }: { obs?: Observation }) {
  if (!obs) return null;
  const counters = obs.counters ?? [];
  const reading = ([port, name, value, basis]: (typeof counters)[number]) => (
    <div key={port + "-" + name}>
      <strong>{port}</strong>　{name} {value}（{basis}）
    </div>
  );
  const values = Object.entries(obs.values ?? {}).map(
    ([k, v]) =>
      units[k] +
      " " +
      (v === "input" ? "入力" : v === "output" ? "出力" : v) +
      (k.endsWith("percent") ? " %" : ""),
  );
  return (
    <>
      {obs.interface && <strong>{obs.interface}　</strong>}
      {values.join(" ／ ")}
      {obs.configured != null &&
        (obs.configured ? "NTP 設定あり　" : "NTP 設定なし　")}
      {obs.synchronized != null && (obs.synchronized ? "同期済み" : "未同期")}
      {obs.counters &&
        !counters.length &&
        !obs.incomplete &&
        "表示できる非ゼロ値なし"}
      {counters.slice(0, 3).map(reading)}
      {counters.length > 3 && (
        <details>
          <summary>ほか {counters.length - 3} 件</summary>
          {counters.slice(3).map(reading)}
        </details>
      )}
      {obs.incomplete && (
        <p>
          未対応・不正な値または表示上限で一部を省略しました。原本も確認してください。
        </p>
      )}
    </>
  );
}

function guidance(check: string, obs?: Observation): [string, string, string] {
  const v = obs?.values;
  if (check === "interface_error_health" && obs?.counters?.length) {
    const names = obs.counters.map((c) => c[1].toLowerCase());
    const candidates = [];
    if (names.some((n) => /crc|fcs|align|symbol/.test(n)))
      candidates.push("フレーム破損や物理経路の品質低下");
    else if (names.some((n) => /rcv-err|input-errors|intmacrx/.test(n)))
      candidates.push(
        "受信フレームの破損や長さの異常（受信エラーだけでは CRC と特定できません）",
      );
    if (names.some((n) => /xmit-err|output-errors|intmactx/.test(n)))
      candidates.push(
        "送信側の異常、カットスルー転送時に上流から持ち込まれた破損フレーム",
      );
    if (names.some((n) => /discard/.test(n)))
      candidates.push("キューの混雑やポリシーによる破棄");
    if (names.some((n) => /giant|oversize/.test(n)))
      candidates.push("フレーム長と MTU の不整合");
    if (names.some((n) => /undersize|runts/.test(n)))
      candidates.push("短すぎるフレームの受信や対向側の送信異常");
    return [
      candidates.join("、") || "カウンターの種類だけでは原因を絞れません。",
      "同じポートと対向のカウンターを再収集し、増分、上流の受信エラー、リンク変動と破棄の内訳を照合してください。",
      "累積値や初出の値だけでは、発生時刻や継続の有無は分かりません。",
    ];
  }
  if (check === "interface_utilization" && v?.percent != null)
    return [
      "トラフィックの集中、経路の偏り、回線速度と計測条件の不整合",
      "方向と測定間隔をそろえ、速度、対向の流量と破棄数を確認してください。",
      "ピーク値だけでは継続時間や通信影響は分かりません。",
    ];
  if (Number(v?.not_established) > 0)
    return [
      "対向停止、到達性の低下、ピア設定の不整合",
      "両端のピア状態、経路、直近の状態変化ログと設定差分を照合してください。",
      "未確立の理由と影響範囲は未確認です。",
    ];
  if (check === "ntp_health" && obs?.configured === false)
    return [
      "同期先の設定不足",
      "保存設定と同期を必須にした条件を確認してください。",
      "設定の意図は未確認です。",
    ];
  if (check === "ntp_health" && obs?.synchronized === false)
    return [
      "同期先への到達性や時刻源の問題",
      "NTP の同期先、選択状態、時刻差と経路を確認してください。",
      "サーバー側の状態は未確認です。",
    ];
  if (/^(eos_)?(cpu|memory)_utilization$/.test(check) && v?.percent != null)
    return [
      "一時的な負荷集中や特定プロセスの資源消費",
      "同じ測定条件で再収集し、プロセス別の使用量と直近のイベントを照合してください。",
      "単一時点では増加傾向を判断できません。",
    ];
  if (/^(eos_)?lldp_description_consistency$/.test(check))
    return [
      "接続変更後の説明欄の更新漏れ、配線の相違",
      "根拠を開き、双方向 LLDP と設計上の接続先、両端の設定を照合してください。",
      "どちらの接続先が正しいかは未確認です。",
    ];
  return [
    "判定だけでは原因を絞れません。",
    "根拠で判定条件と取得元を確認し、不足している同じ検査の資料を再収集してください。",
    "詳細な測定値や発生時刻は確認できません。",
  ];
}

export function Analysis({
  expanded,
  data,
  index,
  earlier,
  previous,
}: {
  expanded: boolean;
  data: Result;
  index: number;
  earlier?: Result;
  previous?: number;
}) {
  const [, , check, status] = data.rows[index];
  const obs = data.observations?.[index];
  const abnormal = ["FAIL", "WARN"].includes(status);
  const [candidate, next, unknown] = guidance(check, obs);
  return (
    <div className="finding-analysis">
      {obs && (
        <div>
          <b>保存値　</b>
          <Measurements obs={obs} />
        </div>
      )}
      {earlier && (
        <div>
          <b>比較元　</b>
          {previous === undefined ? (
            "同一条件の行を特定できません。"
          ) : (
            <>
              {earlier.rows[previous][3]} → {status}（原判定）
              <Measurements obs={earlier.observations?.[previous]} />
            </>
          )}
        </div>
      )}
      {abnormal && (
        <>
          <p>
            <b>原因候補　</b>
            {candidate}
          </p>
          <details open={expanded}>
            <summary>次の確認・未確認の点</summary>
            <p>{next}</p>
            <small>{unknown}</small>
          </details>
        </>
      )}
      {status === "UNKNOWN" && (
        <p>判定不能です。判定元の収集・解析状況を確認してください。</p>
      )}
    </div>
  );
}
