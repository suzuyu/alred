import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  FormGroup,
  FormSelect,
  FormSelectOption,
  Spinner,
} from "@patternfly/react-core";
import { downloadFile } from "./download";

export function CollectionExport({
  project,
  scope,
  hostnames,
  generation,
  get,
  change,
}: {
  project: string;
  scope: string;
  hostnames: string[];
  generation: string | null;
  get: (path: string) => Promise<any>;
  change: (path: string, body: object) => Promise<any>;
}) {
  const [include, setInclude] = useState("config"),
    [skip, setSkip] = useState(false);
  const [configContent, setConfigContent] = useState("sanitized"),
    [acknowledge, setAcknowledge] = useState(false);
  const [preview, setPreview] = useState<any>(null),
    [job, setJob] = useState<any>(null);
  const [pollAttempt, setPollAttempt] = useState(0);
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const ticket = useRef(0);
  const names = JSON.stringify(hostnames);
  const path = `projects/${encodeURIComponent(project)}/collection-export`;
  useEffect(() => {
    ticket.current++;
    setPreview(null);
    setJob(null);
    setError("");
    setBusy(false);
    return () => {
      ticket.current++;
    };
  }, [
    project,
    scope,
    names,
    generation,
    include,
    skip,
    configContent,
    acknowledge,
  ]);
  useEffect(() => {
    if (!job || !["queued", "running", "cancel_requested"].includes(job.state))
      return;
    let active = true;
    const timer = window.setTimeout(
      () =>
        get(`jobs/${job.id}`)
          .then((value) => {
            if (active) {
              setJob(value);
              setPollAttempt(0);
              setError("");
            }
          })
          .catch((e) => {
            if (active) {
              const retry = !e.status || e.status >= 500 || e.status === 429;
              setError(
                `${retry ? "状態を取得できませんでした。再確認しています。" : "状態の取得を停止しました。"}${e.message}`,
              );
              if (retry) setPollAttempt((attempt) => attempt + 1);
            }
          }),
      Math.min(30000, 1500 * 2 ** Math.min(pollAttempt, 5)),
    );
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [job, pollAttempt]);
  async function act(action: "preview" | "start" | "cancel") {
    const current = ticket.current;
    setBusy(true);
    setError("");
    try {
      if (action === "preview") {
        const value = await change(path + "-preview", {
          scope_id: scope || null,
          hostnames,
          include: include === "config-only" ? "config" : include,
          with_device_summary: include === "config",
          config_content: include === "logs" ? "sanitized" : configContent,
          acknowledge_sensitive_config: acknowledge,
          on_missing: skip ? "skip-host" : "error",
        });
        if (current === ticket.current) {
          setPreview(value);
          setJob(null);
        }
      } else if (action === "start") {
        const value = await change(path + "-jobs", {
          scope_id: scope || null,
          confirmation: preview.confirmation,
          request_key: crypto.randomUUID().replaceAll("-", ""),
        });
        if (current === ticket.current) setJob(value);
      } else {
        const value = await change(`jobs/${job.id}/cancel`, {
          reason: "機器一覧の ZIP 生成を利用者が取消",
        });
        if (current === ticket.current) setJob(value);
      }
    } catch (e: any) {
      if (current === ticket.current) setError(e.message);
    } finally {
      if (current === ticket.current) setBusy(false);
    }
  }
  const active =
    job && ["queued", "running", "cancel_requested"].includes(job.state);
  const labels: Record<string, string> = {
    queued: "生成待ち",
    running: "ZIP を生成中",
    cancel_requested: "取消を要求しました",
    cancelled: "取消済み",
    failed: "生成失敗",
    unknown: "要確認",
    succeeded: "ZIP 生成完了",
  };
  return (
    <details>
      <summary>Config・収集ログを一括ダウンロード</summary>
      <section aria-label="保存済みデータの一括取得">
        <p>
          一覧の絞り込みに一致する {hostnames.length}{" "}
          台が対象です。機器ごとの最新成功データを使用します。機器へ接続しません。
        </p>
        <FormGroup label="ZIP の内容" fieldId="saved-export-include">
          <FormSelect
            id="saved-export-include"
            value={include}
            onChange={(_, v) => {
              setInclude(v);
              setAcknowledge(false);
            }}
            isDisabled={!!active || busy}
          >
            <FormSelectOption value="config" label="機器一覧＋最新 Config" />
            <FormSelectOption value="config-only" label="機器 Config のみ" />
            <FormSelectOption value="logs" label="最新収集ログ" />
            <FormSelectOption value="all" label="最新 Config＋収集ログ" />
          </FormSelect>
        </FormGroup>
        {include !== "logs" && (
          <FormGroup
            label="Config のダウンロード方式"
            fieldId="saved-export-content"
          >
            <FormSelect
              id="saved-export-content"
              value={configContent}
              onChange={(_, v) => {
                setConfigContent(v);
                setAcknowledge(false);
              }}
              isDisabled={!!active || busy}
            >
              <FormSelectOption value="sanitized" label="秘密値除去版" />
              <FormSelectOption
                value="verbatim"
                label="原文版（秘密値を含む可能性あり）"
              />
            </FormSelect>
          </FormGroup>
        )}
        {include !== "logs" && configContent === "verbatim" && (
          <>
            <Alert
              isInline
              variant="warning"
              title="原文 Config は秘密値を含む可能性があります。対象全機器の原文閲覧・取得権限が必要です。収集ログは秘密値除去版です。"
            />
            <Checkbox
              id="saved-export-sensitive"
              label="原文 Config に秘密値が含まれることを確認しました"
              isChecked={acknowledge}
              onChange={(_, checked) => setAcknowledge(checked)}
              isDisabled={!!active || busy}
            />
          </>
        )}
        {include === "config-only" && (
          <p>
            機器一覧と収集ログは含みません。取得元・除外理由の確認用に
            manifest.json と README.txt を同梱します。
          </p>
        )}
        <Checkbox
          id="saved-export-skip"
          label="必要な成果物が未取得の機器を除外する（除外理由は manifest に記載）"
          isChecked={skip}
          onChange={(_, v) => setSkip(v)}
          isDisabled={!!active || busy}
        />
        <Button
          onClick={() => act("preview")}
          isDisabled={
            busy ||
            !!active ||
            !hostnames.length ||
            (include !== "logs" && configContent === "verbatim" && !acknowledge)
          }
        >
          取得内容を確認
        </Button>
        {error && <Alert isInline variant="danger" title={error} />}
        {preview && (
          <>
            <p>
              対象 {preview.count} 台／取得可能 {preview.included}{" "}
              台。原本合計の目安：
              {(preview.source_bytes / 1024 ** 2).toFixed(2)}{" "}
              MiB（圧縮後の容量とは異なります）。確認の有効期間は 20 分です。
            </p>
            {preview.excluded.length > 0 && (
              <Alert
                isInline
                variant="warning"
                title={`一部取得：除外 ${preview.excluded.join(", ")}`}
              />
            )}
            <details>
              <summary>機器ごとの取得世代</summary>
              <ul>
                {preview.entries.map((entry: any) => (
                  <li key={entry.device_id + entry.kind}>
                    {entry.device_id} / {entry.kind}：
                    {entry.collected_at || "未取得"}
                  </li>
                ))}
              </ul>
            </details>
            <Button
              variant="primary"
              onClick={() => act("start")}
              isDisabled={busy || !!job}
            >
              ZIP を生成
            </Button>
            <details>
              <summary>同等の CLI</summary>
              <p>
                確認済み世代を再現します。同じサーバー上で 20
                分以内に実行してください。
              </p>
              <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
                {preview.cli}
              </pre>
              <Button
                variant="link"
                onClick={() =>
                  navigator.clipboard
                    .writeText(preview.cli)
                    .catch(() =>
                      setError(
                        "コピーできませんでした。コマンドを選択してコピーしてください。",
                      ),
                    )
                }
              >
                CLI をコピー
              </Button>
            </details>
          </>
        )}
        {job && (
          <div role="status">
            {active && <Spinner size="md" aria-label="ZIP 生成を実行中" />}
            <p>{labels[job.state] || job.state}</p>
            {job.error && (
              <Alert
                isInline
                variant="danger"
                title={`生成を完了できませんでした：${job.error}`}
              />
            )}
            {active && (
              <Button
                variant="secondary"
                onClick={() => act("cancel")}
                isDisabled={busy || job.state === "cancel_requested"}
              >
                生成を中断
              </Button>
            )}
            {job.state === "succeeded" && (
              <Button
                onClick={() =>
                  downloadFile(get, `jobs/${job.id}/download`).catch((e) =>
                    setError(e.message),
                  )
                }
              >
                ZIP をダウンロード
              </Button>
            )}
          </div>
        )}
      </section>
    </details>
  );
}
