import React, { useEffect, useState } from "react";
import { Alert, Button, Title } from "@patternfly/react-core";

function bytes(value: number | null) {
  if (value === null) return "取得不能";
  const unit =
    value >= 1024 ** 3 ? 3 : value >= 1024 ** 2 ? 2 : value >= 1024 ? 1 : 0;
  return `${(value / 1024 ** unit).toLocaleString(undefined, { maximumFractionDigits: 2 })} ${["B", "KiB", "MiB", "GiB"][unit]}`;
}
function count(value: number | null) {
  return value === null
    ? "観測不足"
    : value.toLocaleString(undefined, { maximumFractionDigits: 1 });
}
export function AuditUsage({ get }: { get: (path: string) => Promise<any> }) {
  const [data, setData] = useState<any>(null),
    [error, setError] = useState("");
  const [tick, setTick] = useState(0),
    [loading, setLoading] = useState(true);
  useEffect(() => {
    let live = true;
    setLoading(true);
    setError("");
    get("admin/audit/usage")
      .then((value) => {
        if (live) setData(value);
      })
      .catch((e) => {
        if (live) {
          setData(null);
          setError(e.message);
        }
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [tick]);
  return (
    <section aria-label="監査ログの使用量">
      <Title headingLevel="h2" size="lg">
        監査ログの使用量・容量予測
      </Title>
      <p>自動ポーリングは行いません。現在値を確認する際に更新してください。</p>
      <Button
        variant="secondary"
        isDisabled={loading}
        onClick={() => setTick((v) => v + 1)}
      >
        使用量を更新
      </Button>
      {error && <Alert isInline variant="danger" title={error} />}
      {data && (
        <>
          {data.audit_warning && (
            <Alert
              isInline
              variant="warning"
              title="監査ログの件数または本文量が警告値に達しています。保持期間と保存先の容量を確認してください。"
            />
          )}
          {data.capacity.status !== "ok" && (
            <Alert
              isInline
              variant={
                data.capacity.status === "warning" ? "warning" : "danger"
              }
              title={
                data.capacity.status === "warning"
                  ? "管理領域の空き容量・inode が警告値に達しています。"
                  : "容量保護により新しい変更を保留しています。管理領域の空きを確保してください。"
              }
            />
          )}
          <dl className="audit-usage-grid">
            <dt>監査件数</dt>
            <dd>{count(data.events)} 件</dd>
            <dt>監査本文量（UTF-8）</dt>
            <dd>{bytes(data.payload_bytes)}</dd>
            <dt>管理 DB ファイル全体</dt>
            <dd>{bytes(data.database_bytes)}</dd>
            <dt>管理 DB 使用中／再利用可能</dt>
            <dd>
              {bytes(data.database_used_bytes)} /{" "}
              {bytes(data.database_reusable_bytes)}
            </dd>
            <dt>DB 付随ファイル</dt>
            <dd>{bytes(data.database_auxiliary_bytes)}</dd>
            <dt>計算に使用した完全な UTC 日</dt>
            <dd>{data.complete_days} 日（最大 7 日）</dd>
            <dt>1 日平均の追加件数／本文量</dt>
            <dd>
              {count(data.daily_events)} /{" "}
              {data.daily_payload_bytes === null
                ? "観測不足"
                : bytes(data.daily_payload_bytes)}
            </dd>
            <dt>{data.retention_days} 日保持時の件数／本文量予測</dt>
            <dd>
              {count(data.retention_forecast_events)} /{" "}
              {data.retention_forecast_payload_bytes === null
                ? "観測不足"
                : bytes(data.retention_forecast_payload_bytes)}
            </dd>
            <dt>監査警告値（いずれか）</dt>
            <dd>
              {count(data.warning_events)} 件 /{" "}
              {bytes(data.warning_payload_bytes)}
            </dd>
            <dt>filesystem の使用可能な空き</dt>
            <dd>
              {bytes(data.capacity.available_bytes)} /{" "}
              {data.capacity.available_percent?.toFixed(1) ?? "取得不能"}%
            </dd>
            <dt>追加書込の保護余裕</dt>
            <dd>{bytes(data.capacity.hold_reserve_bytes)}</dd>
            <dt>容量不足時の保守記録予算</dt>
            <dd>
              {bytes(data.emergency_used_bytes)} 使用 /{" "}
              {bytes(data.emergency_budget_bytes)}
            </dd>
          </dl>
          <p>
            本文量と予測には SQLite の
            index・outbox・アカウント情報等を含みません。管理 DB
            全体の必要容量や将来の増加を保証する値ではありません。削除後の空き
            page は再利用し、ファイルを即時縮小しません。
          </p>
          <p>
            計測開始後の完全な日がない場合は観測不足です。警告値はログを自動削除する上限ではありません。
          </p>
          <p>取得時刻: {data.as_of}</p>
          <details>
            <summary>同等の CLI</summary>
            <pre style={{ overflowX: "auto" }}>{data.cli}</pre>
          </details>
        </>
      )}
    </section>
  );
}
