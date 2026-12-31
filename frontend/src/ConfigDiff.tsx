import React, { useEffect, useMemo, useState } from "react";
import {
  Alert,
  Button,
  FormSelect,
  FormSelectOption,
} from "@patternfly/react-core";
import { configDiffRows } from "./configDiffRows";

const pageSize = 500;
export function ConfigDiff({
  diff,
  emptyMessage,
  leftLabel = "比較元 A",
  rightLabel = "比較先 B",
  shortLabels = ["A", "B"],
}: {
  diff: string;
  emptyMessage: string;
  leftLabel?: string;
  rightLabel?: string;
  shortLabels?: [string, string];
}) {
  const [layout, setLayout] = useState("split");
  const [page, setPage] = useState(0);
  const rows = useMemo(() => configDiffRows(diff), [diff]);
  useEffect(() => setPage(0), [diff]);
  const currentPage = Math.min(
    page,
    Math.max(0, Math.ceil((rows?.length ?? 0) / pageSize) - 1),
  );
  if (!diff) return <p>{emptyMessage}</p>;
  return (
    <section className="config-diff-view" aria-label="Config の差分表示">
      <label>
        Config 差分の表示形式
        <FormSelect
          aria-label="Config 差分の表示形式"
          value={layout}
          onChange={(_, value) => setLayout(value)}
        >
          <FormSelectOption value="split" label="左右表示" />
          <FormSelectOption value="unified" label="統合表示" />
        </FormSelect>
      </label>
      <p>
        差分と前後の行を表示します。− は比較元からの削除、＋
        は比較先への追加です。
      </p>
      {rows === null && (
        <Alert
          isInline
          variant="info"
          title="この差分形式は左右表示に変換できないため、統合表示で示します。"
        />
      )}
      {layout === "unified" || rows === null ? (
        <pre className="log-comparison-unified">{diff}</pre>
      ) : (
        <>
          {rows.length > pageSize && (
            <div className="config-diff-paging">
              <span>
                {currentPage * pageSize + 1}～
                {Math.min((currentPage + 1) * pageSize, rows.length)} /{" "}
                {rows.length} 表示行
              </span>
              <Button
                variant="secondary"
                isDisabled={currentPage === 0}
                onClick={() => setPage(currentPage - 1)}
              >
                前の差分ページ
              </Button>
              <Button
                variant="secondary"
                isDisabled={(currentPage + 1) * pageSize >= rows.length}
                onClick={() => setPage(currentPage + 1)}
              >
                次の差分ページ
              </Button>
            </div>
          )}
          <div
            className="log-comparison-scroll"
            tabIndex={0}
            role="region"
            aria-label="Config 差分のスクロール領域"
          >
            <table
              className="log-comparison-table config-diff-table"
              aria-label="Config の左右比較"
            >
              <thead>
                <tr>
                  <th>元の行</th>
                  <th>{leftLabel}</th>
                  <th>先の行</th>
                  <th>{rightLabel}</th>
                </tr>
              </thead>
              <tbody>
                {rows
                  .slice(currentPage * pageSize, (currentPage + 1) * pageSize)
                  .map((row, index) =>
                    row.kind === "note" ? (
                      <tr key={index} className="config-diff-note">
                        <td colSpan={4}>
                          <pre>{row.note}</pre>
                        </td>
                      </tr>
                    ) : (
                      <tr key={index}>
                        <td data-side={shortLabels[0]}>
                          {row.leftLine ?? "—"}
                        </td>
                        <td
                          className={
                            row.kind === "change" && row.left !== undefined
                              ? "config-diff-removed"
                              : ""
                          }
                        >
                          <pre>
                            {row.left === undefined
                              ? ""
                              : `${row.kind === "change" ? "-" : " "}${row.left}`}
                          </pre>
                        </td>
                        <td data-side={shortLabels[1]}>
                          {row.rightLine ?? "—"}
                        </td>
                        <td
                          className={
                            row.kind === "change" && row.right !== undefined
                              ? "config-diff-added"
                              : ""
                          }
                        >
                          <pre>
                            {row.right === undefined
                              ? ""
                              : `${row.kind === "change" ? "+" : " "}${row.right}`}
                          </pre>
                        </td>
                      </tr>
                    ),
                  )}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}
