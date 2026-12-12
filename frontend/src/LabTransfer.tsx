import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  Form,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { BastionConnection } from "./BastionConnection";
import { JobProgress } from "./JobProgress";
import { useJobState } from "./useJobState";
import { CliCode } from "./OfflineAnalysis";
import { LabTransferRecovery } from "./LabTransferRecovery";
import { LabStartInspectionResult } from "./LabStartInspectionResult";
import { LabRuntimeBinding } from "./LabRuntimeBinding";
import type { ServerConnectionHint } from "./LabRuntimeBinding";

type Request = (path: string, body?: object) => Promise<any>;
function TransferResult({
  id,
  request,
  finished,
  reconcile,
  recover,
  inspectRuntime,
  inspectStart,
  startMode = false,
  runtimeMode = false,
  project,
  serverConnection,
}: {
  id: string;
  request: Request;
  finished: () => void;
  reconcile: (id: string) => void;
  recover?: (id: string) => void;
  inspectRuntime?: (id: string) => void;
  startMode?: boolean;
  inspectStart?: (id: string) => void;
  runtimeMode?: boolean;
  project: string;
  serverConnection?: ServerConnectionHint;
}) {
  const { job, error, refresh } = useJobState(id, request);
  const [result, setResult] = useState<any>(null);
  const [failure, setFailure] = useState("");
  const active =
    !job || ["queued", "running", "cancel_requested"].includes(job.state);
  useEffect(() => {
    let alive = true;
    if (job && !active) finished();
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
  }, [job?.state, id, request]);
  return (
    <>
      {job && (
        <JobProgress
          job={job}
          label={
            job.state === "succeeded"
              ? startMode
                ? "起動前確認の完了"
                : runtimeMode
                  ? "稼働状態の確認完了"
                  : "配置完了"
              : job.state === "failed"
                ? "失敗"
                : job.state === "cancelled"
                  ? "中断"
                  : job.state === "unknown"
                    ? "状態確認が必要"
                    : startMode
                      ? "起動前の環境・Image を確認中"
                      : runtimeMode
                        ? "稼働状態を確認中"
                        : "転送・検証中"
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
      {job && active && (
        <Button
          variant="secondary"
          isDisabled={job.state === "cancel_requested"}
          onClick={() =>
            request(`jobs/${id}/cancel`, {
              reason: "利用者による転送中断",
            }).catch((e) => setFailure(e.message))
          }
        >
          {runtimeMode || startMode ? "状態確認を中断" : "転送を中断"}
        </Button>
      )}
      {job &&
        !active &&
        !runtimeMode &&
        !startMode &&
        ["failed", "unknown", "cancelled"].includes(job.state) && (
          <Button
            variant="secondary"
            isDisabled={job.worker_stopped !== true}
            onClick={() => reconcile(id)}
          >
            転送の完了記録を照合（再送しない）
          </Button>
        )}
      {job &&
        !active &&
        recover &&
        ["failed", "unknown", "cancelled"].includes(job.state) && (
          <Button
            variant="secondary"
            isDisabled={job.worker_stopped !== true}
            onClick={() => recover(id)}
          >
            未完了転送の残留状態を確認（管理者）
          </Button>
        )}
      {job && !active && job.worker_stopped !== true && (
        <Alert
          isInline
          variant="info"
          title="転送 worker の停止を確認中です。停止確認後に復旧・完了照合を利用できます。"
        >
          <Button variant="link" onClick={refresh}>
            転送 worker の停止状態を更新
          </Button>
        </Alert>
      )}
      {result && (
        <>
          {result.data.phase === "START_INSPECTED" ? (
            <LabStartInspectionResult data={result.data} />
          ) : (
            <Alert
              isInline
              variant={
                result.data.phase === "RUNTIME_OBSERVED"
                  ? result.data.state === "INCOMPLETE"
                    ? "warning"
                    : "info"
                  : "success"
              }
              title={
                result.data.phase === "RUNTIME_OBSERVED"
                  ? result.data.state === "RUNNING_MATCHED_UNBOUND"
                    ? "起動状態を照合済み（接続確認・binding は未実施）"
                    : result.data.state === "NOT_STARTED"
                      ? "対象 Lab は未起動です。"
                      : "一部の node は未起動、停止中、または管理 IP が一致していません。"
                  : result.data.reconciled
                    ? "転送の完了記録と実配置を照合しました。Lab は起動していません。"
                    : "生成物を配置しました。Lab は起動していません。"
              }
            />
          )}
          {result.data.phase === "RUNTIME_OBSERVED" && (
            <>
              <p>確認日時: {result.data.observed_at}</p>
              <p>
                機器の SSH 到達・NX-OS
                正常性は別の収集で確認してください。状態確認から接続先の変更・起動・停止は行いません。
              </p>
              <div style={{ overflowX: "auto" }}>
                <table
                  aria-label="Lab node の稼働状態"
                  className="account-table"
                >
                  <thead>
                    <tr>
                      {[
                        "ホスト名",
                        "状態",
                        "Health",
                        "管理 IP",
                        "IP の一致",
                        "Container ID",
                        "Image",
                      ].map((v) => (
                        <th key={v} scope="col">
                          {v}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {result.data.nodes.map((n: any) => (
                      <tr key={n.container_id}>
                        <td>{n.hostname}</td>
                        <td>{n.state}</td>
                        <td>
                          {n.health === "UNKNOWN"
                            ? "未確認（healthcheck なし）"
                            : n.health}
                        </td>
                        <td>
                          {n.networks
                            .flatMap((v: any) => v.addresses)
                            .join(", ") || "未取得"}
                        </td>
                        <td>
                          {n.management_ip_matches === null
                            ? "計画指定なし（実測値）"
                            : n.management_ip_matches
                              ? "一致"
                              : "未確認／不一致"}
                        </td>
                        <td>
                          <span title={n.container_id}>
                            {n.container_id.slice(0, 12)}
                          </span>
                        </td>
                        <td>{n.image}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {Boolean(result.data.missing_nodes.length) && (
                <Alert
                  isInline
                  variant="warning"
                  title={`未起動・未検出: ${result.data.missing_nodes.join(", ")}`}
                />
              )}
              {Boolean(result.data.unsupported_nodes.length) && (
                <Alert
                  isInline
                  variant="info"
                  title={`内部 node の稼働確認は未対応: ${result.data.unsupported_nodes.map((n: any) => n.hostname).join(", ")}`}
                />
              )}
              <p style={{ overflowWrap: "anywhere" }}>
                確認時の identity hash: {result.data.identity_sha256}
              </p>
              {result.data.state === "RUNNING_MATCHED_UNBOUND" && (
                <LabRuntimeBinding
                  key={result.data.identity_sha256}
                  project={project}
                  observation={result.data}
                  request={request}
                  serverConnection={serverConnection}
                />
              )}
            </>
          )}
          <p style={{ overflowWrap: "anywhere" }}>
            配置先:{" "}
            {result.data.directory || result.data.context?.execution_directory}
          </p>
          {result.data.execution_prepared && (
            <>
              <p style={{ overflowWrap: "anywhere" }}>
                実行用フォルダー: {result.data.execution_directory}
              </p>
              <CliCode
                label="実行サーバー上で使用する外部 CLI（未実行）"
                code={result.data.external_cli}
              />
            </>
          )}
          <p>
            転送 ID:{" "}
            {result.data.context?.transfer_id ||
              result.data.request?.transfer_id ||
              id}
          </p>
          {result.data.execution_prepared && inspectStart && (
            <Button
              variant="secondary"
              onClick={() => inspectStart(result.data.request.transfer_id)}
            >
              起動前の環境・Image を確認（起動しない）
            </Button>
          )}
          {(result.data.execution_prepared || startMode) && inspectRuntime && (
            <Button
              variant="secondary"
              onClick={() =>
                inspectRuntime(
                  result.data.request?.transfer_id ||
                    result.data.context.transfer_id,
                )
              }
            >
              稼働状態を確認（起動しない）
            </Button>
          )}
          {result.cli ? (
            <CliCode label="転送の同等 CLI" code={result.cli} />
          ) : (
            <p>
              この SSH 経路は Web 専用のため、転送の同等 CLI は表示しません。
            </p>
          )}
        </>
      )}
    </>
  );
}

export function LabTransfer({
  project,
  lab,
  generation,
  request,
}: {
  project: string;
  lab: string;
  generation: string;
  request: Request;
}) {
  const [servers, setServers] = useState<any[]>([]);
  const [server, setServer] = useState("");
  const [connection, setConnection] = useState<any>(null);
  const selected = servers.find((v) => v.id === server);
  const ssh = selected?.transport === "ssh";
  const connectionReady =
    !ssh ||
    (connection?.route_id &&
      (connection.method === "stored-key" ||
        (connection.username?.trim() && connection.password)));
  const [workspace, setWorkspace] = useState("main");
  const [instance, setInstance] = useState("default");
  const [confirmed, setConfirmed] = useState(false);
  const [prepare, setPrepare] = useState(false);
  const [failure, setFailure] = useState("");
  const [busy, setBusy] = useState(false);
  const [job, setJob] = useState("");
  const [reconcileJob, setReconcileJob] = useState("");
  const [recoveryAllowed, setRecoveryAllowed] = useState(false);
  const [recoverySource, setRecoverySource] = useState("");
  const [runtimeSource, setRuntimeSource] = useState("");
  const [startSource, setStartSource] = useState("");
  const [jobStartMode, setJobStartMode] = useState(false);
  const [jobRuntimeMode, setJobRuntimeMode] = useState(false);
  const [jobConnection, setJobConnection] = useState<ServerConnectionHint>();
  useEffect(() => {
    let alive = true;
    request(`projects/${project}/lab-transfer-servers`)
      .then((v) => {
        if (alive) {
          setServers(v.items);
          setRecoveryAllowed(v.recovery_allowed === true);
        }
      })
      .catch((e) => {
        if (alive) setFailure(e.message);
      });
    return () => {
      alive = false;
    };
  }, [project, request]);
  async function submit() {
    setBusy(true);
    setFailure("");
    try {
      const inventory = await request(`projects/${project}/inventory`);
      const result = await request(`projects/${project}/lab-transfers`, {
        revision: inventory.revision,
        server_id: selected.id,
        server_revision: selected.revision,
        lab_id: lab,
        generation_id: generation,
        workspace_id: workspace,
        instance_id: instance,
        prepare_execution: prepare,
        bastion: ssh ? connection : null,
        reconcile_job: startSource || runtimeSource || reconcileJob || null,
        inspect_runtime: Boolean(runtimeSource),
        inspect_start: Boolean(startSource),
        request_key: crypto.randomUUID().replaceAll("-", ""),
      });
      setJob(result.id);
      setJobConnection(
        ssh
          ? {
              route_id: connection.route_id,
              method: connection.method,
              username: connection.username || "",
            }
          : undefined,
      );
      setJobRuntimeMode(Boolean(runtimeSource));
      setJobStartMode(Boolean(startSource));
    } catch (e: any) {
      setFailure(e.message);
      setBusy(false);
    } finally {
      setConnection((v: any) =>
        v ? { ...v, password: "", key_passphrase: "" } : null,
      );
      setConfirmed(false);
    }
  }
  return (
    <section aria-label="生成物の転送">
      <Title headingLevel="h3">実行サーバーへ転送・配置</Title>
      <p>
        生成世代 {generation} の topology・startup
        Config・追加定義を検証して配置します。local または登録した SSH
        サーバーへ転送できます。起動は表示された外部 CLI
        を使って明示的に行います。
      </p>
      {reconcileJob && (
        <Alert
          isInline
          variant="warning"
          title="完了記録の照合モード（再送しません）"
        >
          <p>
            対象 job: {reconcileJob}
            。元と同じ転送先・生成世代・設定を使用し、SSH
            認証を再入力してください。
            完了記録と全ファイルが一致する場合だけ、その転送の残留ロックを解除します。未完了の転送は解除しません。
          </p>
          <Button
            variant="link"
            isDisabled={busy}
            onClick={() => {
              setReconcileJob("");
              setConfirmed(false);
            }}
          >
            照合を取りやめる
          </Button>
        </Alert>
      )}
      {startSource && (
        <Alert
          isInline
          variant="info"
          title="起動前の確認モード（起動・導入・pull は行いません）"
        >
          <p>
            元の転送: {startSource}。同じ転送先・実行コピーの
            hash、環境、Image、既存 container を確認します。SSH
            認証は再入力してください。
          </p>
          <Button
            variant="link"
            isDisabled={busy}
            onClick={() => {
              setStartSource("");
              setConfirmed(false);
            }}
          >
            起動前確認を取りやめる
          </Button>
        </Alert>
      )}
      {runtimeSource && (
        <Alert
          isInline
          variant="info"
          title="稼働状態の確認モード（起動・停止しません）"
        >
          <p>
            元の転送: {runtimeSource}
            。同じ転送先・生成世代・実行コピーを確認してから Docker
            の状態を読み取ります。SSH 認証を再入力してください。
          </p>
          <Button
            variant="link"
            isDisabled={busy}
            onClick={() => {
              setRuntimeSource("");
              setConfirmed(false);
            }}
          >
            状態確認を取りやめる
          </Button>
        </Alert>
      )}
      {failure && <Alert isInline variant="danger" title={failure} />}
      {!servers.length && (
        <Alert
          isInline
          variant="info"
          title="利用可能な実行サーバーがありません。実行サーバー管理で登録・Project の利用許可を確認してください。"
        />
      )}
      {!recoverySource && (
        <Form>
          <FormGroup label="転送先の実行サーバー" fieldId="lab-transfer-server">
            <FormSelect
              id="lab-transfer-server"
              value={server}
              isDisabled={busy}
              onChange={(_, v) => {
                setServer(v);
                setConnection(null);
                setConfirmed(false);
              }}
            >
              <FormSelectOption value="" label="選択してください" />
              {servers.map((v) => (
                <FormSelectOption
                  key={v.id}
                  value={v.id}
                  label={`${v.name} (${v.transport}, revision ${v.revision})`}
                />
              ))}
            </FormSelect>
          </FormGroup>
          {ssh && (
            <BastionConnection
              key={server}
              project={project}
              scope=""
              request={request}
              purpose="server"
              disabled={busy}
              value={connection}
              routesPath={`projects/${project}/lab-transfer-routes?server_id=${encodeURIComponent(server)}`}
              onChange={(v) => {
                setConnection(v);
                setConfirmed(false);
              }}
            />
          )}
          <FormGroup label="Workspace ID" fieldId="lab-transfer-workspace">
            <TextInput
              id="lab-transfer-workspace"
              value={workspace}
              isDisabled={busy}
              onChange={(_, v) => {
                setWorkspace(v);
                setConfirmed(false);
              }}
            />
          </FormGroup>
          <FormGroup label="Instance ID" fieldId="lab-transfer-instance">
            <TextInput
              id="lab-transfer-instance"
              value={instance}
              isDisabled={busy}
              onChange={(_, v) => {
                setInstance(v);
                setConfirmed(false);
              }}
            />
          </FormGroup>
          <Checkbox
            id="lab-transfer-prepare"
            isChecked={prepare}
            isDisabled={busy}
            onChange={(_, v) => {
              setPrepare(v);
              setConfirmed(false);
            }}
            label="実行用フォルダーも準備する（既存の変更済みフォルダーは上書きしません）"
          />
          <Checkbox
            id="lab-transfer-confirm"
            isChecked={confirmed}
            isDisabled={busy}
            onChange={(_, v) => setConfirmed(v)}
            label={
              runtimeSource || startSource
                ? "対象生成世代と実行コピーを確認しました（読み取りのみ）"
                : "転送先と生成世代を確認しました（配置のみ。起動は行いません）"
            }
          />
          <Button
            onClick={submit}
            isDisabled={
              busy ||
              !server ||
              !connectionReady ||
              !confirmed ||
              !/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(workspace) ||
              !/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(instance)
            }
          >
            {startSource
              ? "起動前確認を実行"
              : runtimeSource
                ? "稼働状態の照会を実行"
                : reconcileJob
                  ? "完了記録と配置を照合"
                  : "生成物を転送・配置"}
          </Button>
        </Form>
      )}
      {job && (
        <TransferResult
          key={job}
          id={job}
          project={project}
          serverConnection={jobConnection}
          request={request}
          finished={() => setBusy(false)}
          reconcile={(id) => {
            setStartSource("");
            setRuntimeSource("");
            setReconcileJob(id);
            setConfirmed(false);
            setFailure("");
          }}
          runtimeMode={jobRuntimeMode}
          startMode={jobStartMode}
          inspectStart={(id) => {
            setStartSource(id);
            setRuntimeSource("");
            setReconcileJob("");
            setConfirmed(false);
            setFailure("");
          }}
          inspectRuntime={(id) => {
            setStartSource("");
            setRuntimeSource(id);
            setReconcileJob("");
            setConfirmed(false);
            setFailure("");
          }}
          recover={
            ssh &&
            recoveryAllowed &&
            !reconcileJob &&
            !runtimeSource &&
            !startSource
              ? (id) => {
                  setRecoverySource(id);
                  setFailure("");
                }
              : undefined
          }
        />
      )}
      {recoverySource && selected && (
        <LabTransferRecovery
          key={recoverySource}
          project={project}
          lab={lab}
          generation={generation}
          source={recoverySource}
          server={selected}
          workspace={workspace}
          instance={instance}
          prepare={prepare}
          request={request}
          close={() => setRecoverySource("")}
        />
      )}
    </section>
  );
}
