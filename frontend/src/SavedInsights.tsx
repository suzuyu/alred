import React, { useRef, useEffect, useState } from "react";
import { Alert, Button } from "@patternfly/react-core";
import { ManualHelp } from "./ManualHelp";

const metrics = {
  percent: "帯域使用率（%）",
  mbps: "通信速度（Mbps）",
  health: "機器別 Health 件数",
  cpu: "CPU 使用率（%）",
  memory: "メモリ使用率（%）",
  errors: "IF エラー（累積）",
};
const directions: Record<string, string> = {
  peak: "入力・出力の大きい方",
  input: "入力",
  output: "出力",
  both: "両方向",
};
type Metric = keyof typeof metrics;
type Row = {
  host: string;
  group: string;
  interface?: string;
  window?: string;
  direction?: string;
  rank?: number;
  value: number;
  position: number;
};
type Data = {
  rows: Row[];
  valid: number;
  excluded: number;
  missing: number;
  skipped: number;
  out_of_scope: number;
  coverage: Partial<Record<Metric, number>> & { health: number };
  eos_only: boolean;
  completed: string | null;
  generation: string;
  tie_cut: boolean;
};
const clean = (s: string) =>
  s.replace(/[\u0000-\u001f\u007f\u2028\u2029]/g, " ");
const csv = (s: string) =>
  '"' +
  (/^[\s\uFEFF]*[=+@\-]/.test(clean(s)) ? "'" : "") +
  clean(s).replaceAll('"', '""') +
  '"';
const markdown = (s: string) =>
  /^\d+(?:\.\d+)?$/.test(s)
    ? s
    : clean(s).replace(
        /[&<>\\|`*_~[\]()!:#@.]/g,
        (c) => "&#" + c.charCodeAt(0) + ";",
      );
const perPage = 20;

function download(format: string, rows: string[][], name: string) {
  const content =
    format === "csv"
      ? "\ufeff" + rows.map((row) => row.map(csv).join(",")).join("\r\n")
      : [rows[0], rows[0].map(() => "---"), ...rows.slice(1)]
          .map((r) => "| " + r.map(markdown).join(" | ") + " |")
          .join("\n");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(
    new Blob([content], {
      type:
        format === "csv"
          ? "text/csv;charset=utf-8"
          : "text/markdown;charset=utf-8",
    }),
  );
  a.download = "alred-" + name + "." + format;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

export function SavedInsights({
  request,
  base,
  artifact,
  locate,
}: {
  request: (path: string) => Promise<any>;
  base: string;
  artifact: string;
  locate: (position: number) => void;
}) {
  const [metric, select] = useState<Metric>("percent"),
    [direction, setDirection] = useState("peak"),
    [comparison, compare] = useState("ge"),
    [threshold, setThreshold] = useState(""),
    [top, setTop] = useState("10");
  const [data, show] = useState<Data>(),
    [busy, wait] = useState(false),
    [error, fail] = useState(""),
    [query, search] = useState(""),
    [page, go] = useState(0),
    [sort, order] = useState("default"),
    [expanded, expand] = useState(false);
  const generation = useRef(0);
  useEffect(
    () => () => {
      generation.current++;
    },
    [],
  );
  const health = metric === "health",
    rates = metric === "percent" || metric === "mbps";
  const cols = health
    ? ["機器", "判定", "件数"]
    : ["順位", "機器", "分類", "IF", "方向", "測定間隔", metrics[metric]];
  const cells = (r: Row) =>
    health
      ? [r.host, r.group, String(r.value)]
      : [
          String(r.rank),
          r.host,
          r.group,
          r.interface || "—",
          directions[r.direction || ""] || "—",
          r.window || "—",
          String(r.value),
        ];
  function clear() {
    generation.current++;
    show(undefined);
    fail("");
    search("");
    go(0);
    order("default");
    wait(false);
  }
  const criteria = new URLSearchParams({ metric });
  if (rates) criteria.set("direction", direction);
  if (!health) {
    criteria.set("top", top);
    if (threshold !== "") {
      criteria.set("threshold", threshold);
      criteria.set("comparison", comparison);
    }
  }
  const load = (params: URLSearchParams) =>
    request(base + "/artifacts/" + artifact + "/insights?" + params);
  function changeMetric(next: Metric) {
    clear();
    select(next);
    setThreshold("");
    compare("ge");
    setDirection("peak");
  }
  const filter = (rows: Row[]) => {
    const items = rows.filter((r) =>
      cells(r).join(" ").toLowerCase().includes(query.trim().toLowerCase()),
    );
    if (sort === "host")
      items.sort((a, b) =>
        a.host.localeCompare(b.host, "ja", { numeric: true }),
      );
    if (sort === "asc" || sort === "desc")
      items.sort(
        (a, b) =>
          a.group.localeCompare(b.group) ||
          (a.window || "").localeCompare(b.window || "") ||
          (a.value - b.value) * (sort === "asc" ? 1 : -1),
      );
    return items;
  };
  const rows = filter(data?.rows || []);
  const alternatives = (Object.keys(metrics) as Metric[]).filter(
    (k) => k !== metric && data?.coverage[k],
  );
  async function run(action: "show" | "csv" | "md" | number, other?: Metric) {
    if (other) {
      changeMetric(other);
      setTop("10");
    }
    const token = ++generation.current;
    if (action === "show") {
      show(undefined);
      go(0);
    }
    fail("");
    wait(true);
    try {
      const result: Data = await load(
        other ? new URLSearchParams({ metric: other }) : criteria,
      );
      if (generation.current !== token) return;
      if (action === "show") {
        show(result);
        return;
      }
      if (
        !data ||
        data.generation !== result.generation ||
        JSON.stringify(data.rows) !== JSON.stringify(result.rows)
      )
        throw new Error("保存結果が変わりました。再集計してください。");
      if (typeof action === "number") {
        locate(action);
        return;
      }
      download(
        action,
        [
          cols.concat(["元の行", "判定完了時刻"]),
          ...filter(result.rows).map((r) =>
            cells(r).concat([
              String(r.position + 1),
              result.completed || "不明",
            ]),
          ),
        ],
        metric,
      );
    } catch (e: any) {
      if (generation.current === token) {
        show(undefined);
        fail(e.message);
      }
    } finally {
      if (generation.current === token) wait(false);
    }
  }
  return (
    <details
      className={"saved-insights" + (expanded ? " expanded" : "")}
      onToggle={(e) => {
        if (!e.currentTarget.open) clear();
      }}
    >
      <summary>保存結果の集計</summary>
      <p>
        選択中の元の Checklist を全件集計します。AI
        への送信・機器接続はありません。
      </p>
      <ManualHelp api={request} topic="insights" label="集計の読み方" />
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void run("show");
        }}
      >
        <fieldset disabled={busy}>
          <label>
            集計項目
            <select
              value={metric}
              onChange={(e) => changeMetric(e.target.value as Metric)}
            >
              {Object.entries(metrics).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </select>
          </label>
          {rates && (
            <label>
              方向
              <select
                value={direction}
                onChange={(e) => {
                  clear();
                  setDirection(e.target.value);
                }}
              >
                {["peak", "input", "output"].map((k) => (
                  <option key={k} value={k}>
                    {directions[k]}
                  </option>
                ))}
              </select>
            </label>
          )}
          {!health && (
            <>
              <label>
                しきい値（任意）
                <input
                  type="number"
                  min={0}
                  max={
                    metric === "mbps" || metric === "errors" ? undefined : 100
                  }
                  step="any"
                  value={threshold}
                  onChange={(e) => {
                    clear();
                    setThreshold(e.target.value);
                  }}
                />
              </label>
              <label>
                条件
                <select
                  value={comparison}
                  onChange={(e) => {
                    clear();
                    compare(e.target.value);
                  }}
                >
                  <option value="ge">以上</option>
                  <option value="le">以下</option>
                </select>
              </label>
              <label>
                分類・測定間隔ごとの上位件数
                <input
                  type="number"
                  min={1}
                  max={100}
                  required
                  value={top}
                  onChange={(e) => {
                    clear();
                    setTop(e.target.value);
                  }}
                />
              </label>
            </>
          )}
          <Button type="submit" isLoading={busy} isDisabled={busy}>
            集計する
          </Button>
        </fieldset>
      </form>
      {error && <Alert variant="danger" isInline title={error} />}
      {data && (
        <>
          <p role="status">
            判定完了 {data.completed || "不明"} ・ 検査行のある機器{" "}
            {data.coverage[metric] ?? 0} 台 ／ 全 {data.coverage.health} 台
            {data.coverage[metric] ? (
              <>
                {" "}
                ・ 有効 {data.valid} 件 ／ 欠測 {data.missing} 件 ／ 条件外{" "}
                {data.excluded} 件
              </>
            ) : null}
          </p>
          {data.skipped > 0 && (
            <p>
              Checklist 全体の機器とプロファイルの組み合わせ　対象外{" "}
              {data.out_of_scope} 件 ／ その他の未実施{" "}
              {data.skipped - data.out_of_scope} 件
            </p>
          )}
          {rates && !!data.coverage[metric] && (
            <p>
              稼働中の Ethernet と port-channel
              は別順位です。方向ごとに測定間隔が異なる場合は別々に集計します。欠測は
              0 とみなしません。
            </p>
          )}
          {metric === "errors" && !!data.coverage.errors && (
            <p>
              保存された正の値だけを表示します。空でも異常がないとは限りません。
            </p>
          )}
          {data.tie_cut && <p>上位件数の外にも同順位の項目があります。</p>}
          {data.rows.length === 0 ? (
            <Alert
              isInline
              variant="info"
              title={
                !data.coverage[metric]
                  ? "この保存結果に「" +
                    metrics[metric] +
                    "」の検査行はありません。"
                  : data.excluded
                    ? "すべての値が条件外です。しきい値や条件を変更してください。"
                    : metric === "errors"
                      ? "集計できる正のカウンターがありません。"
                      : "検査行はありますが、有効な測定値がありません。"
              }
            >
              {!data.coverage[metric] ? (
                <p>
                  {data.eos_only && (rates || metric === "errors")
                    ? "EOS の標準プロファイルではこの項目を収集しません。同じ条件で再収集しても表示できません。"
                    : "別の Fabric またはこの検査を含む保存結果を選択してください。"}
                </p>
              ) : !data.excluded && metric !== "errors" ? (
                <p>
                  元の Checklist で判定と測定値{rates && "、方向、測定間隔"}
                  を確認してください。
                </p>
              ) : null}
              {alternatives.length > 0 && (
                <>
                  <p>この結果の別の検査を集計</p>
                  {alternatives.map((k) => (
                    <Button
                      key={k}
                      isDisabled={busy}
                      variant="link"
                      onClick={() => void run("show", k)}
                    >
                      {metrics[k]}
                    </Button>
                  ))}
                </>
              )}
            </Alert>
          ) : (
            <>
              <fieldset disabled={busy}>
                <label>
                  集計表を検索
                  <input
                    type="search"
                    maxLength={128}
                    value={query}
                    onChange={(e) => {
                      search(e.target.value);
                      go(0);
                    }}
                  />
                </label>
                <label>
                  表示順
                  <select
                    value={sort}
                    onChange={(e) => {
                      order(e.target.value);
                      go(0);
                    }}
                  >
                    <option value="default">集計順</option>
                    <option value="host">機器名順</option>
                    <option value="desc">分類内の値が大きい順</option>
                    <option value="asc">分類内の値が小さい順</option>
                  </select>
                </label>
                <Button variant="link" onClick={() => expand(!expanded)}>
                  {expanded ? "表を元に戻す" : "表を拡大"}
                </Button>
              </fieldset>
              <p>
                出力対象　検索後の全ページ {rows.length} 件（表示対象{" "}
                {data.rows.length} 件）
              </p>
              <div className="account-table-scroll" tabIndex={0}>
                <table className="account-table" aria-label="保存結果の集計表">
                  <thead>
                    <tr>
                      {cols.map((c) => (
                        <th key={c}>{c}</th>
                      ))}
                      <th>元の行</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows
                      .slice(page * perPage, (page + 1) * perPage)
                      .map((r, i) => (
                        <tr key={i}>
                          {cells(r).map((s, k) => (
                            <td key={k}>{s}</td>
                          ))}
                          <td>
                            <Button
                              isDisabled={busy}
                              variant="link"
                              isInline
                              onClick={() => void run(r.position)}
                            >
                              根拠 {r.position + 1}
                            </Button>
                          </td>
                        </tr>
                      ))}
                  </tbody>
                </table>
              </div>
              <div className="insight-actions">
                <Button
                  variant="secondary"
                  isDisabled={busy || !page}
                  onClick={() => go(page - 1)}
                >
                  前の 20 件
                </Button>
                {page + 1} / {Math.max(1, Math.ceil(rows.length / perPage))}
                <Button
                  variant="secondary"
                  isDisabled={busy || (page + 1) * perPage >= rows.length}
                  onClick={() => go(page + 1)}
                >
                  次の 20 件
                </Button>
                <Button
                  variant="secondary"
                  isDisabled={busy || !rows.length}
                  onClick={() => void run("csv")}
                >
                  集計 CSV
                </Button>
                <Button
                  variant="secondary"
                  isDisabled={busy || !rows.length}
                  onClick={() => void run("md")}
                >
                  集計 Markdown
                </Button>
              </div>
              {health && <small>根拠は該当する最初の判定行です。</small>}
            </>
          )}
        </>
      )}
    </details>
  );
}
