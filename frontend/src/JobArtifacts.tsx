import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Title,
  TextInput,
} from "@patternfly/react-core";
export function JobArtifacts({
  request,
  change,
}: {
  request: (path: string) => Promise<any>;
  change: (body: object) => Promise<any>;
}) {
  const [data, setData] = useState<any>(null),
    [selected, setSelected] = useState<any>(null);
  const [days, setDays] = useState("30"),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  const [confirm, setConfirm] = useState(""),
    [reason, setReason] = useState(""),
    [password, setPassword] = useState("");
  async function load(before?: number) {
    setBusy(true);
    setError("");
    setSelected(null);
    setPassword("");
    try {
      setData(
        await request(
          "admin/job-artifacts?" +
            new URLSearchParams({
              older_than_days: days,
              ...(before ? { before: String(before) } : {}),
            }),
        ),
      );
    } catch (e) {
      setData(null);
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    void load();
  }, []);
  async function purge(action = "purge") {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const value = await change({
        action,
        job_id: selected.job_id,
        confirmation: selected.confirmation,
        confirm_job: confirm,
        reason,
        current_password: password,
      });
      setNotice(
        value.status === "deleted"
          ? "成果物を整理しました。実行履歴と hash は保持しています。"
          : value.status === "regenerated"
            ? "ZIP を再生成しました。"
            : value.message,
      );
      await load();
    } catch (e) {
      setError((e as Error).message);
      setSelected(null);
    } finally {
      setBusy(false);
      setPassword("");
    }
  }
  return (
    <Card>
      <CardBody>
        <Title headingLevel="h2">ジョブ成果物の整理</Title>
        <p>
          全 Project の台帳・収集・解析 ZIP が対象です。成功した job
          の配布用成果物のみ整理できます。実行中・失敗・取消・要確認の証跡は保護します。自動削除は行いません。
        </p>
        <label htmlFor="artifact-days">完了からの経過日数（0～3650 日）</label>
        <TextInput
          id="artifact-days"
          type="number"
          min={0}
          max={3650}
          value={days}
          isDisabled={busy}
          onChange={(_, v) => {
            setDays(v);
            setData(null);
            setSelected(null);
          }}
        />
        <Button
          variant="secondary"
          isDisabled={busy || !/^\d+$/.test(days) || Number(days) > 3650}
          onClick={() => void load()}
        >
          整理候補を確認
        </Button>
        {error && <Alert isInline variant="danger" title={error} />}
        {notice && <Alert isInline variant="info" title={notice} />}
        {data && (
          <>
            {data.storage_usage && (
              <details>
                <summary>
                  保存データの容量内訳（登録 Project・Web 管理領域）
                </summary>
                <p>
                  ファイル本文の合計です。共有ファイルは重複計上しません。未登録の
                  CLI 保存先は含みません。
                </p>
                <ul>
                  {Object.entries(data.storage_usage.categories).map(
                    ([key, value]: [string, any]) => (
                      <li key={key}>
                        {
                          (
                            {
                              operations: "実行原本・固定入力",
                              archives: "Operation archive",
                              collections: "機器別 Config・ログ",
                              config_git: "Config Git",
                              download_zip: "取得用 ZIP",
                              read_cache: "archive 閲覧キャッシュ",
                              web_management: "Web 管理データ",
                              project_other: "台帳・設定など",
                            } as any
                          )[key]
                        }
                        : {value.bytes.toLocaleString()} bytes
                      </li>
                    ),
                  )}
                </ul>
                {!data.storage_usage.complete && (
                  <p>部分集計です：{data.storage_usage.warnings.join(" ")}</p>
                )}
              </details>
            )}
            <p>
              このページの整理可能な容量:{" "}
              {data.candidate_bytes.toLocaleString()}{" "}
              bytes（実際の空き容量増加とは異なる場合があります）
            </p>
            <details>
              <summary>同等の CLI</summary>
              <pre style={{ whiteSpace: "pre-wrap" }}>{data.cli}</pre>
            </details>
            <div className="account-table-scroll">
              <table
                className="account-table"
                aria-label="ジョブ成果物"
                style={{ minWidth: 1200 }}
              >
                <thead>
                  <tr>
                    <th>Job ID</th>
                    <th>Project ID</th>
                    <th>完了・最終更新</th>
                    <th>ZIP 容量 (bytes)</th>
                    <th>原本・入力 (bytes)</th>
                    <th>状態</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((row: any) => (
                    <tr key={row.job_id}>
                      <td>{row.job_id}</td>
                      <td>{row.project_id}</td>
                      <td>{row.completed_at}</td>
                      <td>{row.bytes.toLocaleString()}</td>
                      <td>{row.source_bytes?.toLocaleString() ?? "—"}</td>
                      <td>
                        {row.status === "available"
                          ? "整理可能"
                          : row.status === "pending"
                            ? "整理保留"
                            : row.status === "zip_absent"
                              ? "ZIP なし（再生成可能）"
                              : row.reason}
                      </td>
                      <td>
                        {row.confirmation && (
                          <Button
                            variant="link"
                            isDisabled={busy}
                            onClick={() => {
                              setSelected(row);
                              setConfirm("");
                              setReason("");
                              setPassword("");
                            }}
                          >
                            整理内容を確認
                          </Button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {data.items.length === 0 && (
              <p>条件に一致する job はありません。</p>
            )}
            {data.next_before && (
              <Button
                isDisabled={busy}
                onClick={() => void load(data.next_before)}
              >
                次の成果物
              </Button>
            )}
          </>
        )}
        {selected && (
          <section aria-label="成果物整理の確認">
            <Title headingLevel="h3">
              {selected.kind === "collection-zip"
                ? "取得用 ZIP の整理・再生成"
                : "台帳 ZIP を削除（復旧不可）"}
            </Title>
            {selected.kind === "collection-zip" && (
              <p>
                原本・比較元は削除しません。固定したファイル一覧から ZIP
                を再生成できます。
              </p>
            )}
            <p>
              対象 job: <code>{selected.job_id}</code> /{" "}
              {selected.bytes.toLocaleString()}{" "}
              bytes。必要な場合は先に実行履歴からダウンロードしてください。
            </p>
            <label htmlFor="artifact-confirm">削除対象の job ID を再入力</label>
            <TextInput
              id="artifact-confirm"
              value={confirm}
              onChange={(_, v) => setConfirm(v)}
            />
            <label htmlFor="artifact-reason">整理理由</label>
            <TextInput
              id="artifact-reason"
              value={reason}
              maxLength={500}
              onChange={(_, v) => setReason(v)}
            />
            <label htmlFor="artifact-password">自分の現在のパスワード</label>
            <TextInput
              id="artifact-password"
              value={password}
              type="password"
              autoComplete="current-password"
              onChange={(_, v) => setPassword(v)}
            />
            <Button
              variant="danger"
              isDisabled={
                busy ||
                confirm !== selected.job_id ||
                !reason.trim() ||
                !password
              }
              onClick={() => void purge()}
            >
              再認証して成果物を削除
            </Button>
            {selected.kind === "collection-zip" &&
              (selected.status === "zip_absent" ||
                (selected.status === "pending" &&
                  selected.maintenance_action === "regenerate")) && (
                <Button
                  isDisabled={
                    busy ||
                    confirm !== selected.job_id ||
                    !reason.trim() ||
                    !password
                  }
                  onClick={() => void purge("regenerate")}
                >
                  再認証して ZIP を再生成
                </Button>
              )}
            <details>
              <summary>同等の CLI（成果物削除）</summary>
              <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
                {selected.purge_cli +
                  " --reason '" +
                  (reason || "取得済みの配布用 ZIP を整理").replace(
                    /'/g,
                    `'"'"'`,
                  ) +
                  "'"}
              </pre>
              {selected.regenerate_cli && (
                <>
                  <p>ZIP 再生成</p>
                  <pre
                    style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                  >
                    {selected.regenerate_cli + " --reason 'ZIP 再生成'"}
                  </pre>
                </>
              )}
              <p>CLI は管理 DB の OS 所有者として実行します。</p>
            </details>
          </section>
        )}
      </CardBody>
    </Card>
  );
}
