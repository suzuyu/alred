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

type Archive = {
  stage: "packing" | "verifying";
  files_done: number;
  files_total: number;
  bytes_done: number;
  bytes_total: number;
};

function ArchiveProgress({ archive }: { archive: Archive }) {
  const { files_done, files_total, bytes_done, bytes_total } = archive;
  const fraction = bytes_total
    ? bytes_done / bytes_total
    : files_done / Math.max(1, files_total);
  // A trailing empty file still needs an integrity check and ZIP entry.
  const percent = files_done === files_total ? 100 : Math.min(99, Math.floor(100 * fraction));
  const [unit, divisor] = bytes_total >= 1024 ** 2
    ? ["MiB", 1024 ** 2]
    : bytes_total >= 1024 ? ["KiB", 1024] : ["B", 1];
  const format = (value: number) =>
    (value / divisor).toLocaleString("ja-JP", { maximumFractionDigits: 2 });
  return (
    <>
      {archive.stage === "packing" && (
        <Progress title="ZIP への格納率" value={percent} label={`${percent}%`} />
      )}
      <p>
        格納済み {files_done.toLocaleString("ja-JP")} / {files_total.toLocaleString("ja-JP")} ファイル
        {" ／ "}処理量（圧縮前） {format(bytes_done)} / {format(bytes_total)} {unit}
      </p>
    </>
  );
}

export function JobProgress({ job, label, children, operationPhase }: { job: any; label: string; operationPhase?: string; children?: React.ReactNode }) {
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
  const archiving = progress?.phase === "archiving";
  const archive = archiving && job.state === "running" && progress.archive;
  let phaseLabel = phases[progress?.phase] || "処理を開始しています";
  if (job.state === "queued") phaseLabel = "実行待ち";
  else if (job.state === "cancel_requested")
    phaseLabel = archiving
      ? "ZIP 作成の中断待ち"
      : "中断待ち：送信中のコマンドの応答またはタイムアウトを待っています";
  else if (archive?.stage === "verifying") phaseLabel = "ダウンロード用 ZIP を検証中";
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
          {active && <p>{operationPhase ?? phaseLabel}</p>}
        </div>
      </div>
      <p>
        経過時間：{Math.floor(elapsed / 60)} 分 {elapsed % 60} 秒
        {progress?.updated_at && (
          <>
            {" "}
            ／ {operationPhase ? "進捗の最終更新" : "収集状況の最終更新"}：
            {new Intl.DateTimeFormat("ja-JP", {
              hour: "2-digit",
              minute: "2-digit",
              second: "2-digit",
              timeZoneName: "short",
            }).format(new Date(progress.updated_at * 1000))}
          </>
        )}
      </p>
      {archive && <ArchiveProgress archive={archive} />}
      {active && !operationPhase && job.state !== "cancel_requested" && (
        <p>
          {archiving
            ? "格納後に ZIP を検証し、成果物を公開します。"
            : "実行状態の変更を受信して更新します。コマンド応答待ちの間は収集状況が変わらない場合があります。"}
          画面を閉じても実行は継続します。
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
        </>
      )}
      {children}
      {!!rows.length && (
        <>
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
