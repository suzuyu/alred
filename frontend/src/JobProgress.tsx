import React, { useEffect, useState } from "react";
import { Pagination, Progress, Spinner, Title } from "@patternfly/react-core";
const phases: Record<string, string> = {
  connecting: "機器への接続を確認中",
  collecting: "機器から収集中",
  analyzing: "正常性を解析・判定中",
  archiving: "ダウンロード用 ZIP を作成中",
  publishing: "成果物を公開中",
};
const states: Record<string, string> = {
  pending: "待機",
  connecting: "接続確認中",
  ready: "接続確認済み",
  collecting: "収集中",
  succeeded: "収集完了",
  failed: "収集失敗",
};
export function JobProgress({ job, label }: { job: any; label: string }) {
  const [now, setNow] = useState(Date.now()),
    [page, setPage] = useState(1);
  const active = ["queued", "running", "cancel_requested"].includes(job.state);
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [active]);
  const progress = job.progress,
    rows = Object.entries(progress?.hosts || {}) as [string, any][];
  const succeeded = rows.filter(([, v]) => v.state === "succeeded").length,
    failed = rows.filter(([, v]) => v.state === "failed").length;
  const start = Date.parse(job.created_at),
    end = active ? now : Date.parse(job.updated_at);
  const elapsed = Math.max(0, Math.floor((end - start) / 1000));
  const count = succeeded + failed;
  const interrupted = !active && job.state !== "succeeded";
  return (
    <section
      className={`job-progress job-progress-${job.state}`}
      aria-label="実行状況"
    >
      <div className="job-progress-title">
        {active && <Spinner size="lg" aria-label="処理中" />}
        <div>
          <Title headingLevel="h2">
            <span role="status">実行状態: {label}</span>
          </Title>
          {active && (
            <p>
              {job.state === "queued"
                ? "実行待ち"
                : job.state === "cancel_requested"
                  ? "中断待ち：送信中のコマンドの応答またはタイムアウトを待っています"
                  : phases[progress?.phase] || "処理を開始しています"}
            </p>
          )}
        </div>
      </div>
      <p>
        経過時間：{Math.floor(elapsed / 60)} 分 {elapsed % 60} 秒
        {progress?.updated_at && (
          <>
            {" "}
            ／ 収集状況の最終更新：
            {new Intl.DateTimeFormat("ja-JP", {
              hour: "2-digit",
              minute: "2-digit",
              second: "2-digit",
              timeZoneName: "short",
            }).format(new Date(progress.updated_at * 1000))}
          </>
        )}
      </p>
      {active && (
        <p>
          実行状態の変更を受信して更新します。コマンド応答待ちの間は収集状況が変わらない場合があります。画面を閉じても実行は継続します。
        </p>
      )}
      {!!rows.length && (
        <>
          <Progress
            title="機器収集の完了率"
            value={(100 * count) / rows.length}
            label={`${count} / ${rows.length} 台（成功 ${succeeded}・失敗 ${failed}）`}
          />
          <p>
            収集後に解析・判定・成果物作成を行います。収集完了は正常性の PASS
            を意味しません。応答済みコマンド数は「応答済み /
            実行予定総数」です。 エラー結果も応答済みに含み、接続確認・SSH
            初期化は数えません。母数が未記録の場合は — と表示します。
          </p>
          <div className="account-table-scroll">
            <table className="account-table" aria-label="機器ごとの収集状況">
              <thead>
                <tr>
                  <th>ホスト名</th>
                  <th>Fabric</th>
                  <th>状態</th>
                  <th>実行中のコマンド</th>
                  <th>応答済みコマンド数</th>
                </tr>
              </thead>
              <tbody>
                {rows.slice((page - 1) * 100, page * 100).map(([host, v]) => (
                  <tr key={host}>
                    <td>{host}</td>
                    <td>{v.fabric_ids?.join(", ") || "—"}</td>
                    <td>
                      {interrupted && !["succeeded", "failed"].includes(v.state)
                        ? "未完了（停止時点）"
                        : states[v.state] || v.state}
                    </td>
                    <td>
                      <code>{v.command || "—"}</code>
                    </td>
                    <td>
                      {v.commands_completed} / {v.commands_total ?? "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {rows.length > 100 && (
            <Pagination
              itemCount={rows.length}
              perPage={100}
              page={page}
              onSetPage={(_, p) => setPage(p)}
              isCompact
            />
          )}
        </>
      )}
    </section>
  );
}
