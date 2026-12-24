import type { Operational } from "./CheckRuleControls";
import React from "react";
import {
  Button,
  FormGroup,
  FormSelect,
  FormSelectOption,
  Label,
  Title,
} from "@patternfly/react-core";

const known = [
  "PASS",
  "WARN",
  "FAIL",
  "UNKNOWN",
  "NOT_APPLICABLE",
  "PLAN_ERROR",
];
const label = (status: string) =>
  status === "NOT_APPLICABLE" ? "N/A" : status || "未記録";
export function ChecklistOverview({
  ident,
  result,
  info,
  maintenanceReview,
  showOriginal,
  operation,
  filterCard,
  filters,
  change,
  clear,
}: {
  ident: string;
  result: string;
  info: any;
  maintenanceReview?: boolean;
  showOriginal?: boolean;
  operation?: Operational;
  filterCard: (s: string) => void;
  filters: string[];
  change: (index: number, value: string) => void;
  clear: () => void;
}) {
  const counts = operation?.counts ?? info?.summary?.counts;
  const displayed = operation?.result ?? result;
  const exceptions: Record<string, string> = {
    "op.excluded": "除外済み",
    "op.partial": "一部除外",
    "op.held": "保留",
  };
  const cards = operation ? Object.keys(exceptions) : [];
  const cardLabel = (s: string) => exceptions[s] ?? label(s);
  const statuses = [
    ...known.filter((s) => s !== "PLAN_ERROR" || counts?.[s]),
    ...Object.keys(counts || {}).filter((s) => !known.includes(s)),
  ];
  return (
    <>
      <section
        aria-label="Checklist 全体サマリー"
        className="health-check-summary"
      >
        <Title headingLevel="h3" size="lg">
          {maintenanceReview
            ? "元の Checklist（計画停止を含む）"
            : "全体サマリー"}
        </Title>
        <p>
          {operation
            ? "運用判定："
            : showOriginal
              ? "除外前の全体判定："
              : "全体判定："}
          <Label
            color={
              displayed === "PASS"
                ? "green"
                : displayed === "FAIL" || displayed === "PLAN_ERROR"
                  ? "red"
                  : displayed === "WARN"
                    ? "orange"
                    : "grey"
            }
          >
            {label(displayed)}
            {displayed === "PASS" &&
            operation &&
            (operation.partial > 0 ||
              operation.removed.FAIL ||
              operation.removed.WARN)
              ? "（除外あり）"
              : ""}
          </Label>
          {operation && (
            <>
              {"　"}除外前の全体判定：{label(operation.raw)} ／ 完全除外{" "}
              {(operation.removed.FAIL || 0) + (operation.removed.WARN || 0)} 件
              {displayed === "NOT_APPLICABLE" && "（評価対象なし）"}
            </>
          )}
        </p>
        {operation && (
          <p>
            現在の判定設定（版 {operation.policy_revision}）を適用しています。
            {operation.ignored_unknown &&
              "運用判定に含めない UNKNOWN があります。件数には含みます。"}
          </p>
        )}
        <p>
          この実行の全件を集計しています。下の絞り込みではサマリーは変わりません。
        </p>
        {info ? (
          <>
            <p>
              チェック：{info.total} 件
              {operation && (
                <>
                  {" "}
                  ／ 除外後 {operation.total}{" "}
                  件（一部除外と保留は残った判定に含む）
                </>
              )}
            </p>
            <dl className="health-check-counts">
              {statuses.map((s) => (
                <div key={s}>
                  <dt>
                    <Button
                      variant="link"
                      isInline
                      aria-pressed={filters[2] === s}
                      onClick={() => filterCard(s)}
                    >
                      {label(s)}
                    </Button>
                  </dt>
                  <dd>{counts[s] || 0} 件</dd>
                  {operation && ["WARN", "FAIL"].includes(s) && (
                    <dd>
                      <small>
                        元 {operation.original[s] || 0} ／ 完全除外{" "}
                        {operation.removed[s] || 0}
                      </small>
                    </dd>
                  )}
                </div>
              ))}
            </dl>
            {operation && (
              <dl aria-label="除外の内訳" className="health-check-counts">
                {cards.map((s, i) => (
                  <div key={s}>
                    <dt>
                      <Button
                        isInline
                        variant="link"
                        aria-pressed={filters[2] === s}
                        onClick={() => filterCard(s)}
                      >
                        {cardLabel(s)}
                      </Button>
                    </dt>
                    <dd>
                      {
                        [
                          info.total - operation.total,
                          operation.partial,
                          operation.held,
                        ][i]
                      }{" "}
                      件
                    </dd>
                  </div>
                ))}
              </dl>
            )}
            <Title headingLevel="h3" size="lg">
              Profile 別サマリー
            </Title>
            <div
              className="account-table-scroll"
              tabIndex={0}
              aria-label="Profile 別サマリーを横スクロール"
            >
              <table className="account-table" aria-label="Profile 別サマリー">
                <thead>
                  <tr>
                    <th>Profile</th>
                    {operation && <th>運用判定</th>}
                    <th>{operation ? "除外後 ／ 元" : "全件"}</th>
                    {operation && <th>完全除外 ／ 一部 ／ 保留</th>}
                    {statuses.map((s) => (
                      <th key={s}>{label(s)}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {(operation?.profiles ?? info.summary.profiles).map(
                    (p: any) => (
                      <tr key={p.profile}>
                        <th scope="row">{p.profile}</th>
                        {operation && (
                          <td>
                            {label(p.result)}
                            {p.ignored_unknown && (
                              <small>（UNKNOWN 参考）</small>
                            )}
                          </td>
                        )}
                        <td>
                          {p.total}
                          {operation &&
                            " ／ " +
                              (p.total +
                                (p.removed.FAIL || 0) +
                                (p.removed.WARN || 0))}
                        </td>
                        {operation && (
                          <td>
                            {(p.removed.FAIL || 0) + (p.removed.WARN || 0)} ／{" "}
                            {p.partial} ／ {p.held}
                          </td>
                        )}
                        {statuses.map((s) => (
                          <td key={s}>
                            {p.counts[s] || 0}
                            {operation && ["WARN", "FAIL"].includes(s) && (
                              <small>
                                （元 {p.original[s] || 0} ／ 除外{" "}
                                {p.removed[s] || 0}）
                              </small>
                            )}
                          </td>
                        ))}
                      </tr>
                    ),
                  )}
                </tbody>
              </table>
            </div>
          </>
        ) : (
          <p>サマリーを読み込み中…</p>
        )}
      </section>
      <Title headingLevel="h3" size="lg">
        機器別の確認項目
      </Title>
      <div className="health-check-filters">
        {(
          [
            ["host", "機器"],
            ["profile", "Profile"],
            ["status", "判定"],
          ] as const
        ).map(([key, name], index) => (
          <FormGroup key={key} label={name} fieldId={`check-${ident}-${key}`}>
            <FormSelect
              id={`check-${ident}-${key}`}
              aria-label={`Checklist の${name}`}
              value={filters[index]}
              onChange={(_, next) => change(index, next)}
            >
              <FormSelectOption value="" label="すべて" />
              {(key === "status"
                ? [...statuses, ...cards]
                : info?.filters[key] || []
              ).map((item: string) => (
                <FormSelectOption
                  key={item}
                  value={item}
                  label={key === "status" ? cardLabel(item) : item}
                />
              ))}
            </FormSelect>
          </FormGroup>
        ))}
        <Button variant="secondary" onClick={clear}>
          絞り込みを解除
        </Button>
      </div>
    </>
  );
}
