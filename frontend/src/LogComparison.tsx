import React, { useState } from "react";
import { Alert, Button, TextInput, Checkbox, FormSelect, FormSelectOption } from "@patternfly/react-core";
export function LogComparison({
  value,
  onPage,
  rightLabel = "After",
}: {
  value: any;
  onPage: (offset: number) => void;
  rightLabel?: string;
}) {
  const [search, setSearch] = useState("");
  const [contextOnly, setContextOnly] = useState(false);
  const [mode, setMode] = useState("side-by-side");
  const rows = value?.rows || [];
  const visible = (r: any, i: number) =>
    (!contextOnly || rows.slice(Math.max(0, i - 3), i + 4).some((x: any) => x.kind !== "equal")) &&
    (!search || `${r.left || ""}\n${r.right || ""}`.includes(search));
  if (!value) return null;
  const current = value.offset;
  const previous = value.changes.filter((x: number) => x < current).at(-1);
  const next = value.changes.find((x: number) => x > current);
  return (
    <section aria-label="収集ログの左右比較">
      {!!value.missing?.length && (
        <Alert
          isInline
          variant="warning"
          title={`片側未取得：${value.missing.join(" / ")}。差分なしとは判定できません。`}
        />
      )}
      <p>
        表示 {value.total ? current + 1 : 0}～
        {Math.min(current + value.limit, value.total)} / {value.total}{" "}
        行。固定した取得世代の比較です。
      </p>
      <TextInput
        aria-label="表示ページ内のログ検索"
        value={search}
        onChange={(_, v) => setSearch(v)}
        placeholder="表示ページ内を検索"
      />
      <Checkbox id="log-comparison-context" label="同一部分を折りたたむ（差分の前後 3 行）"
        isChecked={contextOnly} onChange={(_, checked) => setContextOnly(checked)} />
      <FormSelect aria-label="ログ差分の表示形式" value={mode} onChange={(_, selected) => setMode(selected)}>
        <FormSelectOption value="side-by-side" label="左右比較（狭い画面では上下）" />
        <FormSelectOption value="unified" label="統合差分" />
      </FormSelect>
      <div>
        <Button
          variant="secondary"
          isDisabled={previous === undefined}
          onClick={() => onPage(previous)}
        >
          前の差分
        </Button>
        <Button
          variant="secondary"
          isDisabled={next === undefined}
          onClick={() => onPage(next)}
        >
          次の差分
        </Button>
        <Button
          variant="link"
          isDisabled={!current}
          onClick={() => onPage(Math.max(0, current - value.limit))}
        >
          前のページ
        </Button>
        <Button
          variant="link"
          isDisabled={value.next_offset === null}
          onClick={() => onPage(value.next_offset)}
        >
          次のページ
        </Button>
      </div>
      {value.changes_truncated && (
        <Alert
          isInline
          variant="warning"
          title="差分位置一覧は 2000 箇所までです。ページ送りでも確認できます。"
        />
      )}
      {contextOnly && !rows.some((r: any) => r.kind !== "equal") && <p>表示ページには差分がありません。折りたたみを解除すると全文を確認できます。</p>}
      <div className="log-comparison-scroll">
        {mode === "unified" ? <pre aria-label="統合したログ差分" className="log-comparison-unified">
          {rows.flatMap((r: any, i: number) => visible(r, i) ? r.kind === "equal"
            ? [`  ${r.left_line ?? "—"} ${r.left ?? ""}`]
            : [...(r.left !== null ? [`- ${r.left_line ?? "—"} ${r.left ?? ""}`] : []),
               ...(r.right !== null ? [`+ ${r.right_line ?? "—"} ${r.right ?? ""}`] : [])] : []).join("\n")}
        </pre> : <table
          className="log-comparison-table"
          aria-label="Before と取得後のログ"
        >
          <thead>
            <tr>
              <th>Before 行</th>
              <th>Before</th>
              <th>{rightLabel} 行</th>
              <th>{rightLabel}</th>
            </tr>
          </thead>
          <tbody>
            {value.rows.map((r: any, i: number) => (
              <tr
                key={current + i}
                className={r.kind !== "equal" ? "log-comparison-change" : ""}
                hidden={!visible(r, i)}
              >
                <td>{r.left_line ?? "—"}</td>
                <td>
                  <pre>{r.left ?? "（対応行なし）"}</pre>
                </td>
                <td>{r.right_line ?? "—"}</td>
                <td>
                  <pre>{r.right ?? "（対応行なし）"}</pre>
                </td>
              </tr>
            ))}
          </tbody>
        </table>}
      </div>
    </section>
  );
}
