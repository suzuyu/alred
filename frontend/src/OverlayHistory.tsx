import { overlayPlanStatus } from "./overlayPlanStatus";
import React, { useEffect, useState } from "react";
import { Alert, Button, Title } from "@patternfly/react-core";
import { InlineJob } from "./OfflineAnalysis";
import { openOverlayWork, workDate } from "./overlayWorkNavigation";

const actions: Record<string, string> = {
  before: "Before",
  plan: "再計画",
  apply: "設定投入",
  after: "After",
  save: "設定保存",
  rollback: "切り戻し投入",
  "verify-rollback": "切り戻し後確認",
  "save-rollback": "切り戻し後保存",
};
export function OverlayHistory({
  project,
  scope,
  request,
  category,
}: {
  category?: "active" | "closed";
  project: string;
  scope: string;
  request: (p: string, b?: object) => Promise<any>;
}) {
  const [data, setData] = useState<any>(null),
    [error, setError] = useState(""),
    [selected, setSelected] = useState(""),
    [cursor, setCursor] = useState<number | null>(null),
    [tick, setTick] = useState(0);
  useEffect(() => {
    setCursor(null);
    setSelected("");
  }, [project, scope]);
  useEffect(() => {
    let active = true;
    setData(null);
    setError("");
    setSelected("");
    if (!project) return;
    void request(
      "overlay-work-history?" +
        new URLSearchParams({
          project_id: project,
          scope_id: scope,
          ...(cursor ? { before: String(cursor) } : {}),
        }),
    )
      .then((v) => {
        if (active) setData(v);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [project, scope, cursor, tick]);
  const items = (data?.items || []).filter(
    (v: any) =>
      !category ||
      (category === "closed") ===
        ["completed", "rollback_closed", "cancelled"].includes(v.state),
  );
  const title = category === "active" ? "作業中・要対応" : "作業実績";
  return (
    <section aria-label={`Overlay ${title}`}>
      <Title headingLevel="h2">{title}</Title>
      <p>
        作業単位で各工程の結果・ログを参照します。収集だけの実行履歴とは分けています。工程の処理完了と、設定の検証・作業終了は別の状態です。
      </p>
      <p>
        保持設定は alred 設定 →
        保存データ管理で管理します。期間が経過しても原本は自動削除しません。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <Button
        variant="secondary"
        isDisabled={!project}
        onClick={() => {
          setCursor(null);
          setTick((t) => t + 1);
        }}
      >
        作業実績を更新
      </Button>
      {data && (
        <p>
          表が画面に収まらない場合は、左右にスクロールして各工程を確認できます。
        </p>
      )}
      {data && (
        <div className="account-table-scroll">
          <table
            className="account-table"
            style={{ minWidth: 1100 }}
            aria-label="Overlay 作業実績一覧"
          >
            <thead>
              <tr>
                {[
                  "作業 ID / Change ID",
                  "Fabric / 対象",
                  "作業状態",
                  "開始 / 最終更新 (JST+9)",
                  "保持状態",
                  "結果・ログ",
                ].map((x) => (
                  <th key={x}>{x}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {items.map((v: any) => (
                <tr key={v.id}>
                  <td>
                    <code>{v.id}</code>
                    <br />
                    {v.change_id}
                  </td>
                  <td>
                    {v.scope}
                    <br />
                    {v.target_count} 台
                  </td>
                  <td>
                    {overlayPlanStatus(v)}
                    {v.completion_saved === false && (
                      <>
                        <br />
                        保存せず完了
                        <br />
                        機器正常性：{v.completion_health}
                      </>
                    )}
                  </td>
                  <td>
                    {workDate(v.started_at)}
                    <br />
                    {workDate(v.updated_at)}
                  </td>
                  <td>
                    {v.retention === "expired_preserved"
                      ? "最低保持期間経過・原本保持"
                      : v.retention === "protected"
                        ? "未完了・要確認のため保護"
                        : "保持中"}
                  </td>
                  <td>
                    <Button
                      variant="link"
                      onClick={() => openOverlayWork(v.id)}
                    >
                      作業・比較結果を開く
                    </Button>
                    <details>
                      <summary>
                        各工程の結果・ログ（{v.phases.length} 件）
                      </summary>
                      {v.phases.map((p: any) => (
                        <p key={p.id}>
                          <Button
                            variant="link"
                            onClick={() => setSelected(p.id)}
                          >
                            {actions[p.action] || p.action}：{p.state} /{" "}
                            {workDate(p.updated_at)}
                          </Button>
                        </p>
                      ))}
                    </details>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!items.length && <p>この範囲の{title}はありません。</p>}
        </div>
      )}
      {data?.next_before && (
        <Button onClick={() => setCursor(data.next_before)}>
          次の作業実績
        </Button>
      )}
      {selected && (
        <section aria-label="工程の結果・ログ">
          <InlineJob key={selected} ident={selected} request={request} />
        </section>
      )}
    </section>
  );
}
