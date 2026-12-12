import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  Form,
  FormGroup,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { BastionConnection } from "./BastionConnection";
import { JobProgress } from "./JobProgress";
import { useJobState } from "./useJobState";
import { CliCode } from "./OfflineAnalysis";

type Request = (path: string, body?: object) => Promise<any>;
export function LabTransferRecovery({
  project,
  lab,
  generation,
  source,
  server,
  workspace,
  instance,
  prepare,
  request,
  close,
}: {
  project: string;
  lab: string;
  generation: string;
  source: string;
  server: any;
  workspace: string;
  instance: string;
  prepare: boolean;
  request: Request;
  close: () => void;
}) {
  const [connection, setConnection] = useState<any>(null);
  const [jobId, setJobId] = useState("");
  const {
    job: sourceJob,
    error: sourceError,
    refresh: refreshSource,
  } = useJobState(source, request);
  const sourceStopped = sourceJob?.worker_stopped === true;
  const { job, error } = useJobState(jobId, request, !jobId);
  const [result, setResult] = useState<any>(null);
  const [failure, setFailure] = useState("");
  const [busy, setBusy] = useState(false);
  const [stopped, setStopped] = useState(false);
  const [reason, setReason] = useState("");
  const [password, setPassword] = useState("");
  const [snapshot, setSnapshot] = useState("");
  const [recoveryId, setRecoveryId] = useState("");
  const [mode, setMode] = useState<"inspect" | "unlock">("inspect");
  const connectionReady =
    connection?.route_id &&
    (connection.method === "stored-key" ||
      (connection.username?.trim() && connection.password));
  useEffect(() => {
    let alive = true;
    if (job && !["queued", "running", "cancel_requested"].includes(job.state)) {
      setBusy(false);
      if (job.state === "succeeded")
        request(`jobs/${jobId}/artifacts`)
          .then((v) => {
            if (!alive) return;
            setResult(v);
            if (v.data.phase === "INCOMPLETE_INSPECTED")
              setSnapshot(v.data.snapshot_sha256);
          })
          .catch((e) => {
            if (alive) setFailure(e.message);
          });
    }
    return () => {
      alive = false;
    };
  }, [job?.state, jobId, request]);
  async function submit(next: "inspect" | "unlock", resume = false) {
    setBusy(true);
    setFailure("");
    setMode(next);
    try {
      const inventory = await request(`projects/${project}/inventory`);
      const reply = await request(
        `projects/${project}/lab-transfer-recoveries`,
        {
          revision: inventory.revision,
          server_id: server.id,
          server_revision: server.revision,
          lab_id: lab,
          generation_id: generation,
          workspace_id: workspace,
          instance_id: instance,
          prepare_execution: prepare,
          bastion: connection,
          transfer_job: source,
          mode: next,
          ...(next === "unlock"
            ? {
                recovery_snapshot: snapshot,
                confirm_sender_stopped: stopped,
                reason,
                current_password: password,
                ...(resume ? { recovery_id: recoveryId } : {}),
              }
            : {}),
          request_key: crypto.randomUUID().replaceAll("-", ""),
        },
      );
      setJobId(reply.id);
      setResult(null);
      if (next === "unlock" && !resume) setRecoveryId(reply.id);
    } catch (e: any) {
      setFailure(e.message);
      setBusy(false);
    } finally {
      setPassword("");
      setConnection((v: any) =>
        v ? { ...v, password: "", key_passphrase: "" } : null,
      );
    }
  }
  const unlocked = result?.data.phase === "INCOMPLETE_UNLOCKED";
  const resumable =
    mode === "unlock" &&
    job &&
    ["failed", "unknown", "cancelled"].includes(job.state);
  return (
    <section aria-label="未完了転送の復旧">
      <Title headingLevel="h3">未完了転送の復旧（管理者）</Title>
      <Alert
        isInline
        variant="warning"
        title="送信元を停止してから残留状態を確認してください"
      >
        <p>
          対象転送: {source} ／ 実行サーバー: {server.name}。元の worker と CLI
          の送信が停止していることを確認してください。稼働中の Lab
          は停止しません。部分データの削除・転送の再送・起動は行いません。
        </p>
      </Alert>
      {(failure || error || sourceError || job?.error) && (
        <Alert
          isInline
          variant="danger"
          title={failure || error || sourceError || job?.error}
        />
      )}
      {!sourceStopped && (
        <Alert
          isInline
          variant="info"
          title="元の転送 worker の停止が未確認です。復旧操作はまだ実行できません。"
        >
          <Button variant="link" onClick={refreshSource}>
            元の転送 worker の停止状態を更新
          </Button>
        </Alert>
      )}
      {job && (
        <JobProgress
          job={job}
          label={
            busy
              ? mode === "inspect"
                ? "残留状態を確認中"
                : "解錠を確認中"
              : unlocked
                ? "解錠済み"
                : result
                  ? "残留状態の確認完了"
                  : "確認が必要"
          }
        />
      )}
      {result?.data.phase === "INCOMPLETE_INSPECTED" && (
        <>
          <p style={{ overflowWrap: "anywhere" }}>確認時の hash: {snapshot}</p>
          <ul>
            {result.data.placements.map((p: any) => (
              <li key={p.directory} style={{ overflowWrap: "anywhere" }}>
                {p.directory}:{" "}
                {p.exists
                  ? `${p.files} ファイル / ${p.bytes.toLocaleString()} bytes`
                  : "未作成"}
              </li>
            ))}
          </ul>
          <Alert
            isInline
            variant="info"
            title="未完了の配置を確認しました。まだ解錠していません。"
          />
        </>
      )}
      {unlocked && (
        <Alert
          isInline
          variant="success"
          title="対象転送の残留ロックを解錠しました。部分データと元の転送記録は保持しています。"
        />
      )}
      {result?.cli && <CliCode label="復旧の同等 CLI" code={result.cli} />}
      {!unlocked && (
        <Form>
          <BastionConnection
            project={project}
            scope={project}
            request={request}
            value={connection}
            onChange={setConnection}
            routesPath={`projects/${project}/lab-transfer-routes?server_id=${encodeURIComponent(server.id)}`}
            purpose="server"
            disabled={busy}
          />
          {!resumable && (
            <Button
              variant="secondary"
              isDisabled={busy || !connectionReady || !sourceStopped}
              onClick={() => submit("inspect")}
            >
              残留状態を確認（解錠しない）
            </Button>
          )}
          {(snapshot || resumable) && (
            <>
              <Checkbox
                id="lab-recovery-stopped"
                label="元の worker と CLI の送信を停止し、残留状態を確認しました"
                isChecked={stopped}
                isDisabled={busy || Boolean(resumable)}
                onChange={(_, v) => setStopped(v)}
              />
              <FormGroup label="復旧理由" fieldId="lab-recovery-reason">
                <TextInput
                  id="lab-recovery-reason"
                  value={reason}
                  maxLength={500}
                  isDisabled={busy || Boolean(resumable)}
                  onChange={(_, v) => setReason(v)}
                />
              </FormGroup>
              <FormGroup
                label="管理者の現在のパスワード（再認証）"
                fieldId="lab-recovery-password"
              >
                <TextInput
                  id="lab-recovery-password"
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  isDisabled={busy}
                  onChange={(_, v) => setPassword(v)}
                />
              </FormGroup>
              {resumable && (
                <p style={{ overflowWrap: "anywhere" }}>
                  復旧 ID: {recoveryId}
                  。同じ確認・理由で途中の解錠記録を再照合します。データを再送しません。
                </p>
              )}
              <Button
                variant="danger"
                isDisabled={
                  busy ||
                  !sourceStopped ||
                  (resumable && job.worker_stopped !== true) ||
                  !connectionReady ||
                  !snapshot ||
                  !stopped ||
                  !reason.trim() ||
                  !password
                }
                onClick={() => submit("unlock", Boolean(resumable))}
              >
                {resumable
                  ? "同じ復旧記録を再照合"
                  : "確認した転送のロックを解錠"}
              </Button>
            </>
          )}
        </Form>
      )}
      <Button variant="link" isDisabled={busy} onClick={close}>
        復旧画面を閉じる
      </Button>
    </section>
  );
}
