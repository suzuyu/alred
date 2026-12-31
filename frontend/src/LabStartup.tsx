import React from "react";

export type Startup = { batch: number; minutes: number };

export function startupError(value: Startup | null, count: number) {
  if (!value) return "";
  const { batch, minutes } = value;
  if (!Number.isInteger(batch) || batch < 1 || batch > 512)
    return "一度に起動する台数は 1～512 台の整数で指定してください。";
  if (!Number.isInteger(minutes) || minutes < 1 || minutes > 60)
    return "起動間隔は 1～60 分の整数で指定してください。";
  if (Math.floor((count - 1) / batch) * minutes > 60)
    return "最後の組が 60 分以内に起動を開始するよう、台数を増やすか間隔を短くしてください。";
  return "";
}

export function StartupOptions({
  count, value, disabled, change,
}: {
  count: number;
  value: Startup | null;
  disabled: boolean;
  change: (value: Startup | null) => void;
}) {
  const error = startupError(value, count);
  const groups = value && !error ? Math.ceil(count / value.batch) : 0;
  return (
    <fieldset className="lab-delivery lab-startup" disabled={disabled}>
      <legend>N9Kv の起動タイミング</legend>
      <label>
        <input type="checkbox" checked={!!value}
          onChange={(e) => change(e.target.checked ? { batch: 2, minutes: 5 } : null)} />{" "}
        起動をずらす（対象 {count} 台）
      </label>
      {!value ? (
        <p>同時起動の負荷で Config の読み込みが止まる場合は、N9Kv を数台ずつ起動できます。</p>
      ) : (
        <>
          <div className="lab-startup-inputs">
            <label>一度に起動する台数
              <input type="number" min={1} max={512} step={1} required
                value={value.batch || ""}
                onChange={(e) => change({ ...value, batch: Number(e.target.value) })} />
            </label>
            <label>起動間隔（分）
              <input type="number" min={1} max={60} step={1} required
                value={value.minutes || ""}
                onChange={(e) => change({ ...value, minutes: Number(e.target.value) })} />
            </label>
          </div>
          {error ? <p role="alert">{error}</p> : (
            <div aria-live="polite">
              {groups <= 1 ? <p>全台が最初の組に入るため、起動の遅延はありません。</p> :
                <p>起動予定　{Array.from({ length: groups }, (_, i) =>
                  (i === 0 ? "開始時" : i * value.minutes + " 分後") +
                  " " + Math.min(value.batch, count - i * value.batch) + " 台"
                ).join(" → ")}</p>}
            </div>
          )}
          <p>YAML の記載順に起動を遅らせます。前の組の設定完了は待ちません。機器ごとの待ち時間は「Containerlab YAML」で確認できます。</p>
        </>
      )}
    </fieldset>
  );
}
