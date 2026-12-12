import React, { useState, useEffect } from "react";
import { Alert, Button, Checkbox, Title } from "@patternfly/react-core";
import { useJobState } from "./useJobState";
import { JobProgress } from "./JobProgress";
import { CliCode } from "./OfflineAnalysis";
import { BastionConnection } from "./BastionConnection";

export type ServerConnectionHint = {
  route_id: string;
  method: string;
  username: string;
};

type Request = (path: string, body?: object) => Promise<any>;

function BindingResult({ id, request }: { id: string; request: Request }) {
  const { job, error } = useJobState(id, request);
  const [result, setResult] = useState<any>(null);
  const [failure, setFailure] = useState("");
  useEffect(() => {
    let alive = true;
    if (job?.state === "succeeded")
      request(`jobs/${id}/artifacts`)
        .then((v) => {
          if (alive) setResult(v);
        })
        .catch((e) => {
          if (alive) setFailure(e.message);
        });
    return () => {
      alive = false;
    };
  }, [id, job?.state, request]);
  const active =
    !job || ["queued", "running", "cancel_requested"].includes(job.state);
  return (
    <>
      {job && (
        <JobProgress
          job={job}
          label={
            active
              ? "稼働先を再照合・公開中"
              : job.state === "succeeded"
                ? "稼働先の公開完了"
                : "稼働先の公開は未完了"
          }
        />
      )}
      {(error || failure || job?.error) && (
        <Alert
          isInline
          variant="danger"
          title={error || failure || job?.error}
        />
      )}
      {active && (
        <Button
          variant="secondary"
          isDisabled={job?.state === "cancel_requested"}
          onClick={() =>
            request(`jobs/${id}/cancel`, {
              reason: "利用者による稼働先公開の中断",
            }).catch((e) => setFailure(e.message))
          }
        >
          公開処理を中断
        </Button>
      )}
      {result && (
        <>
          <Alert
            isInline
            variant="success"
            title="確認した稼働先を公開しました。"
          />
          <p>
            SSH 接続・NX-OS
            の正常性は未確認です。機器アクセスを明示的に切り替え、通常の収集画面で
            SSH 鍵と機器認証を確認してください。
          </p>
          <p style={{ overflowWrap: "anywhere" }}>
            公開 binding ID: {result.data.id}
          </p>
          <CliCode label="稼働先公開の同等 CLI" code={result.cli} />
        </>
      )}
    </>
  );
}

export function LabRuntimeBinding({
  project,
  observation,
  request,
  serverConnection,
}: {
  project: string;
  observation: any;
  request: Request;
  serverConnection?: ServerConnectionHint;
}) {
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  const [job, setJob] = useState("");
  const [connection, setConnection] = useState<any>(null);
  const connectionReady =
    !serverConnection ||
    (connection?.route_id === serverConnection.route_id &&
      connection.method === serverConnection.method &&
      (connection.method === "stored-key" ||
        (connection.username === serverConnection.username &&
          connection.password)));
  const fixed = observation.context;
  async function publish() {
    setBusy(true);
    setFailure("");
    try {
      const inventory = await request(`projects/${project}/inventory`);
      const value = await request(`projects/${project}/lab-transfers`, {
        revision: inventory.revision,
        server_id: fixed.server_id,
        server_revision: fixed.server_revision,
        lab_id: fixed.lab_id,
        generation_id: fixed.generation_id,
        workspace_id: fixed.workspace_id,
        instance_id: fixed.instance_id,
        prepare_execution: true,
        reconcile_job: fixed.transfer_id,
        bind_runtime: true,
        runtime_identity_sha256: observation.identity_sha256,
        confirm_runtime_binding: confirmed,
        bastion: serverConnection ? connection : null,
        request_key: crypto.randomUUID().replaceAll("-", ""),
      });
      setJob(value.id);
    } catch (e: any) {
      setFailure(e.message);
    } finally {
      setBusy(false);
      setConnection((v: any) =>
        v ? { ...v, password: "", key_passphrase: "" } : null,
      );
      setConfirmed(false);
    }
  }
  return (
    <section aria-label="稼働先の公開">
      <Title headingLevel="h4">確認した稼働先を公開</Title>
      <p>
        実行サーバー: {fixed.server_id} / instance: {fixed.instance_id}
      </p>
      <p style={{ overflowWrap: "anywhere" }}>
        生成世代: {fixed.generation_id} / 実行フォルダー:{" "}
        {fixed.execution_directory}
      </p>
      <p>
        上の機器名・管理 IP・Container
        を接続先の記録に固定します。公開直前に再照合し、変更があれば中止します。起動・設定投入は行いません。
      </p>
      {failure && <Alert isInline variant="danger" title={failure} />}
      {!job && (
        <>
          {serverConnection && (
            <>
              <p>
                確認時と同じ SSH
                経路・認証方式・ユーザー名を使います。公開時の再照合用に認証を再入力してください。機器の認証とは別です。
              </p>
              <BastionConnection
                project={project}
                scope=""
                request={request}
                purpose="server"
                labelOverride="稼働先公開の実行サーバー SSH"
                lockedRoute={serverConnection.route_id}
                initialAuth={serverConnection}
                routesPath={`projects/${project}/lab-transfer-routes?server_id=${encodeURIComponent(fixed.server_id)}`}
                disabled={busy}
                value={connection}
                onChange={(v) => {
                  setConnection(v);
                  setConfirmed(false);
                }}
              />
            </>
          )}
          <Checkbox
            id={`lab-runtime-bind-${fixed.transfer_id}`}
            isChecked={confirmed}
            isDisabled={busy}
            onChange={(_, v) => setConfirmed(v)}
            label="実行先・生成世代・instance と各機器の管理 IP を確認しました"
          />
          <Button
            isDisabled={busy || !confirmed || !connectionReady}
            onClick={publish}
          >
            確認した稼働先を公開
          </Button>
        </>
      )}
      {job && <BindingResult id={job} request={request} />}
    </section>
  );
}
