import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";

export function CLIResultImport({
  project,
  scope,
  request,
  change,
  open,
}: {
  project: string;
  scope: string;
  request: (path: string) => Promise<any>;
  change: (path: string, body: any) => Promise<any>;
  open: (item: any) => void;
}) {
  const [id, setId] = useState("");
  const [phase, setPhase] = useState("before");
  const [preview, setPreview] = useState<any>(null);
  const [job, setJob] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const key = useRef("");
  const generation = useRef(0);
  const [poll, setPoll] = useState(0);
  const activeJob =
    job && ["queued", "running", "cancel_requested"].includes(job.state);
  useEffect(() => {
    generation.current++;
    setPreview(null);
    setJob(null);
    setError("");
    setBusy(false);
    key.current = "";
    return () => {
      generation.current++;
    };
  }, [project, scope, id, phase]);
  useEffect(() => {
    if (!activeJob) return;
    let active = true;
    const timer = window.setTimeout(
      () => {
        request(`jobs/${job.id}`)
          .then((value) => {
            if (active) {
              setJob(value);
              setPoll(0);
            }
          })
          .catch((e) => {
            if (active) {
              setError(e.message);
              if (!e.status || e.status >= 500 || e.status === 429)
                setPoll((n) => n + 1);
              else setJob(null);
            }
          });
      },
      Math.min(30000, 1500 * 2 ** Math.min(poll, 4)),
    );
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [job, poll]);
  async function act(start: boolean) {
    const ticket = generation.current;
    setBusy(true);
    setError("");
    if (start) key.current ||= crypto.randomUUID().replaceAll("-", "");
    try {
      const value = await change(
        `projects/${project}/cli-result-${start ? "jobs" : "preview"}`,
        {
          scope_id: scope,
          change_id: id,
          phase,
          ...(start
            ? { confirmation: preview.confirmation, request_key: key.current }
            : {}),
        },
      );
      if (ticket === generation.current) {
        if (start) setJob(value);
        else {
          setPreview(value);
          key.current = "";
        }
      }
    } catch (e: any) {
      if (ticket === generation.current) setError(e.message);
    } finally {
      if (ticket === generation.current) setBusy(false);
    }
  }
  return (
    <details className="cli-result-import">
      <summary>CLI の収集結果を取り込む</summary>
      <Title headingLevel="h2">CLI Health 結果の登録</Title>
      <p>
        ヘッダーで取込元の Fabric を一つ選択してください。Fabric の operations
        にある機器収集結果を検証して固定コピーを作成します。機器への接続・元データの変更は行いません。
      </p>
      <p>
        組み込み profile の before・after・inspection
        が対象です。独自の保存先・profile、未完了の結果は現在対象外です。
      </p>
      <FormGroup label="CLI change ID" fieldId="cli-result-change">
        <TextInput
          id="cli-result-change"
          value={id}
          isDisabled={busy || !!activeJob}
          onChange={(_, value) => setId(value)}
        />
      </FormGroup>
      <FormGroup label="収集 phase" fieldId="cli-result-phase">
        <FormSelect
          id="cli-result-phase"
          value={phase}
          isDisabled={busy || !!activeJob}
          onChange={(_, value) => setPhase(value)}
        >
          <FormSelectOption value="before" label="before / inspection" />
          <FormSelectOption value="after" label="after" />
        </FormSelect>
      </FormGroup>
      <Button
        variant="secondary"
        isDisabled={!id || !scope || busy || !!activeJob}
        onClick={() => act(false)}
      >
        CLI 結果を確認
      </Button>
      {error && <Alert isInline variant="danger" title={error} />}
      {busy && <p role="status">CLI 結果を検証しています…</p>}
      {preview && (
        <>
          <p>
            目的: {preview.purpose} ／ 判定: {preview.assessment} ／{" "}
            {preview.hosts.length} 台 ／{" "}
            {(preview.source_bytes / 1024 ** 2).toFixed(1)} MiB
          </p>
          <p>
            対象: {preview.hosts.join("、")} ／ Profile:{" "}
            {preview.profiles.join("、")}
          </p>
          <p>収集完了: {new Date(preview.completed_at).toLocaleString()}</p>
          <details>
            <summary>表示ソースデータ</summary>
            <code>{preview.source_path}</code>
          </details>
          <p>
            {preview.reusable_before
              ? "取込後、収集・正常性確認の after で比較元に選択できます。接続認証は改めて指定します。"
              : "結果の閲覧・取得に使用できます。after の比較元としては使用できません。"}
          </p>
          <Button isDisabled={busy || !!job} onClick={() => act(true)}>
            確認した結果を取り込む
          </Button>
        </>
      )}
      {job && (
        <>
          <p role="status">
            取込状態: {job.state}
            {job.error ? `（${job.error}）` : ""}
          </p>
          {activeJob && (
            <Button
              variant="secondary"
              isDisabled={busy || job.state === "cancel_requested"}
              onClick={async () => {
                try {
                  await change(`jobs/${job.id}/cancel`, {
                    reason: "利用者による CLI 結果取込の中断",
                  });
                  setPoll((n) => n + 1);
                } catch (e: any) {
                  setError(e.message);
                }
              }}
            >
              取込を中断
            </Button>
          )}
          {job.state === "succeeded" && (
            <Button
              onClick={() =>
                open({
                  id: job.id,
                  purpose: preview.purpose,
                  completed_at: preview.completed_at,
                })
              }
            >
              取り込んだ結果を表示
            </Button>
          )}
        </>
      )}
    </details>
  );
}
