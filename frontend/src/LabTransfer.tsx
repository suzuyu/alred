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
import { LabPlacement, PlacementHistory, shortId } from "./LabPlacement";
import { CliCode } from "./OfflineAnalysis";
import { LabTransferRecovery } from "./LabTransferRecovery";
import { GeneratedDiagram } from "./LabSizing";
import { LabNavigation } from "./LabNavigation";
import { launchView, rememberView, resumePoint, withProgress, type ResumeLaunch } from "./LabLaunchProgress";
import { RuntimeInstructions, launchRequirement, LaunchPreview, manualGuideSeconds, placementLimit } from "./LabLaunchChoice";
export { placementLimit } from "./LabLaunchChoice";
import { canChooseLaunch, LabStartInspectionResult } from "./LabStartInspectionResult";
import { LabRuntimeBinding } from "./LabRuntimeBinding";
import type { ServerConnectionHint } from "./LabRuntimeBinding";

type Request = (path: string, body?: object) => Promise<any>;
const inspectionTimeouts: Record<string, string> = {
  CLAB_START_TIMEOUT_COPY: "実行用コピーの照合",
  CLAB_START_TIMEOUT_ENVIRONMENT: "Containerlab と Docker の環境確認",
  CLAB_START_TIMEOUT_IMAGES: "Image の照合",
  CLAB_START_TIMEOUT_RESOURCES: "資源と管理ネットワークの確認",
  CLAB_START_TIMEOUT_RUNTIME: "既存コンテナの照会",
  CLAB_START_TIMEOUT_FINAL: "Image と実行用コピーの最終照合",
};

function inspectionFailure(code: string) {
  const phase = inspectionTimeouts[code];
  if (phase) return `「${phase}」の途中で、起動前確認全体の制限時間（120 秒）に達しました。実行サーバーの負荷と接続状態を確認してください。`;
  if (code === "CLAB_START_ENVIRONMENT_UNCONFIRMED")
    return "Containerlab・Docker・Image 一覧の取得結果を確認できません。「状態を再取得」で実行サーバーの診断結果を確認してください。";
  if (code === "CLAB_PROBE_UNSUPPORTED")
    return "起動前確認を完了できませんでした。実行サーバーの診断結果と Image の配置、既存ラボとの競合を確認してください。";
  return "";
}

function TransferResult({
  reportManual,
  preference,
  requirement,
  prefer,
  projectName,
  limited,
  peers,
  diagram,
  serverId,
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
  manage,
  actionLabel,
}: {
  reportManual: (context: any) => void;
  preference: boolean;
  requirement: ReturnType<typeof launchRequirement>;
  prefer: (manual: boolean) => void;
  projectName: string;
  limited: boolean;
  peers: string[];
  diagram: any;
  serverId: string;
  manage?: (name: string, hash: string, context: any, cpuRatio?: string) => void;
  actionLabel?: string;
  id: string;
  request: Request;
  finished: (success: boolean, receipt?: any) => void;
  reconcile: (id: string) => void;
  recover?: (id: string) => void;
  inspectRuntime?: (id: string) => void;
  startMode?: boolean;
  inspectStart?: (id: string) => void;
  runtimeMode?: boolean;
  project: string;
  serverConnection?: ServerConnectionHint;
}) {
  const settings = React.useContext(LabNavigation)?.openServerSetting;
  const { job, error, refresh } = useJobState(id, request);
  const [result, setResult] = useState<any>(null);
  const [failure, setFailure] = useState("");
  const active =
    !job || ["queued", "running", "cancel_requested"].includes(job.state);
  useEffect(() => {
    let alive = true;
    if (job && !active && job.state !== "succeeded") finished(false);
    const requestedAt = performance.now();
    if (job?.state === "succeeded")
      request(`jobs/${id}/artifacts`)
        .then((v) => {
          if (alive) {
            const seconds = v.lab_start_valid_seconds;
            setResult(Number.isInteger(seconds) && seconds >= 0 && seconds <= manualGuideSeconds
              ? { ...v, guideDeadline: requestedAt + seconds * 1000 }
              : v);
            finished(true, v.data);
          }
        })
        .catch((e) => {
          if (alive) {
            setFailure(e.message);
            finished(false);
          }
        });
    return () => {
      alive = false;
    };
  }, [job?.state, id]);
  const data = result?.data;
  const progress = React.useRef<HTMLDivElement>(null);
  const outcome = React.useRef<HTMLDivElement>(null);
  const inspectionStep = !startMode || actionLabel || (!job && !error) ? null
    : data || error || failure || (job && !active && job.state !== "succeeded")
      ? "result" : "progress";
  useEffect(() => {
    if (!inspectionStep) return;
    const frame = requestAnimationFrame(() => {
      const anchor = inspectionStep === "result" ? outcome : progress;
      anchor.current?.scrollIntoView({ block: "start" });
    });
    return () => cancelAnimationFrame(frame);
  }, [id, inspectionStep]);
  const inspectionError =
    startMode && !actionLabel && job?.state === "failed" && !job.result?.unverified_image
      ? inspectionFailure(job.error ?? "")
      : "";
  const stopped =
    !data?.missing_nodes?.length &&
    !data?.unsupported_nodes?.length &&
    data?.nodes?.length &&
    data.nodes.every((n: any) => n.state === "exited");
  const running = data?.nodes?.some((n: any) => n.state === "running");
  const runningWithoutMatch =
    data?.state === "INCOMPLETE" &&
    data.missing_nodes?.length === 0 &&
    data.unsupported_nodes?.length === 0 &&
    data.nodes?.length > 0 &&
    data.nodes.every((n: any) => n.state === "running") &&
    data.nodes.some((n: any) => n.management_ip_matches === false);
  return (
    <>
      {startMode && !job && !error && <p role="status">起動前確認を受け付けました。実行状況を取得しています。</p>}
      {inspectionStep && <div ref={progress} style={{ scrollMarginTop: "7rem" }} />}
      {job && (
        <JobProgress
          job={job}
          operationPhase={inspectionStep && job.state === "running" ? "読み取りのみです。確認が終わると結果に移動します。画面を閉じても確認は続きます。" : undefined}
          label={
            actionLabel
              ? `ラボの${actionLabel}${active ? "を実行中" : job.state === "succeeded" ? "を確認済み" : "の結果を要確認"}`
              : job.state === "succeeded"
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
      {inspectionStep && <div ref={outcome} style={{ scrollMarginTop: "7rem" }} />}
      {inspectionStep && job?.state === "cancelled" && (
        <p role="status">起動前確認を中断しました。再転送は不要です。同じ転送記録から再確認できます。</p>
      )}
      {(error || failure || job?.error) && (
        <Alert isInline variant="danger" title={error || failure || job?.error}>
          {inspectionError && (
            <>
              <p>{inspectionError}</p>
              <p>
                転送は完了しています。今回の確認ではラボを起動していません。
                再転送せず、同じ転送記録で確認欄にチェックを入れ直して「起動前確認を実行」を押してください。
              </p>
              {settings && (
                <Button variant="link" onClick={() => settings(serverId, "diagnosis")}>
                  実行サーバーの診断を開く
                </Button>
              )}
            </>
          )}
          {job?.error && !inspectionError && !actionLabel && !job.result?.unverified_image &&
            job.error !== "CLAB_MANAGEMENT_INVALID" && (
              <p>{runtimeMode
                ? "稼働状態は未確認です。実行先と SSH 経路を確認し、同じ転送記録で稼働状態を再照会してください。"
                : startMode
                  ? "起動前確認が完了していません。実行履歴と実行先を確認し、同じ転送記録で起動前確認をやり直してください。"
                  : "転送の完了を確認できません。再送する前に実行履歴を確認し、転送の完了記録を照合してください。"}</p>
            )}
          {job?.error === "CLAB_MANAGEMENT_INVALID" && (
            <p>
              管理ネットワークを照合できません。生成世代の実行先・管理網の版、機器ごとの固定
              IP
              と予約、実行先での使用状況を確認してください。再送前に転送の完了記録を照合してください。
            </p>
          )}
        </Alert>
      )}
      {startMode && job?.state === "failed" && job.result?.unverified_image && (
        <Alert
          isInline
          variant="warning"
          title="起動前に Image を照合できませんでした"
        >
          <p>
            {serverId} で {job.result.unverified_image} の配置と Docker
            の読み取り権限を確認し、起動前確認をやり直してください。
          </p>
          {settings && (
            <Button variant="link" onClick={() => settings(serverId, "images")}>
              Image の配置状況を開く
            </Button>
          )}
        </Alert>
      )}
      {actionLabel && job && !active && job.state !== "succeeded" && (
        <Alert
          isInline
          variant="warning"
          title="再送せず、元の転送の稼働状態を照会してください。"
        />
      )}
      {job && active && !actionLabel && (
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
            <LabStartInspectionResult
              onMethod={prefer}
              reportManual={inspectRuntime ? () => reportManual(data.context) : undefined}
              guideDeadline={result.guideDeadline}
              preferManual={preference}
              key={id}
              data={result.data}
              jobId={id}
              request={request}
              confirmOvercommit={
                manage && data.cpu_overcommit?.startup_hash
                  ? () => manage("start", data.cpu_overcommit.startup_hash, data.context, data.cpu_overcommit.ratio)
                  : undefined
              }
              confirmStart={
                manage && data.start_blockers?.length === 0 && data.startup_hash
                  ? () => manage("start", data.startup_hash, data.context)
                  : undefined
              }
              recheck={
                inspectStart && (() => inspectStart(data.context.transfer_id))
              }
              checkRuntime={inspectRuntime && (() => inspectRuntime(data.context.transfer_id))}
            />
          ) : (
            <Alert
              isInline
              variant={
                result.data.phase === "RUNTIME_OBSERVED"
                  ? result.data.action === "destroy" || stopped
                    ? "success"
                    : result.data.state === "INCOMPLETE"
                      ? "warning"
                      : "info"
                  : "success"
              }
              title={
                result.data.phase === "RUNTIME_OBSERVED"
                  ? result.data.action === "destroy"
                    ? "撤去を確認しました。実行コピーと証跡は保持されます。再作成には新しい Instance ID を指定してください。"
                    : stopped
                      ? "全台停止中です。撤去するとこのラボのコンテナを削除します。"
                      : result.data.state === "RUNNING_MATCHED_UNBOUND"
                        ? data.unsupported_nodes?.length
                          ? "照合対象の機器は起動済みです。kind 内部の稼働は未確認です。"
                          : "起動状態を照合済み（接続確認・binding は未実施）"
                        : result.data.state === "NOT_STARTED"
                          ? "対象 Lab は未起動です。"
                          : runningWithoutMatch
                            ? "全台稼働中です。管理 IP が未確認または不一致のため、機器接続の公開は保留です。再起動せず、下の表で管理 IP を確認してください。"
                            : "一部の node は未起動、停止中、または管理 IP が一致していません。"
                  : result.data.reconciled
                    ? "転送の完了記録と実配置を照合しました。Lab は起動していません。"
                    : result.data.reused
                      ? "既存の生成物を照合して再利用しました。Lab は起動していません。"
                      : "生成物を配置しました。Lab は起動していません。"
              }
            />
          )}
          {result.data.phase === "RUNTIME_OBSERVED" && (
            <>
              {data.kind_ready&&<p>kind の稼働確認　Node Ready　{data.kind_ready.nodes} ／ 必須 Pod　{data.kind_ready.system_pods}。{data.kind_ready.issue && <>Image 取得の確認項目　{data.kind_ready.issue}。</>}利用者の Pod と Linux との疎通は別途確認してください。</p>}
              <p>確認日時: {result.data.observed_at}</p>
              <p>
                実行先 {serverId} ／ Lab {diagram.lab_id} ／{" "}
                {data.nodes.filter((n: any) => n.state === "running").length}{" "}
                台稼働・未検出 {data.missing_nodes.length}{" "}
                台。再取得は「稼働状態を確認（起動しない）」から行います。
              </p>
              <GeneratedDiagram
                data={diagram}
                base={"projects/" + project}
                request={request}
                runtime={data}
              />
              {stopped && data.managed && (
                <p>
                  停止した配置をそのまま再起動する操作はありません。再作成する場合は、未保存の変更を確認してから撤去し、新しい
                  Instance ID
                  で転送・起動前確認に進んでください。停止だけでは予約は解放されません。
                </p>
              )}
              {data.released_binding && (
                <p>
                  この配置の稼働先公開を解除しました。台帳は維持しています。
                </p>
              )}
              {running && (
                <p>
                  機器の SSH 到達・NX-OS 正常性は別の収集で確認してください。CPU
                  とメモリーは照会時点の値です。
                </p>
              )}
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
                        "稼働時間",
                        "CPU ／ メモリー",
                        "KVM",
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
                          {data.uptime_seconds?.[n.container_id] != null
                            ? Math.floor(
                                data.uptime_seconds[n.container_id] / 60,
                              ) + " 分"
                            : "未取得"}
                        </td>
                        <td>
                          {(() => {
                            const use = data.usage?.find(
                              (row: any) => row.container_id === n.container_id,
                            );
                            return use
                              ? `${use.cpu} ／ ${use.memory}`
                              : "未取得";
                          })()}
                        </td>
                        <td>
                          {n.kind !== "cisco_n9kv"
                            ? "対象外"
                            : data.kvm?.some(
                                  (v: any) =>
                                    v.container_id === n.container_id &&
                                    v.state === "OBSERVED",
                                )
                              ? "利用確認済み"
                              : "未確認"}
                        </td>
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
              {!data.action && Boolean(result.data.missing_nodes.length) && (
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
          {manage &&
            data.managed &&
            data.action_hash &&
            (stopped || running) && (
              <Button
                variant="secondary"
                onClick={() =>
                  manage(
                    stopped ? "destroy" : "stop",
                    data.action_hash,
                    data.context,
                  )
                }
              >
                {stopped ? "撤去内容を確認" : "停止内容を確認"}
              </Button>
            )}
          <LabPlacement
            key={id}
            data={data}
            projectName={projectName}
            server={serverId}
            project={project}
            limited={limited}
            peers={peers}
          />
          {data.phase === "RUNTIME_OBSERVED" && !data.managed && running && (
            <p>
              この画面での停止・撤去は、Alred
              から管理起動したラボで利用できます。
            </p>
          )}
          {data.phase === "COMPLETED" && data.execution_prepared && (
            <LaunchPreview server={serverId} requirement={requirement}
              label="起動前の環境・Image を確認（起動しない）"
              check={inspectStart && ((manual) => {
                prefer(manual);
                inspectStart(data.request.transfer_id);
              })}
            />
          )}
          {(result.data.execution_prepared || startMode || runtimeMode) &&
            !(data.phase === "START_INSPECTED" && data.state === "EXISTING_RUNTIME") &&
            inspectRuntime && (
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
  refreshProgress,
  resumeLaunch,
  planId,
  startGoal = false,
  plan,
  publication,
  showHistory = false,
  target,
  project,
  lab,
  generation,
  request,
}: {
  project: string;
  lab: string;
  generation: string;
  refreshProgress?: () => void;
  resumeLaunch?: ResumeLaunch;
  target?: { id: string; revision: number };
  startGoal?: boolean;
  plan?: any;
  planId?: string;
  showHistory?: boolean;
  publication?: { blocked: boolean; save: () => Promise<any> };
  request: Request;
}) {
  // A publication rotates the session before the next, independently authorized Job.
  const currentRequest = React.useRef(request);
  currentRequest.current = request;
  const [reported, setReported] = useState(false);
  const [launchReady, setLaunchReady] = useState("");
  const [progressVersion, reloadProgress] = React.useReducer(n => n + 1, 0);
  const initialResume = React.useRef(resumeLaunch);
  const [completedTransfer, setCompletedTransfer] = useState("");
  const [placements, setPlacements] = useState<any[]>([]);
  const [previous, setPrevious] = useState<any[]>([]);
  const navigation = React.useContext(LabNavigation);
  const [action, setAction] = useState<{ name: string; hash: string; cpuRatio?: string }>();
  const [reason, setReason] = useState("");
  const [password, setPassword] = useState("");
  const [actionLabel, setActionLabel] = useState("");
  const labels: Record<string, string> = {
    start: "起動",
    stop: "停止",
    destroy: "撤去",
  };
  const form = React.useRef<HTMLDivElement>(null);
  const [projectName, setProjectName] = useState("");
  const [servers, setServers] = useState<any[]>([]);
  const [server, setServer] = useState("");
  const [connection, setConnection] = useState<any>(null);
  const [routeVersion, reloadRoutes] = useState(0);
  const [routes, setRoutes] = useState<"loading" | "error" | number>("loading");
  const selected = servers.find((v) => v.id === server);
  const ssh = selected?.transport === "ssh";
  const [workspace, setWorkspace] = useState("main");
  const [instance, setInstance] = useState("default");
  const [confirmed, setConfirmed] = useState(false);
  const [prepare, setPrepare] = useState(startGoal);
  const [follow, chain] = useState(startGoal);
  const lookup = plan?.build ? undefined : planId;
  const [savedLimit, setLimit] = useState<string>();
  const [savedKind, setSavedKind] = useState<any>();
  const [savedPolicy, setSavedPolicy] = useState<any>();
  const policy = lookup ? savedPolicy : plan?.management_policy;
  const reservation = selected?.reserved_networks?.find((n: any) => n.lab_id === lab);
  const needsReview = reservation && reservation.server_revision !== selected.revision;
  const needsGeneration = policy && selected && (policy.server !== selected.id ||
    !reservation || policy.network !== reservation.network || policy.revision !== reservation.revision);
  const earlier = previous.find(p => p.server_id === selected?.id && p.instance_id === instance && p.workspace_id === workspace);
  const review = lookup ? savedKind : plan?.build?.kind_review;
  const baseLimit = lookup ? savedLimit : placementLimit(plan);
  const requirement = launchRequirement(baseLimit, review, selected);
  const limit = requirement.reason;
  const [preferManual, prefer] = useState(false);
  const [historyId, chooseHistory] = useState("");
  const record = placements.find(p => p.id === historyId) ?? placements[0];
  const destination = servers.find(s => s.id === record?.server_id);
  const condition = launchRequirement(baseLimit, review, destination);
  const transferOnly = limit !== "";
  const pending = React.useRef<
    { id: string; body: Record<string, unknown> } | undefined
  >(undefined);
  const [origin, setOrigin] = useState("");
  const [loaded, setLoaded] = useState(false);
  const entry = React.useRef<HTMLElement>(null);
  useEffect(() => {
    if (showHistory) entry.current?.focus();
  }, [showHistory]);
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
    if (lookup) {
      setLimit(undefined);
      setSavedPolicy(undefined);
      setSavedKind(undefined);
      currentRequest
        .current(
          `projects/${project}/lab-plan?plan_id=${encodeURIComponent(lookup)}`,
        )
        .then(({ data }) => {
          if (
            alive &&
            data.lab_id === lab &&
            data.generation_id === generation &&
            data.build
          )
            {setSavedPolicy(data.management_policy); setSavedKind(data.build.kind_review); setLimit(placementLimit(data));}
          else if (alive)
            setLimit("対象の生成世代をラボ一覧で確認してください。");
        })
        .catch(() => {
          if (alive)
            setLimit(
              "起動条件を取得できません。ラボ一覧で対象の世代を確認してください。",
            );
        });
    }
    return () => {
      alive = false;
    };
  }, [project, lab, generation, lookup]);
  useEffect(() => {
    let alive = true;
    const requestedAt = performance.now();
    request(`projects/${project}/lab-transfer-servers?progress=true`)
      .then((v) => {
        if (alive) {
          const choices = target
            ? v.items.filter(
                (item: any) =>
                  item.id === target.id && item.revision === target.revision,
              )
            : v.items;
          setLoaded(true);
          setProjectName(v.project_name ?? "");
          setServers(choices);
          const matches = (p: any) => p.lab_id === lab && p.generation_id === generation &&
            choices.some((s: any) => s.id === p.server_id);
          const current = withProgress(v, requestedAt).filter(matches);
          const past = (v.previous_placements ?? []).filter(matches);
          setPrevious(past);
          setPlacements(current);
          if (target && choices.length) setServer(target.id);
          else if (showHistory && !target && !completedTransfer && !current.length && past.length) {
            // Only prefill an unambiguous destination. Never copy an old approval or receipt.
            const first = past[0];
            if (past.every((p: any) => !p.destination_changed && p.server_id === first.server_id &&
                p.workspace_id === first.workspace_id && p.instance_id === first.instance_id)) {
              setServer(first.server_id);
              setWorkspace(first.workspace_id);
              setInstance(first.instance_id);
              setPrepare(true);
              setConfirmed(false);
            }
          }
          setRecoveryAllowed(v.recovery_allowed === true);
          const point = initialResume.current;
          if (point) {
            setBusy(false);
            initialResume.current = undefined;
            const p = current.find((item: any) => item.id === point.transfer);
            const latest = p && resumePoint(p);
            if (!latest || latest.job !== point.job || latest.observe !== point.observe) {
              setFailure("保存した確認結果が変わりました。転送履歴で稼働状態を照会し、未起動なら再確認してください。");
            } else {
              const observation = latest.observe;
              resume(p, !observation);
              if (observation) setReported(p.progress.stage === "launch");
              else {
                prefer(launchView(point.job) === "manual");
                setJobConnection(undefined);
                setJobStartMode(true);
                setJobRuntimeMode(false);
                setJob(point.job);
              }
            }
          }
        }
      })
      .catch((e) => {
        if (alive) {
          if (initialResume.current) {
            initialResume.current = undefined;
            setBusy(false);
          }
          setFailure(e.message);
        }
      });
    return () => {
      alive = false;
    };
  }, [
    project,
    lab,
    generation,
    completedTransfer,
    progressVersion,
    target?.id,
    target?.revision,
  ]);
  function resetAction() {
    setAction(undefined);
    setReason("");
    setPassword("");
    setConfirmed(false);
  }
  function resume(p: any, preflight: boolean) {
    setReported(false);
    setLaunchReady("");
    setOrigin("");
    resetAction();
    setFailure("");
    setConnection(null);
    reloadRoutes(v => v + 1);
    setReconcileJob("");
    chooseHistory(p.id);
    setServer(p.server_id);
    setWorkspace(p.workspace_id);
    setInstance(p.instance_id);
    setPrepare(true);
    setRuntimeSource(preflight ? "" : p.id);
    setStartSource(preflight ? p.id : "");
    setJob("");
    setActionLabel("");
    window.requestAnimationFrame(() =>
      form.current?.scrollIntoView({ block: "center" }),
    );
  }
  const locked = Boolean(action || startSource || runtimeSource);
  const savedPoint = record && resumePoint(record);
  function resumeSaved(point: ResumeLaunch) {
    setBusy(true);
    initialResume.current = point;
    reloadProgress();
  }
  const eligible =
    !transferOnly &&
    loaded &&
    !!selected &&
    prepare &&
    !locked &&
    !reconcileJob &&
    (!ssh ||
      (connection?.method === "stored-key" &&
        !connection.password &&
        !connection.key_passphrase));
  async function inspectPlacement(id: string, receipt: any) {
    const next = pending.current;
    if (!next || id !== next.id) return;
    pending.current = undefined;
    const fields = [
      "server_id",
      "server_revision",
      "workspace_id",
      "lab_id",
      "generation_id",
      "instance_id",
    ];
    if (
      receipt?.phase !== "COMPLETED" ||
      receipt.execution_prepared !== true ||
      receipt.request?.transfer_id !== id ||
      receipt.request.authorization_project_id !== project ||
      receipt.request.prepare_execution !== true ||
      fields.some((k) => receipt.request[k] !== next.body[k])
    ) {
      setFailure(
        "転送完了記録が一致しません。履歴で配置を照合してください。起動前確認は行っていません。",
      );
      setBusy(false);
      return;
    }
    try {
      const res = await currentRequest.current(
        "projects/" + project + "/lab-transfers",
        {
          ...next.body,
          reconcile_job: id,
          inspect_start: true,
          inspect_runtime: false,
          prepare_execution: true,
          request_key: crypto.randomUUID().replaceAll("-", ""),
        },
      );
      setOrigin(id);
      setStartSource(id);
      setJobStartMode(true);
      setJob(res.id);
    } catch (e: any) {
      setBusy(false);
      setFailure(
        e.message +
          "　転送は完了しています。再転送せず、実行履歴で起動前確認の受付を確認してください。",
      );
    }
  }
  const mounted = React.useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const combine = !!publication && follow && eligible && !job;
  const blockedPlacement = !runtimeSource && !reconcileJob && !action && (needsReview || needsGeneration);
  const preflight = !!startSource && !action;
  const reviewingLaunch = preflight && !!job && launchReady === job;
  const missing: string[] = [];
  if (!loaded) missing.push("実行サーバーの登録を確認しています。");
  else if (!selected) missing.push(servers.length && !locked && !target
    ? "転送先の実行サーバーを選んでください。"
    : "実行サーバーの登録と Project の利用許可を確認してください。");
  if (blockedPlacement) missing.push("上の管理ネットワークの案内を確認してください。");
  if (combine && publication!.blocked) missing.push("台帳公開の条件と本人確認の入力を確認してください。");
  if (ssh) {
    if (routes === "loading") missing.push("SSH 経路を取得しています。");
    else if (routes === "error") missing.push("SSH 経路を取得できません。接続設定を確認してから再取得してください。");
    else if (!routes) missing.push("利用できる SSH 経路がありません。実行サーバーと Project の経路の利用許可を確認してください。");
    else if (!connection?.route_id) missing.push("実行サーバー SSH 経路を選んでください。");
    else if (connection.method === "runtime-password") {
      if (!connection.username?.trim()) missing.push("SSH ユーザー名を入力してください。");
      if (!connection.password) missing.push("今回の SSH パスワードを入力してください。");
    } else if (connection.method !== "stored-key") missing.push("SSH 認証方式を確認してください。");
  }
  for (const [label, value] of [["Workspace ID", workspace], ["Instance ID", instance]]) {
    if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(value))
      missing.push(label + " は英数字で始め、英数字・ハイフン・アンダースコアで 64 文字以内にしてください。");
  }
  if (action && !reason.trim()) missing.push("操作の理由を入力してください。");
  if (action && !password) missing.push("Alred の現在のパスワードを入力してください。");
  if (!confirmed) missing.push(action ? "対象と影響を確認し、承認欄にチェックを入れてください。"
    : preflight || runtimeSource ? "対象の生成世代と実行コピーを確認し、確認欄にチェックを入れてください。"
    : "転送先と生成世代を確認し、確認欄にチェックを入れてください。");
  const hintId = React.useId();
  async function submit() {
    if (busy || missing.length) return;
    setOrigin("");
    setBusy(true);
    setFailure("");
    try {
      const inventory = combine
        ? await publication!.save()
        : await request(`projects/${project}/inventory`);
      if (!mounted.current) return;
      if (
        combine &&
        (!inventory ||
          inventory.pending ||
          inventory.current !== plan.plan_id ||
          inventory.lab?.lab_id !== lab ||
          inventory.lab?.generation_id !== generation)
      )
        throw Error(
          "台帳公開の結果を確認できません。転送せず停止しました。ラボ一覧で公開状態を確認してください。",
        );
      const result = await currentRequest.current(
        `projects/${project}/${action ? "lab-runtime-actions" : "lab-transfers"}`,
        {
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
          ...(action
            ? {
                runtime_action: action.name,
                runtime_confirmation: action.hash,
                ...(action.cpuRatio ? { cpu_overcommit: action.cpuRatio } : {}),
                observation_job: job,
                confirm_runtime_action: confirmed,
                reason: reason.trim(),
                current_password: password,
              }
            : {
                inspect_runtime: Boolean(runtimeSource),
                inspect_start: Boolean(startSource),
              }),
          request_key: crypto.randomUUID().replaceAll("-", ""),
        },
      );
      if (follow && eligible) {
        // Whitelist non-secret route metadata. Never keep credentials for a later Job.
        pending.current = {
          id: result.id,
          body: {
            revision: inventory.revision,
            server_id: selected.id,
            server_revision: selected.revision,
            lab_id: lab,
            generation_id: generation,
            workspace_id: workspace,
            instance_id: instance,
            bastion: ssh
              ? {
                  route_id: connection.route_id,
                  method: "stored-key",
                  username: connection.username || "",
                  password: "",
                  key_passphrase: "",
                }
              : null,
          },
        };
      }
      setReported(false);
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
      setActionLabel(action ? labels[action.name] : "");
      setJobRuntimeMode(Boolean(action || runtimeSource));
      setJobStartMode(Boolean(!action && startSource));
      if (action) {
        setRuntimeSource(runtimeSource || startSource);
        setStartSource("");
      }
    } catch (e: any) {
      setFailure(
        e.message +
          (combine
            ? "　公開状態と転送履歴を照合してください。自動再送は行いません。"
            : action
              ? "　自動再送は行いません。実行履歴と稼働状態を確認してください。"
              : ""),
      );
      if (action) {
        setJob("");
        setRuntimeSource(runtimeSource || startSource);
        setStartSource("");
      }
      setBusy(false);
    } finally {
      setConnection((v: any) =>
        v ? { ...v, password: "", key_passphrase: "" } : null,
      );
      resetAction();
    }
  }
  return (
    <section aria-label="生成物の転送" tabIndex={-1} ref={entry}>
      {showHistory && !failure && !locked && (
        <p role="status">
          {!loaded
            ? "この世代の転送履歴を確認中…"
            : placements.length
              ? "起動済みか分からない場合は「稼働照会へ」を押してください。未起動なら転送記録を選び、起動方法を確認してください。"
              : previous.length ? "旧版での転送記録があります。以前の実行先は " + previous[0].server_id + " です。現在の登録で配置を確認してください。"
              : "この世代で再開できる自分の転送履歴がありません。実行履歴と実行サーバーの登録を確認してください。"}
        </p>
      )}
      <Title headingLevel="h3">{reviewingLaunch ? "起動前確認の完了・起動方法の選択" : runtimeSource ? "実行サーバーの稼働確認" : "実行サーバーへ転送・配置"}</Title>
      {reviewingLaunch || runtimeSource ? (
        <p>{lab} ／ {server} ／ 生成世代 {shortId(generation)} ／ {workspace} ／ {instance}</p>
      ) : <p>
        生成世代 {shortId(generation)} の topology・startup
        Config・追加定義を検証して配置します。local または登録した SSH
        サーバーへ転送できます。
        {!transferOnly &&
          "実行用フォルダーを準備し、台帳公開後に起動前確認へ進みます。結果画面で Alred からの起動または手動起動の手順を選べます。"}
      </p>}
      {limit === undefined && (
        <p role="status">生成世代の起動条件を確認中です。</p>
      )}
      {limit && !job && !(showHistory && record && (!selected || selected.id === record.server_id)) && (
        <Alert isInline variant="info" title={review?.managed_candidate && !selected ? "実行サーバーを選ぶと kind の起動条件を確認できます" : "この構成は転送・配置までです"}>
          {limit}
        </Alert>
      )}
      {target && (
        <p>
          選択した実行先　{target.id} ／ revision {target.revision}
          。登録変更時は実行先を選び直してください。
        </p>
      )}
      {blockedPlacement ? (
        <Alert isInline variant="warning" title={needsReview ? "管理網と実行サーバーの登録版が異なります" : "生成時の実行先または管理網と一致しません"}>
          {needsReview ? <>
            {selected.id} ／ 管理網の参照先 revision {reservation.server_revision} → 現在の revision {selected.revision}。
            固定 IP は維持してください。管理者が「状態を再取得」の後、「管理ネットワーク」で再照合してください。
            {navigation?.admin && navigation.openServerSetting &&
              <Button variant="link" onClick={() => navigation.openServerSetting?.(selected.id, "network")}>管理ネットワークを開く</Button>}
          </> : <>生成時の実行先 {policy.server} と管理網 {policy.network}（版 {policy.revision}）の固定 IP 予約を確認してください。予約の解放後や管理網の定義変更後は「最新仕様で再生成」が必要です。</>}
        </Alert>
      ) : earlier && !record && !job && (
        <p role="status">転送時の revision {earlier.server_revision} → 現在の revision {selected.revision}。
          {earlier.destination_changed ? "実行先が変わりました。旧配置を確認してから転送してください。" :
            "転送時に既存の配置を確認し、一致するファイルを再利用します。配置がなければ転送します。"}
        </p>
      )}
      {origin && jobStartMode && (
        <p role="status">
          転送完了（{origin}） → 起動前確認（{job}）。自動では起動しません。
        </p>
      )}
      {record && !recoverySource && (
        <details open={showHistory || undefined}>
          <summary>
            この世代の転送履歴から再開（{placements.length} 件）
          </summary>
          {placements.length > 1 && (
            <label>転送記録を選択
              <select style={{maxWidth: "100%"}} value={record.id} disabled={busy || locked}
                onChange={e => chooseHistory(e.target.value)}>
                {placements.map(p => <option key={p.id} value={p.id}>
                  {p.server_id} ／ {p.workspace_id} ／ {p.instance_id} ／ {shortId(p.id, placements.map(v => v.id))}
                </option>)}
              </select>
            </label>
          )}
          <div key={record.id} style={{ overflowWrap: "anywhere" }}>
            {record.server_id} ／ {record.workspace_id} ／ {record.instance_id}　転送 ID{" "}
            {shortId(
              record.id,
              placements.map((v) => v.id),
            )}

            {savedPoint && !locked && (
              <Button variant="secondary" isDisabled={busy} onClick={() => resumeSaved(savedPoint)}>
                {savedPoint.observe ? "⑥ 稼働確認へ" : "⑤ 起動から再開"}
              </Button>
            )}
            {!locked && <LaunchPreview
              server={record.server_id}
              requirement={condition}
              busy={busy}
              check={manual => { prefer(manual); resume(record, true); }}
            />}
            <Button
              variant="link"
              isDisabled={busy}
              onClick={() => resume(record, false)}
            >
              稼働照会へ
            </Button>
            <PlacementHistory
              key={JSON.stringify([project,record.id,destination?.revision])}
              entry={record}
              revision={destination?.revision}
              request={request}
              project={project}
              projectName={projectName}
              limited={condition.reason !== ""}
              peers={placements.map(v=>v.id)}
            />
          </div>
        </details>
      )}
      <div ref={form} style={{ overflowWrap: "anywhere" }}>
        {action && (
          <Alert
            isInline
            variant={action.name === "start" ? "info" : "warning"}
            title={`${lab} の${labels[action.name]}を確認`}
          >
            <p>
              {server} ／ {workspace} ／ {instance}　転送 ID{" "}
              {runtimeSource || startSource}
            </p>
            <p>
              {action.cpuRatio && (
                <strong>今回だけ CPU 超過を特別許可します（最大 {action.cpuRatio} 倍）。起動直前の空きが上限を満たさなければ中止します。高負荷で管理通信や設定反映が不安定になる場合があります。<br /></strong>
              )}
              {action.name === "start"
                ? "Image と資源を再確認して起動します。稼働先の公開は別操作です。"
                : action.name === "stop"
                  ? "対象ラボの全台を停止します。停止した機器には接続できません。再作成には新しい Instance ID が必要です。"
                  : "停止したコンテナを削除し、この配置の稼働先公開を解除します。未保存の変更は失われます。取り消しはできません。"}
            </p>
            <Button variant="link" isDisabled={busy} onClick={resetAction}>
              操作を取りやめる
            </Button>
          </Alert>
        )}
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
        {!action && startSource && !reviewingLaunch && (
          <Alert
            isInline
            variant="info"
            title="起動前の確認モード（起動・導入・pull は行いません）"
          >
            <p>
              起動方法　{preferManual ? "手動で起動" : "Alred で起動"}。結果画面でも変更できます。
              元の転送: {startSource}。同じ転送先・実行コピーの
              hash、環境、Image、既存 container を確認します。
              {ssh && "SSH 経路と認証方式を確認してください。パスワードや鍵のパスフレーズが必要な場合は再入力してください。"}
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
        {!action && runtimeSource && !job && <RuntimeInstructions reported={reported} />}
        {!action && runtimeSource && (
          <Alert
            isInline
            variant="info"
            title="稼働状態の確認モード（起動・停止しません）"
          >
            <p>
              元の転送: {runtimeSource}
              。同じ転送先・生成世代・実行コピーを確認してから Docker
              の状態を読み取ります。{ssh && "SSH 認証を再入力してください。"}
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
      </div>
      {failure && <Alert isInline variant="danger" title={failure} />}
      {loaded && !servers.length && (
        <Alert
          isInline
          variant="info"
          title="利用可能な実行サーバーがありません。実行サーバー管理で登録・Project の利用許可を確認してください。"
        />
      )}
      {!recoverySource && !reviewingLaunch && (
        <Form>
          <FormGroup label="転送先の実行サーバー" fieldId="lab-transfer-server">
            <FormSelect
              id="lab-transfer-server"
              value={server}
              isDisabled={busy || locked || !!target}
              onChange={(_, v) => {
                prefer(false);
                setServer(v);
                setJob("");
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
              key={`${server}:${selected.revision}:${routeVersion}`}
              project={project}
              scope=""
              request={request}
              purpose="server"
              selectOnlyRoute
              onChoices={(items, state) => setRoutes(state === "ready" ? items.length : state)}
              disabled={busy}
              value={connection}
              routesPath={`projects/${project}/lab-transfer-routes?server_id=${encodeURIComponent(server)}`}
              onChange={(v) => {
                setConnection(v);
                setConfirmed(false);
              }}
            />
          )}
          {ssh && (routes === "error" || routes === 0) && (
            <Button variant="secondary" isDisabled={busy} onClick={() => reloadRoutes(v => v + 1)}>
              SSH 経路を再取得
            </Button>
          )}
          {ssh && routes === 1 && connection?.route_id && (
            <p>利用できる SSH 経路が 1 件のため選択しました。認証方式を確認してください。</p>
          )}
          <FormGroup label="Workspace ID" fieldId="lab-transfer-workspace">
            <TextInput
              id="lab-transfer-workspace"
              value={workspace}
              isDisabled={busy || locked}
              onChange={(_, v) => {
                setWorkspace(v);
                setJob("");
                setConfirmed(false);
              }}
            />
          </FormGroup>
          <FormGroup label="Instance ID" fieldId="lab-transfer-instance">
            <TextInput
              id="lab-transfer-instance"
              value={instance}
              isDisabled={busy || locked}
              onChange={(_, v) => {
                setInstance(v);
                setJob("");
                setConfirmed(false);
              }}
            />
          </FormGroup>
          <Checkbox
            id="lab-transfer-prepare"
            isChecked={prepare}
            isDisabled={busy || locked}
            onChange={(_, v) => {
              setPrepare(v);
              setJob("");
              setConfirmed(false);
            }}
            label="実行用フォルダーも準備する（既存の変更済みフォルダーは上書きしません）"
          />
          {prepare &&
            !transferOnly &&
            !locked &&
            !reconcileJob &&
            (eligible ? (
              <Checkbox
                id="lab-transfer-inspect"
                isChecked={follow}
                isDisabled={busy}
                onChange={(_, v) => {
                  chain(v);
                  setConfirmed(false);
                }}
                label="転送後に同じ実行先で起動前確認まで続ける（起動なし）"
              />
            ) : (
              <p>
                SSH
                のパスワードや鍵のパスフレーズが必要な場合は、転送後に起動前確認を個別に行います。
              </p>
            ))}
          {action && (
            <>
              <FormGroup label="操作理由" fieldId="lab-action-reason">
                <TextInput
                  id="lab-action-reason"
                  maxLength={500}
                  isDisabled={busy}
                  value={reason}
                  onChange={(_, v) => {
                    setReason(v);
                    setConfirmed(false);
                  }}
                />
              </FormGroup>
              <FormGroup
                label="Alred 管理者の現在のパスワード"
                fieldId="lab-action-auth"
              >
                <TextInput
                  id="lab-action-auth"
                  type="password"
                  autoComplete="current-password"
                  isDisabled={busy}
                  value={password}
                  onChange={(_, v) => setPassword(v)}
                />
              </FormGroup>
            </>
          )}
          <Checkbox
            id="lab-transfer-confirm"
            isChecked={confirmed}
            isDisabled={busy}
            onChange={(_, v) => setConfirmed(v)}
            label={
              action
                ? action.cpuRatio
                  ? `今回の CPU 超過（最大 ${action.cpuRatio} 倍）とラボの起動を承認します`
                  : `対象と影響を確認し、ラボの${labels[action.name]}を承認します`
                : runtimeSource || startSource
                  ? "対象生成世代と実行コピーを確認しました（読み取りのみ）"
                  : combine
                    ? "台帳の変更差分と転送先・世代を確認しました（起動前確認まで）"
                    : eligible && follow
                      ? "転送先と生成世代を確認しました（起動前確認まで）"
                      : "転送先と生成世代を確認しました（配置のみ。起動は行いません）"
            }
          />
          <div id={hintId} role="status" style={{ overflowWrap: "anywhere" }}>
            {busy ? (preflight ? "起動前確認を処理中です。再実行せず、下の実行状況を確認してください。" : "処理中です。下の実行状況を確認してください。")
              : missing.length ? (
                <>
                  <strong>{preflight && job && jobStartMode ? "再確認する場合" : "実行に必要な項目"}</strong>
                  <ul className="lab-check-issues">
                    {missing.map(text => <li key={text}>{text}</li>)}
                  </ul>
                </>
              ) : preflight ? "「起動前確認を実行」で確認を開始します。転送・起動は行いません。" : null}
          </div>
          <Button
            onClick={submit}
            variant={action && action.name !== "start" ? "danger" : "primary"}
            aria-describedby={hintId}
            isDisabled={busy || missing.length > 0}
          >
            {action
              ? `ラボを${labels[action.name]}する`
              : startSource
                ? "起動前確認を実行"
                : runtimeSource
                  ? "稼働状態の照会を実行"
                  : reconcileJob
                    ? "完了記録と配置を照合"
                    : combine
                      ? "台帳を公開して転送・起動前確認"
                      : eligible && follow
                        ? "転送して起動前確認"
                        : "生成物を転送・配置"}
          </Button>
        </Form>
      )}
      {job && (
        <TransferResult
          preference={preferManual}
          reportManual={ctx => {
            rememberView(job, "reported");
            resume({ ...ctx, id: ctx.transfer_id }, false);
            setReported(true);
            refreshProgress?.();
          }}
          prefer={manual => {
            prefer(manual);
            if (jobStartMode) {
              rememberView(job, manual ? "manual" : "managed");
              refreshProgress?.();
            }
          }}
          requirement={requirement}
          projectName={projectName}
          limited={transferOnly}
          peers={placements.map((v) => v.id)}
          diagram={plan ?? { lab_id: lab, generation_id: generation, rows: [] }}
          serverId={server}
          key={job}
          id={job}
          project={project}
          serverConnection={jobConnection}
          actionLabel={actionLabel}
          manage={
            recoveryAllowed && locked && !busy && !action
              ? (name, hash, ctx, cpuRatio) => {
                  if (ssh && reviewingLaunch) {
                    setConnection(null);
                    reloadRoutes(v => v + 1);
                  }
                  setServer(ctx.server_id);
                  setWorkspace(ctx.workspace_id);
                  setInstance(ctx.instance_id);
                  setPrepare(true);
                  setAction({ name, hash, cpuRatio });
                  setConfirmed(false);
                  setRuntimeSource(name === "start" ? "" : ctx.transfer_id);
                  setStartSource(name === "start" ? ctx.transfer_id : "");
                  window.requestAnimationFrame(() =>
                    form.current?.scrollIntoView({ block: "start" }),
                  );
                }
              : undefined
          }
          request={request}
          finished={(success, receipt) => {
            if (jobStartMode && success && canChooseLaunch(receipt, recoveryAllowed)) {
              setLaunchReady(job);
            }
            if (jobStartMode && success && preferManual && !launchView(job)) rememberView(job, "manual");
            refreshProgress?.();
            if (pending.current?.id === job && success) {
              setCompletedTransfer(job);
              void inspectPlacement(job, receipt);
              return;
            }
            pending.current = undefined;
            setBusy(false);
            if (success && prepare && !jobRuntimeMode && !jobStartMode)
              setCompletedTransfer(job);
          }}
          reconcile={(id) => {
            setStartSource("");
            setRuntimeSource("");
            setReconcileJob(id);
            setConfirmed(false);
            setFailure("");
          }}
          runtimeMode={jobRuntimeMode}
          startMode={jobStartMode}
          inspectStart={
            transferOnly || busy || action
              ? undefined
              : (id) => {
                  setLaunchReady("");
                  window.requestAnimationFrame(() => form.current?.scrollIntoView({ block: "center" }));
                  setStartSource(id);
                  setRuntimeSource("");
                  setReconcileJob("");
                  setConfirmed(false);
                  setFailure("");
                }
          }
          inspectRuntime={
            busy || action
              ? undefined
              : (id) => {
                  setJob("");
                  setOrigin("");
                  setReported(false);
                  setConnection(null);
                  reloadRoutes(v => v + 1);
                  setStartSource("");
                  form.current?.scrollIntoView({ block: "center" });
                  setRuntimeSource(id);
                  setReconcileJob("");
                  setConfirmed(false);
                  setFailure("");
                }
          }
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
