import { collectedAtLabel, topologyTime } from "./topologyTime";
import React, { useId, useState } from "react";
import {
  Button,
  FormGroup,
  FormSelect,
  FormSelectOption,
  Label,
  TextInput,
} from "@patternfly/react-core";

export function Connections({ items, host }: { items: any[]; host?: string }) {
  const searchId = useId();
  const [query, setQuery] = useState("");
  const [column, setColumn] = useState("");
  const [value, setValue] = useState("");
  const [sort, setSort] = useState({ column: 0, descending: false });
  const known = (v: any) => (v && v !== "UNKNOWN" ? String(v) : "未取得");
  const columns = [
    "自機 interface",
    ...(!host ? ["自機ホスト"] : []),
    "対向ホスト",
    "対向 interface",
    "接続情報の分類",
    "自機 SFP",
    "SFP 公称上限（Gbps）",
    "自機 実速度",
    "対向 SFP",
    "対向 SFP 公称上限（Gbps）",
    "対向 実速度",
  ];
  const classification = (kind: string) =>
    kind === "confirmed"
      ? "確認済み"
      : kind === "candidate"
        ? "候補（未確定）"
        : "分類不明";
  const order = new Intl.Collator("en", { numeric: true, sensitivity: "base" });
  const rows = items
    .map((c) => {
      let [left, right] = c.endpoints.map((e: string) => {
        const i = e.indexOf(":");
        return [e.slice(0, i), e.slice(i + 1)];
      });
      if (host === right[0]) [left, right] = [right, left];
      const a = c.endpoint_details?.[left.join(":")] || {};
      const b = c.endpoint_details?.[right.join(":")] || {};
      const cells = [
        left[1] || "記録なし",
        ...(!host ? [left[0]] : []),
        right[0],
        right[1] || "記録なし",
        classification(c.classification),
        known(a.sfp),
        known(a.rated_gbps),
        known(a.operational_speed),
        known(b.sfp),
        known(b.rated_gbps),
        known(b.operational_speed),
      ];
      return {
        left,
        right,
        source: c.source,
        kind: c.classification,
        cells,
        a,
        b,
      };
    })
    .sort(
      (a, b) =>
        order.compare(a.cells[sort.column], b.cells[sort.column]) *
          (sort.descending ? -1 : 1) ||
        order.compare(a.left.join(":"), b.left.join(":")),
    );
  const filtered = rows.filter(
    (r) =>
      r.cells.join(" ").toLowerCase().includes(query.trim().toLowerCase()) &&
      (column === "" ||
        r.cells[Number(column)]
          .toLowerCase()
          .includes(value.trim().toLowerCase())),
  );
  const title = host ? `${host} の接続先一覧` : "接続情報一覧";
  return (
    <section aria-label={title} className="alred-table-section">
      <div className="alred-table-toolbar">
        <FormGroup label="接続情報を検索" fieldId={searchId}>
          <TextInput
            id={searchId}
            value={query}
            onChange={(_, value) => setQuery(value)}
            placeholder="ホスト名・interface・分類"
          />
        </FormGroup>
        <FormGroup label="絞り込む列">
          <FormSelect
            aria-label="接続情報の絞り込み列"
            value={column}
            onChange={(_, v) => setColumn(v)}
          >
            <FormSelectOption value="" label="列を選択（絞り込みなし）" />
            {columns.map((v, i) => (
              <FormSelectOption key={i} value={String(i)} label={v} />
            ))}
          </FormSelect>
        </FormGroup>
        <FormGroup label="部分一致で絞り込み">
          <TextInput
            aria-label="接続情報の列フィルター"
            placeholder="列を選択して検索文字を入力"
            value={value}
            isDisabled={column === ""}
            onChange={(_, v) => setValue(v)}
          />
        </FormGroup>
        <Button
          variant="link"
          onClick={() => {
            setColumn("");
            setValue("");
            setQuery("");
            setSort({ column: 0, descending: false });
          }}
        >
          条件を解除
        </Button>
        <p aria-live="polite">
          {filtered.length} 件 / 全 {rows.length} 件
        </p>
      </div>
      <div
        className="alred-table-scroll"
        role="region"
        aria-label={`${title}のスクロール領域`}
        tabIndex={0}
      >
        <table className="alred-data-table" aria-label={title}>
          <thead>
            <tr>
              {columns.map((name, i) => (
                <th
                  scope="col"
                  aria-label={name}
                  key={name}
                  aria-sort={
                    sort.column === i
                      ? sort.descending
                        ? "descending"
                        : "ascending"
                      : "none"
                  }
                >
                  <Button
                    variant="link"
                    onClick={() =>
                      setSort({
                        column: i,
                        descending: sort.column === i && !sort.descending,
                      })
                    }
                  >
                    {name}{" "}
                    {sort.column === i ? (sort.descending ? "▼" : "▲") : "↕"}
                  </Button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {filtered.map((r, i) => (
              <tr key={i}>
                <th scope="row" className="alred-interface">
                  {r.left[1] || "記録なし"}
                </th>
                {!host && <td>{r.left[0]}</td>}
                <td>{r.right[0]}</td>
                <td className="alred-interface">{r.right[1] || "記録なし"}</td>
                <td>
                  <Label color={r.kind === "confirmed" ? "blue" : "grey"}>
                    {classification(r.kind)}
                    {r.source ? " / " + r.source : ""}
                  </Label>
                </td>
                <td
                  title={`${collectedAtLabel}：${topologyTime(r.a.observed_at)} / 出典：${known(r.a.source)}`}
                >
                  {known(r.a.sfp)}
                </td>
                <td>{known(r.a.rated_gbps)}</td>
                <td
                  title={`${collectedAtLabel}：${topologyTime(r.a.speed_observed_at)} / show interface status`}
                >
                  {known(r.a.operational_speed)}
                </td>
                <td
                  title={`${collectedAtLabel}：${topologyTime(r.b.observed_at)} / 出典：${known(r.b.source)}`}
                >
                  {known(r.b.sfp)}
                </td>
                <td>{known(r.b.rated_gbps)}</td>
                <td
                  title={`${collectedAtLabel}：${topologyTime(r.b.speed_observed_at)} / show interface status`}
                >
                  {known(r.b.operational_speed)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {!filtered.length && (
          <p className="alred-table-empty">
            {rows.length
              ? "検索条件に一致する接続情報はありません。"
              : "この生成結果には接続情報がありません。"}
          </p>
        )}
      </div>
      <p className="alred-table-help">
        初期表示は自機 interface の若番順です。列見出しで並び替えできます。SFP
        公称上限は実際のリンク速度ではありません。保存世代に情報がない項目は未取得です。「確認済み」は接続情報の分類で、リンクの稼働状態や正常性を表すものではありません。
      </p>
    </section>
  );
}
