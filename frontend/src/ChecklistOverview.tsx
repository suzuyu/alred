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
  filters,
  change,
  clear,
}: {
  ident: string;
  result: string;
  info: any;
  maintenanceReview?: boolean;
  filters: string[];
  change: (index: number, value: string) => void;
  clear: () => void;
}) {
  const counts = info?.summary?.counts;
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
          {maintenanceReview ? "元の Checklist（計画停止を含む）" : "全体サマリー"}
        </Title>
        <p>
          全体判定：
          <Label
            color={
              result === "PASS"
                ? "green"
                : result === "FAIL" || result === "PLAN_ERROR"
                  ? "red"
                  : "grey"
            }
          >
            {label(result)}
          </Label>
        </p>
        <p>
          この実行の全件を集計しています。下の絞り込みではサマリーは変わりません。
        </p>
        {info ? (
          <>
            <p>チェック：{info.total} 件</p>
            <dl className="health-check-counts">
              {statuses.map((s) => (
                <div key={s}>
                  <dt>{label(s)}</dt>
                  <dd>{counts[s] || 0} 件</dd>
                </div>
              ))}
            </dl>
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
                    <th>全件</th>
                    {statuses.map((s) => (
                      <th key={s}>{label(s)}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {info.summary.profiles.map((p: any) => (
                    <tr key={p.profile}>
                      <th scope="row">{p.profile}</th>
                      <td>{p.total}</td>
                      {statuses.map((s) => (
                        <td key={s}>{p.counts[s] || 0}</td>
                      ))}
                    </tr>
                  ))}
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
              {(info?.filters[key] || []).map((item: string) => (
                <FormSelectOption
                  key={item}
                  value={item}
                  label={key === "status" ? label(item) : item}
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
