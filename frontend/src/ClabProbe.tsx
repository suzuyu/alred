import { TrialPicker, TrialView, titles as trialNames } from "./ClabTrial";
import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";
import {
  confirmedActions,
  operatorReviewLabel,
  type Policy,
  OperatorReview,
  OperatorSelection,
} from "./ClabOperator";
import { ClabSmoke, smokeLabels } from "./ClabSmoke";
import { projectLabel } from "./ClabOnboarding";
import { JobProgress } from "./JobProgress";
import { useJobState } from "./useJobState";

import {
  initialPlan,
  AccountFields,
  SetupFields,
  SetupReport,
  type SetupPlan,
} from "./ClabSetup";
import { LabTransfer } from "./LabTransfer";
import { useLabs } from "./VirtualLabs";
import { ServerHostTrust } from "./SSHBastionTrust";
import { BastionConnection } from "./BastionConnection";

type Request = (path: string, body?: object) => Promise<any>;
const progress: Record<string, string> = {
  transferring: "Image の照合・転送・導入確認中",
  booting: "KVM と NX-OS の応答待ち（上限 20 分）",
  prepared: "1/5　起動条件を再照合中",
  starting: "2/5　転送・起動中",
  running: "2/5　起動を確認済み",
  checking: "3/5　接続状態を確認中",
  sending: "3/5　ping で疎通を確認中",
  tested: "3/5　疎通の結果を記録済み",
  partial: "4/5　停止対象を照合中",
  stopping: "4/5　停止中",
  stopped: "4/5　停止を確認済み",
  removing: "5/5　撤去中",
  removed: "5/5　撤去を確認済み",
  unresolved: "残存状況の確認が必要です",
};

function Status({
  id,
  activity,
  get,
  completed,
  view,
  suspended,
}: {
  id: string;
  activity: string;
  get: Request;
  view?: any;
  completed: (state: string, recoveryID?: string) => void;
  suspended: boolean;
}) {
  const { job, error } = useJobState(id, get, suspended);
  const [failure, setFailure] = useState("");
  useEffect(() => {
    if (job && !["queued", "running", "cancel_requested"].includes(job.state))
      completed(
        job.state,
        job.result?.phase === "not_started" ? undefined : job.result?.test_id,
      );
  }, [job?.state]);
  return (
    <>
      {(error || failure) && (
        <Alert isInline variant="danger" title={error || failure} />
      )}
      {job && (
        <JobProgress
          job={job}
          operationPhase={
            activity === smokeLabels.run && job.state === "running"
              ? progress[job.smoke_phase] || "1/5　実行環境と構成を確認中"
              : undefined
          }
          label={
            job.state === "succeeded"
              ? activity + "結果を保存済み"
              : job.state === "failed"
                ? activity + "失敗"
                : job.state === "unknown"
                  ? activity + "の結果は未確認"
                  : job.state === "cancelled"
                    ? activity + "中断"
                    : activity + "中"
          }
        />
      )}
      {view && activity === smokeLabels.run && job?.state === "running" && (
        <>
          <p>
            {trialNames[view.pattern]}
            　画面を閉じても処理は続きます。実行履歴で結果を確認できます。中断した場合は試験
            ID で残存状況を照会してください。
          </p>
          <TrialView
            view={view}
            phase={job.smoke_phase}
            guests={job.smoke_guests}
          />
        </>
      )}
      {job?.result?.test_id && job.state !== "succeeded" && (
        <p>試験 ID　{job.result.test_id}</p>
      )}
      {job?.updated_at && (
        <small>
          状態の最終更新　{new Date(job.updated_at).toLocaleString("ja-JP")}
        </small>
      )}
      {job?.error && (
        <Alert
          isInline
          variant="warning"
          title={job.result?.operator_error || job.error}
        >
          {job.result?.phase !== "not_started" &&
            (activity === smokeLabels.run ||
              activity.includes("/5") ||
              activity === "試験の状態を照会") && (
              <p>
                操作を自動再送しません。変更を依頼済みの場合は、同じ試験 ID
                で状態を照会してください。ID は「履歴から再開」で確認できます。
              </p>
            )}
          {job.result?.operator_error && (
            <>
              <p>エラーコード　{job.error}</p>
              {activity === "運用ユーザーの事前確認" && (
                <>
                  <p>
                    設定は変更していません。選択内容と認証情報を見直し、運用ユーザーの設定内容を再確認してください。
                  </p>
                  <Button
                    variant="secondary"
                    onClick={() => jump("clab-operator-actions")}
                  >
                    今回の自動設定を見直す
                  </Button>
                </>
              )}
            </>
          )}
        </Alert>
      )}
      {job && ["queued", "running"].includes(job.state) && (
        <Button
          variant="secondary"
          onClick={() =>
            get(`jobs/${id}/cancel`, {
              reason: "利用者による" + activity + "の中断",
            }).catch((e) => setFailure(e.message))
          }
        >
          {activity}を中断
        </Button>
      )}
    </>
  );
}

export type FirstDiagnosis = {
  job: string;
  project: string;
  reason: string;
  connection: { route_id: string; method: string; username: string } | null;
};
export function ClabProbe({
  first,
  server,
  busy,
  get,
  change,
  refreshed,
  adopt,
  startPlan,
  onStep,
  editSSH,
  item,
  open,
  activeProject,
  projects,
}: {
  first?: FirstDiagnosis;
  item: any;
  activeProject: string;
  open: (page: string) => void;
  server: any;
  projects: { id: string; name: string }[];
  busy: boolean;
  get: Request;
  change: (path: string, body: object, revision: number) => Promise<any>;
  refreshed: () => Promise<void>;
  adopt: (path: string, allow: boolean, plan: SetupPlan) => void;
  startPlan?: SetupPlan;
  onStep: (step: string) => void;
  editSSH: (
    plan: SetupPlan,
    project: string,
    login: string,
    ref?: string,
  ) => void;
}) {
  const [password, setPassword] = useState(""),
    [reason, setReason] = useState(first?.reason ?? "");
  const [job, setJob] = useState(first?.job ?? ""),
    [error, setError] = useState("");
  const [project, setProject] = useState(() => {
    if (first) return first.project;
    if (server.transport !== "ssh") return "";
    const allowed = projects.filter(
      (p) =>
        server.allowed_projects.includes("*") ||
        server.allowed_projects.includes(p.id),
    );
    return allowed.length === 1 ? allowed[0].id : "";
  });
  const [trusted, setTrusted] = useState(false);
  const needsKey = server.transport === "ssh" && !trusted;
  const [connection, setConnection] = useState<any>(first?.connection ?? null);
  const [plan, setPlan] = useState(() => startPlan ?? initialPlan(server));
  const [configuring, setConfiguring] = useState(false);
  const [result, setResult] = useState<any>();
  const [pending, setPending] = useState(!!first);
  const [activity, setActivity] = useState("環境確認");

  // Keep manual exclusions separate from facts that expire when the SSH context changes.
  const [requested, setRequested] = useState<string[]>(
    () => server.operator_setup?.actions ?? [],
  );
  const [sudo, setSudo] = useState(false);
  const passwordAuth = connection?.method === "runtime-password";
  const policy: Policy | null =
    server.transport === "ssh" &&
    plan.account !== "login" &&
    server.operator_setup?.username === plan.username
      ? server.operator_setup
      : null;
  const [observed, setObserved] = useState<{
    context: string;
    done: string[];
    login: string;
  }>();

  const context = JSON.stringify([
    plan,
    project,
    connection?.route_id,
    connection?.username,
    connection?.method,
  ]);
  const [origin, setOrigin] = useState(first ? context : "");
  const current = observed?.context === context ? observed : undefined;
  const sameLogin = passwordAuth
    ? connection.username === plan.username
    : current?.login === plan.username;
  const selected = (policy?.actions ?? []).filter(
    (id) => requested.includes(id) && !current?.done.includes(id),
  );
  const canPlan = !!policy && !sameLogin && selected.length > 0;
  const key = JSON.stringify([context, selected, sudo]);
  function updateConnection(value: any) {
    if (
      connection?.route_id !== value?.route_id ||
      connection?.method !== value?.method ||
      connection?.username !== value?.username
    ) {
      setObserved(undefined);
      setSudo(false);
      setResult(undefined);
      setTrial("");
    }
    setConnection(value);
  }
  const unavailable =
    needsKey ||
    busy ||
    pending ||
    !reason.trim() ||
    !server.enabled ||
    (server.transport === "ssh" &&
      ((plan.account !== "login" && !plan.username.trim()) ||
        !project ||
        !connection ||
        (passwordAuth && !connection.username)));
  const blocked =
    unavailable || !password || (passwordAuth && !connection.password);
  const [trial, setTrial] = useState("");
  const [preview, setPreview] = useState<any>(),
    [runningView, setRunningView] = useState<any>();
  const selectionKey = JSON.stringify([server.id, server.revision, project]);
  const proposed = preview?.key === selectionKey ? preview.value : null;
  async function run(
    stage: "connect" | "diagnose" | "smoke",
    confirmation?: string,
    operator: boolean | { sshSecret: string; adminPassword: string } = false,
    smoke?: { action: string; test_id?: string; approve?: string },
  ) {
    const auth = typeof operator === "object" ? operator : undefined;
    if (operator && (!canPlan || unavailable || !!confirmation !== !!auth))
      return;
    setRunningView(smoke?.action === "run" ? proposed : null);
    setResult(undefined);
    setJob("");
    setPending(true);
    setOrigin(operator ? key : context);
    setActivity(
      smoke
        ? smokeLabels[smoke.action]
        : operator
          ? confirmation
            ? "運用ユーザーの設定"
            : "運用ユーザーの事前確認"
          : "環境確認",
    );

    setError("");
    try {
      const result = await change(
        "admin/clab-setup-jobs",
        {
          plan: smoke
            ? { stage, ...smoke }
            : {
                ...plan,
                ...(operator && canPlan
                  ? { provision: selected, sudo_login: sudo && passwordAuth }
                  : {}),
                account: plan.account === "login" ? "existing" : plan.account,
                stage,
              },
          confirmation,
          id: server.id,
          revision: server.revision,
          current_password: auth?.adminPassword ?? password,
          reason,
          request_key: crypto.randomUUID().replaceAll("-", ""),
          project_id: project || null,
          bastion: auth
            ? {
                ...connection,
                [passwordAuth ? "password" : "key_passphrase"]: auth.sshSecret,
              }
            : server.transport === "ssh"
              ? connection
              : null,
        },
        server.revision,
      );
      setJob(result.id);
      if (smoke) requestAnimationFrame(() => jump("clab-progress"));
    } catch (e) {
      setPending(false);
      setError((e as Error).message);
    } finally {
      setPassword("");
      setConnection((v: any) =>
        v ? { ...v, password: "", key_passphrase: "" } : null,
      );
    }
  }
  function updatePlan(value: SetupPlan) {
    if (plan.username !== value.username || plan.account !== value.account) {
      setSudo(false);
    }
    setObserved(undefined);
    setPlan(value);
    setResult(undefined);
  }
  const accountFields = (
    <AccountFields server={server} plan={plan} update={updatePlan} />
  );
  const live = origin === context || origin === key ? result : undefined;
  const review = live?.data.provisioning;
  const planning =
    canPlan &&
    !review?.confirmation &&
    !review?.applied.length &&
    (review?.authority === "未確認" || !review);
  const prepared =
    error && activity !== smokeLabels.run
      ? "pending"
      : currentPreparation(item);
  const latest = item.latest?.result;
  const switched =
    !!startPlan &&
    plan.account === "existing" &&
    !!plan.username &&
    plan.username === startPlan.username &&
    server.transport === "ssh" &&
    (sameLogin || connection?.method === "stored-key");
  const diagnostic = live?.data;
  const ready =
    prepared === "ready" &&
    diagnostic?.preparation === "ready" &&
    !canPlan &&
    !review &&
    !["照合不能", "併存・別実体が優先", "未導入"].includes(
      diagnostic.installation?.state,
    ) &&
    (server.transport !== "ssh" ||
      ["ROOT", "GROUP_AND_SUID"].includes(diagnostic.launch_access));
  const operatorPending = pending && origin === key;
  const step = !server.enabled
    ? "disabled"
    : operatorPending
      ? "operatorPending"
      : review?.confirmation
        ? "approve"
        : review?.applied.length || (review && !review.pending.length)
          ? "switch"
          : planning
            ? "operator"
            : switched &&
                !diagnostic?.preparation &&
                diagnostic?.stage !== "smoke"
              ? "recheck"
              : ready
                ? "test"
                : prepared;
  useEffect(() => onStep(step), [step, onStep]);
  const savedReady = step === "ready" && !live && !canPlan;
  const diagnoseLabel =
    step === "recheck"
      ? plan.username + " で再診断"
      : savedReady || ready || diagnostic?.stage === "smoke"
        ? "実行環境を確認（起動なし）"
        : "サーバーを診断";
  useEffect(() => {
    if (!live || pending) return;
    if (ready) jump("clab-smoke");
    else document.getElementById("clab-report")?.focus();
  }, [live, ready, pending]);
  const reviewing = step === "approve" || step === "switch";
  const reviewLabel = operatorReviewLabel(plan.username);
  const missingInput =
    !project && server.transport === "ssh"
      ? "clab-probe-project"
      : server.transport === "ssh" &&
          (!connection ||
            (passwordAuth && (!connection.username || !connection.password)))
        ? "clab-login-input"
        : !password
          ? "clab-probe-password"
          : "clab-probe-reason";
  function switchSSH() {
    editSSH(
      { ...plan, account: "existing", username: live.data.account.name },
      project,
      live.data.login.user,
      review?.credential_ref,
    );
  }
  const smokeResult = diagnostic?.stage === "smoke" ? live : null;
  const testing =
    !!project &&
    !pending &&
    !planning &&
    !review &&
    (ready || (!!smokeResult && diagnostic.phase !== "removed"));
  const batchDone =
    smokeResult?.data.batch &&
    diagnostic.phase === "removed" &&
    trial === diagnostic.test_id;
  const offerBatch =
    (savedReady || ready) && !trial && !pending && !smokeResult;
  const reauth = (
    <>
      {offerBatch && project && (
        <TrialPicker
          key={selectionKey}
          server={server}
          project={project}
          get={get}
          busy={busy}
          onChange={(value) => setPreview({ key: selectionKey, value })}
        />
      )}
      <p>
        {offerBatch
          ? "一括試験の本人確認は 1 回です。ログイン中の Alred 管理者のパスワードと理由を入力してください。"
          : "ログイン中の Alred 管理者のパスワードを入力してください。"}
      </p>
      <FormGroup
        label="環境確認の再認証パスワード"
        fieldId="clab-probe-password"
      >
        <TextInput
          id="clab-probe-password"
          type="password"
          autoComplete="current-password"
          value={password}
          isDisabled={busy || needsKey}
          onChange={(_, v) => setPassword(v)}
        />
      </FormGroup>
      <FormGroup label="環境確認の理由" fieldId="clab-probe-reason">
        <TextInput
          id="clab-probe-reason"
          value={reason}
          isDisabled={busy}
          onChange={(_, v) => setReason(v)}
        />
      </FormGroup>
      {offerBatch && (
        <section className="clab-smoke-guide" aria-label="一括試験の承認">
          <strong>
            実行先　{server.id} ／ Project{" "}
            {project
              ? projectLabel(projects, project)
              : "lab Project を選択してください"}
          </strong>
          <p>
            <code>{server.runtime_root}</code>{" "}
            で試験します。停止後に試験用のコンテナと配置を撤去し、操作記録を残します。
            {[proposed?.selected, proposed?.selected.linux].some(
              (item) => item?.archive && !item.present,
            ) && <strong>　不足している Image の導入と保持を含みます。</strong>}
          </p>
          <Button
            id="clab-run"
            isDisabled={blocked || !project || !proposed?.plan}
            onClick={() => run("smoke", undefined, false, proposed.plan)}
          >
            {proposed?.selected.external && "外部管理網への接続を"}
            {proposed && proposed.pattern !== "linux"
              ? "承認して " + trialNames[proposed.pattern] + "を実行"
              : "承認して Linux 2 台で一括試験"}
          </Button>
        </section>
      )}
    </>
  );
  const diagnosisActions = (
    <div className="lab-actions">
      <Button
        id="clab-diagnose"
        variant={
          offerBatch ||
          canPlan ||
          review ||
          ready ||
          live?.data.stage === "smoke"
            ? "secondary"
            : "primary"
        }
        isDisabled={blocked}
        onClick={() => run("diagnose")}
      >
        {diagnoseLabel}
      </Button>
      <Button
        variant="secondary"
        isDisabled={blocked}
        onClick={() => run("connect")}
      >
        接続だけ確認
      </Button>
      {policy && !sameLogin && (
        <Button
          variant={planning ? "primary" : "secondary"}
          isDisabled={blocked || !canPlan}
          onClick={() => run("diagnose", undefined, true)}
        >
          {reviewLabel}
        </Button>
      )}
    </div>
  );
  const actions = !pending &&
    !canPlan &&
    prepared === "ready" &&
    (!live || live.data.preparation === "ready") && (
      <ReadyActions
        server={server}
        activeProject={project || activeProject}
        request={get}
        open={open}
      />
    );
  return (
    <section>
      <Title headingLevel="h2">サーバー診断　{server.name}</Title>
      {error && <Alert isInline variant="danger" title={error} />}
      {/* Preserve the selected SSH route while the confirmation is open. */}
      {operatorPending && !job && (
        <p role="status">
          {plan.username} の設定に関する要求を送信しています。
        </p>
      )}
      <div
        className="clab-diagnosis-form"
        hidden={reviewing || operatorPending}
      >
        <p>
          診断では OS・資源・作業ディレクトリ・Docker・Containerlab・導入済み
          Image を読み取ります。設定変更やラボの起動は行いません。
        </p>
        {!pending &&
          (!live || planning || review || ready || step === "recheck") && (
            <div className="clab-workspace">
              <strong>
                {preparationTitle(
                  step,
                  server.transport === "ssh",
                  plan.username,
                )}
              </strong>
              <p>
                {needsKey && server.enabled
                  ? "先に実行サーバーのホスト鍵の登録状況を確認してください。"
                  : step === "operator"
                    ? "今回の自動設定を確認します。事前確認では設定を変更しません。"
                    : step === "recheck"
                      ? "運用ユーザーの SSH 経路を確認し、「" +
                        diagnoseLabel +
                        "」を押してください。"
                      : ready
                        ? "実行環境を確認しました。起動と疎通を試す場合は、下の「Linux 2 台で動作確認」に進んでください。"
                        : prepared === "legacy"
                          ? "保存済みの情報はバージョンと Image 一覧のみです。CPU・メモリ・KVM と作業ディレクトリを確認するため、下の「サーバーを診断」を押してください。"
                          : prepared === "ready"
                            ? "サーバーの登録は完了しています。前回の診断でラボの転送条件を確認しました。"
                            : prepared === "disabled"
                              ? "編集で利用を許可してください。"
                              : "認証情報と診断の理由を入力し、「サーバーを診断」を押してください。"}
              </p>
              {planning && !needsKey && (
                <Button
                  isDisabled={busy}
                  onClick={() =>
                    blocked
                      ? focusMissing(missingInput)
                      : run("diagnose", undefined, true)
                  }
                >
                  {blocked ? "不足している入力欄へ" : reviewLabel}
                </Button>
              )}
              {item.environment_confirmed && latest && (
                <p>
                  Docker {latest.docker_server_version} ／ Containerlab{" "}
                  {latest.containerlab_version} ／ 導入済み Image{" "}
                  {latest.images?.length ?? "未確認"} 件
                </p>
              )}
              {latest?.completed_at && (
                <small>前回の取得　{latest.completed_at}</small>
              )}
              {savedReady && !needsKey && (
                <section
                  className="clab-smoke-guide"
                  aria-label="登録後の動作試験"
                >
                  <Title headingLevel="h3">
                    Containerlab の動作試験（任意）
                  </Title>
                  <p>
                    基本試験では Linux コンテナ 2 台を起動し、2 台の間で ping
                    を最大 3 回送ります。通常ラボの作成は不要です。
                  </p>
                  <p>
                    試験パターンから Image 転送や N9Kv
                    の動作確認も選べます。事前に構成図と YAML を確認できます。
                  </p>
                  <p>
                    lab Project
                    と運用ユーザーの接続を確認し、試験内容を確認して承認ボタンを押してください。事前の診断や試験
                    ID の入力は不要です。
                  </p>
                  {project && offerBatch && (
                    <Button
                      variant="primary"
                      onClick={() => focusMissing("clab-trial-pattern")}
                    >
                      試験パターンと構成図を確認
                    </Button>
                  )}
                  <Button
                    variant="secondary"
                    onClick={() =>
                      focusMissing(
                        !project
                          ? "clab-probe-project"
                          : blocked
                            ? missingInput
                            : "clab-run",
                      )
                    }
                  >
                    {!project
                      ? "Project を選択"
                      : blocked
                        ? "認証情報と理由の入力へ"
                        : "一括試験の承認へ"}
                  </Button>
                </section>
              )}
              {!live && actions && (
                <details className="clab-advanced">
                  <summary>通常ラボの作成・転送と Image 管理</summary>
                  {actions}
                </details>
              )}
            </div>
          )}
        <FormGroup
          label="環境確認に利用する Project"
          fieldId="clab-probe-project"
        >
          <FormSelect
            id="clab-probe-project"
            value={project}
            isDisabled={busy || pending}
            onChange={(_, v) => {
              if (v === project) return;
              setProject(v);
              setJob("");
              setPassword("");
              setTrial("");
              setConnection(null);
              setObserved(undefined);
              setSudo(false);
              setResult(undefined);
            }}
          >
            <FormSelectOption
              value=""
              label={
                server.transport === "ssh"
                  ? "Project を選択してください"
                  : "指定なし（全 Project 共通の Image だけを照合）"
              }
            />
            {projects
              .filter(
                (p) =>
                  server.allowed_projects.includes("*") ||
                  server.allowed_projects.includes(p.id),
              )
              .map((p) => (
                <FormSelectOption
                  key={p.id}
                  value={p.id}
                  label={projectLabel(projects, p.id)}
                />
              ))}
          </FormSelect>
        </FormGroup>
        {server.transport === "ssh" && server.enabled && (
          <ServerHostTrust
            key={server.ssh_profile}
            profile={server.ssh_profile}
            request={get}
            viaProject={project || undefined}
            onReady={setTrusted}
          />
        )}
        {server.transport === "ssh" && trusted && project && (
          <div id="clab-login-input" tabIndex={-1}>
            <BastionConnection
              project={project}
              scope=""
              request={get}
              value={connection}
              onChange={updateConnection}
              purpose="server"
              setupLogin={prepared !== "ready" || passwordAuth}
              selectOnlyRoute
              initialAuth={
                first?.project === project
                  ? (first.connection ?? undefined)
                  : undefined
              }
              disabled={busy || pending}
              routesPath={`admin/clab-server-routes?server_id=${encodeURIComponent(server.id)}&project_id=${encodeURIComponent(project)}`}
            />
          </div>
        )}
        {server.transport === "ssh" && trusted && (
          <p>
            ホスト鍵は共通 SSH 定義で検証します。経路が表示されない場合は、登録
            profile の server 用途・Web 実行元・Project 許可を確認してください。
          </p>
        )}
        {server.transport === "ssh" &&
          (prepared === "ready" && !server.operator_setup ? (
            <details className="clab-advanced">
              <summary>
                運用ユーザーと作業先　{plan.username || "SSH ログインユーザー"}
                　／　{plan.root || "ホームから提案"}
              </summary>
              {accountFields}
            </details>
          ) : (
            accountFields
          ))}
        {policy && sameLogin && (
          <p>
            運用ユーザー本人で診断します。自動設定には別の管理用 SSH
            ユーザーで接続してください。
          </p>
        )}
        {policy && !sameLogin && (
          <OperatorSelection
            policy={policy}
            diagnosis={live?.data}
            completed={current?.done ?? []}
            selected={selected}
            update={(actions) => {
              if (review) setResult(undefined);
              setRequested(actions);
            }}
            password={passwordAuth}
            sudo={sudo}
            setSudo={(value) => {
              if (review) setResult(undefined);
              setSudo(value);
            }}
            disabled={pending || busy}
          />
        )}
        <details
          className="clab-advanced"
          open={configuring}
          onToggle={(e) => setConfiguring(e.currentTarget.open)}
        >
          <summary>実行環境の設定・診断条件</summary>
          {server.transport !== "ssh" && accountFields}
          <SetupFields plan={plan} update={updatePlan} />
        </details>
        {!testing && !pending && !batchDone && reauth}
        {planning && (
          <p role="status">
            SSH 認証情報と環境確認の再認証パスワードを入力し、「{reviewLabel}
            」を押してください。事前確認では変更しません。
          </p>
        )}
        {!testing && !pending && !batchDone && diagnosisActions}
        {!pending && !planning && !review && (
          <ClabSmoke
            key={context}
            server={server}
            project={project}
            projectName={projectLabel(projects, project)}
            batchOffered={offerBatch}
            diagnoseLabel={diagnoseLabel}
            blocked={blocked}
            result={smokeResult}
            trial={trial}
            setTrial={setTrial}
            get={get}
            ready={ready || (prepared === "ready" && !!smokeResult)}
            submit={(action, test_id, confirmation) =>
              run("smoke", confirmation, false, {
                action,
                ...(test_id ? { test_id } : {}),
              })
            }
            auth={
              missingInput === "clab-login-input"
                ? () => focusMissing(missingInput)
                : undefined
            }
          >
            {testing && reauth}
          </ClabSmoke>
        )}
        {batchDone && (
          <Button
            variant="secondary"
            onClick={() => {
              setTrial("");
              setJob("");
              setResult(undefined);
              setReason("");
              requestAnimationFrame(() =>
                focusMissing(
                  passwordAuth ? "clab-login-input" : "clab-trial-pattern",
                ),
              );
            }}
          >
            新しい試験の入力へ
          </Button>
        )}
        {testing && (
          <details className="clab-advanced">
            <summary>実行環境や接続を再確認する場合</summary>
            <p>
              再診断すると試験の表示が閉じます。試験を続けるには「過去の試験を再開・照会」から同じ試験
              ID を選んでください。
            </p>
            {diagnosisActions}
          </details>
        )}
      </div>
      {live && live.data.stage !== "smoke" && (
        <SetupReport
          key={"report-" + job}
          result={live}
          server={server}
          next={
            <>
              {live.data.provisioning && (
                <OperatorReview
                  data={live.data}
                  passwordAuth={passwordAuth}
                  sudo={sudo}
                  reason={reason}
                  disabled={unavailable || !canPlan}
                  switchSSH={switchSSH}
                  back={() => {
                    setResult(undefined);
                    setJob("");
                    requestAnimationFrame(() =>
                      jump(
                        step === "approve"
                          ? "clab-operator-actions"
                          : "clab-login-input",
                      ),
                    );
                  }}
                  apply={(sshSecret, adminPassword) =>
                    run("diagnose", review.confirmation, {
                      sshSecret,
                      adminPassword,
                    })
                  }
                />
              )}
              {!reviewing && (
                <DiagnosisSummary
                  canTest={ready}
                  automatic={!!policy}
                  selectedActions={selected}
                  planning={planning}
                  data={live.data}
                  item={item}
                  open={open}
                  editSSH={switchSSH}
                />
              )}
              {actions}
            </>
          }
          disabled={blocked}
          adopt={(path, allow) => adopt(path, allow, plan)}
          configure={() => {
            if (server.transport !== "ssh") setConfiguring(true);
            requestAnimationFrame(() => jump("clab-account"));
          }}
          apply={() => run("diagnose", result.data.confirmation)}
        />
      )}
      {job && (
        <div id="clab-progress" tabIndex={-1}>
          <Status
            key={job}
            id={job}
            view={runningView}
            activity={activity}
            get={get}
            completed={async (state, recoveryID) => {
              if (recoveryID && origin === context) setTrial(recoveryID);
              try {
                const [, reply] = await Promise.all([
                  refreshed(),
                  state === "succeeded"
                    ? get("jobs/" + job + "/artifacts")
                    : undefined,
                ]);
                if (reply) {
                  if (reply.data.stage === "smoke")
                    setTrial(reply.data.test_id);
                  const data = reply.data;
                  if (data.account && origin === context) {
                    const done = confirmedActions(data, plan.username);
                    setObserved({ context, done, login: data.login.user });
                  } else if (
                    data.provisioning &&
                    origin === key &&
                    !data.provisioning.confirmation &&
                    !data.provisioning.pending.some(
                      (id: string) => !data.provisioning.applied.includes(id),
                    )
                  ) {
                    const done = confirmedActions(data, plan.username);
                    setObserved({
                      context,
                      done: [...new Set([...(current?.done ?? []), ...done])],
                      login: data.login.user,
                    });
                    setRequested([]);
                    setSudo(false);
                    setOrigin(context);
                  }
                  setResult(reply);
                }
              } catch (e) {
                setError((e as Error).message);
              } finally {
                setPending(false);
              }
            }}
            suspended={busy}
          />
        </div>
      )}
    </section>
  );
}

export function ClabEnvironment({ item }: { item: any }) {
  const [query, setQuery] = useState("");
  const value = item.latest?.result;
  if (!value) return <p>環境情報は未取得です。</p>;
  const images = (value.images || []).filter((row: any) =>
    `${row.repository}:${row.tag}`.includes(query),
  );
  return (
    <section>
      <details className="clab-advanced">
        <summary>診断結果の詳細</summary>
        {!item.environment_confirmed && (
          <Alert
            isInline
            variant="warning"
            title="現登録での完全な確認は未完了です。表示された過去・部分取得だけで Image の不足や稼働可否を判断しないでください。"
          />
        )}
        <p>
          Containerlab: {value.containerlab_version || "未確認"} ／ Docker
          server: {value.docker_server_version || "未確認"} ／{" "}
          {value.os || "未確認"} / {value.architecture || "未確認"}
        </p>
        <p>
          取得完了: {value.completed_at || "未完了"} ／ 登録 revision:{" "}
          {value.revision} ／ endpoint: {value.endpoint || "未確認"}
        </p>
        {value.error_code && <p>確認状態: {value.error_code}</p>}
        <ul>
          {Object.entries(value.commands || {}).map(
            ([name, c]: [string, any]) => (
              <li key={name}>
                {name}: {c.status} / exit {c.exit_code ?? "未取得"}
              </li>
            ),
          )}
        </ul>
      </details>
      <details className="clab-advanced">
        <summary>導入済み Image 一覧（{value.images?.length ?? 0} 件）</summary>
        <FormGroup
          label="Image の絞り込み（repository / TAG）"
          fieldId="clab-images-query"
        >
          <TextInput
            id="clab-images-query"
            value={query}
            onChange={(_, v) => setQuery(v)}
          />
        </FormGroup>
        <div style={{ overflowX: "auto" }}>
          <table
            className="pf-v6-c-table pf-m-compact"
            aria-label="導入済み Image"
          >
            <thead>
              <tr>
                <th>Repository</th>
                <th>TAG</th>
                <th>Image ID</th>
              </tr>
            </thead>
            <tbody>
              {images.slice(0, 200).map((r: any) => (
                <tr key={r.repository + ":" + r.tag}>
                  <td>{r.repository}</td>
                  <td>{r.tag}</td>
                  <td style={{ overflowWrap: "anywhere" }}>{r.image_id}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!images.length && (
          <p>
            {item.environment_confirmed
              ? "条件に一致する Image はありません。"
              : "一致する Image を確認できません。未取得の可能性があります。"}
          </p>
        )}
        {images.length > 200 && (
          <p>
            {images.length} 件中 200
            件を表示しています。絞り込みを追加してください。
          </p>
        )}
      </details>
    </section>
  );
}

const titles: Record<string, string> = {
  pending: "初回診断が必要です",
  operatorPending: "運用ユーザーの設定を処理中",
  operator: "運用ユーザーの準備が必要です",
  approve: "設定内容を確認してください",
  switch: "運用ユーザーの SSH 接続を設定してください",
  recheck: "運用ユーザーで再診断してください",
  test: "サーバーの準備が完了しました",
  legacy: "環境情報のみ",
  disabled: "利用停止中",
  docker: "Docker を確認",
  containerlab: "Containerlab を確認",
  daemon: "Docker の応答・Image 一覧を確認",
  account: "運用ユーザーを確認",
  workspace: "作業ディレクトリを確認",
  resources: "資源情報を再確認",
  ready: "利用準備完了",
};
export function currentPreparation(item: any): string {
  if (!item.server.enabled) return "disabled";
  const v = item.latest;
  if (
    !v?.result ||
    v.revision !== item.server.revision ||
    (v.state === "CONFIRMED" && !item.environment_confirmed)
  )
    return "pending";
  const prep = v.result.preparation;
  if (prep === "ready" && !item.environment_confirmed) return "pending";
  return prep || (item.environment_confirmed ? "legacy" : "pending");
}
export function preparationTitle(prep: string, ssh = false, name?: string) {
  if (name && prep === "operator")
    return "運用ユーザー " + name + " の設定が必要です";
  if (name && prep === "approve") return name + " への変更を確認してください";
  if (name && prep === "switch")
    return name + " での SSH 接続に切り替えてください";
  if (ssh && prep === "ready") return "転送準備完了";
  return titles[prep] ?? titles.pending;
}
function focusMissing(id: string) {
  if (id === "clab-login-input") {
    const inputs = document.querySelectorAll<
      HTMLInputElement | HTMLSelectElement
    >("#clab-login-input select, #clab-login-input input");
    const missing = Array.from(inputs).find(
      (input) => !input.disabled && !input.value,
    );
    if (missing) {
      missing.focus();
      return;
    }
  }
  jump(id);
}

function jump(id: string) {
  const target = document.getElementById(id);
  if (!target) return;
  const details = target.closest("details");
  if (details) details.open = true;
  target.focus();
  target.scrollIntoView({ block: "center" });
}

function DiagnosisSummary({
  canTest,
  automatic,
  selectedActions,
  planning,
  data: d,
  editSSH,
  item,
  open,
}: {
  canTest: boolean;
  automatic: boolean;
  selectedActions: string[];
  planning: boolean;
  data: any;
  editSSH: () => void;
  item: any;
  open: (page: string) => void;
}) {
  const s = d.system;
  const prep =
    d.preparation === "ready" ? currentPreparation(item) : d.preparation;
  const bootstrap = item.server.transport === "ssh" && prep === "account";
  const status = d.account.status;
  const missingUser = status === "ユーザーなし" || status === "新規作成予定";
  const reconnect = status === "対象ユーザーで再接続";
  const chooseActions =
    automatic && !d.provisioning && (missingUser || reconnect);
  const missingGroups = selectedActions.some(
    (id) => d.operator_groups?.[id] === "グループなし",
  );
  const workspace = prep === "workspace" || prep === "account";
  const kvm = [s.virtualization, s.kvm.device];
  const tools = [
    ["docker", "Docker"],
    ["containerlab", "Containerlab"],
  ].filter(([key]) => d[key].status !== "導入済み");
  const missing =
    d.inventory_complete &&
    d.images.some((row: any) => row.status !== "配置済み");
  const installed = item.environment_confirmed
    ? item.latest?.result.images
    : null;
  return (
    <section className="clab-workspace" aria-label="診断のまとめ">
      {d.installation && (
        <details
          open={["併存・別実体が優先", "照合不能", "未導入"].includes(
            d.installation.state,
          )}
          style={{ overflowWrap: "anywhere" }}
        >
          <summary>
            Containerlab の導入状況　{d.installation.state}　
            {d.installation.selected}
          </summary>
          <p>
            実体 {d.installation.binary || "未確認"} ／ 実行版{" "}
            {d.containerlab.version || "未確認"} ／ UID:GID とモード{" "}
            {d.installation.mode || "未確認"}
          </p>
          <p>
            RPM 版 {d.installation.rpm_version || "未確認"}　
            {d.installation.rpm_path} ／ 所有パッケージ{" "}
            {d.installation.owner || "未確認"} ／ 初回設定の印{" "}
            {d.installation.marker == null
              ? "未確認"
              : d.installation.marker
                ? "あり"
                : "なし"}
          </p>
          <p>{d.installation.guide}</p>
        </details>
      )}
      <Title headingLevel="h3">
        {preparationTitle(prep, item.server.transport === "ssh")}
      </Title>
      {bootstrap ? (
        <>
          <p>
            今回の SSH ログインは <strong>{d.login.user}</strong>
            、運用ユーザーは <strong>{d.account.name}</strong>（{status}
            ）です。Docker・KVM の権限は {d.login.user} での確認結果です。
          </p>
          {d.operator_groups && (
            <p>
              <strong>{d.account.name}</strong> の所属　docker　
              {d.operator_groups.docker} ／ clab_admins　
              {d.operator_groups.clab_admins}
            </p>
          )}
          {chooseActions && planning && !missingGroups && (
            <div className="lab-actions">
              <Button onClick={() => jump("clab-login-input")}>
                {d.account.name} の事前確認へ
              </Button>
              <span>
                今回の自動設定を確認し、認証情報を入力して「
                {operatorReviewLabel(d.account.name)}
                」を押してください。まだ設定は変更しません。
              </span>
            </div>
          )}
          {chooseActions && (!planning || missingGroups) && (
            <div className="lab-actions">
              <Button onClick={() => jump("clab-operator-actions")}>
                {missingGroups
                  ? "今回の自動設定を見直す"
                  : "今回の自動設定を選ぶ"}
              </Button>
              <span>
                {missingGroups
                  ? "選択したグループが実行サーバーにありません。導入状況を確認するか、今回の対象から外してください。"
                  : missingUser
                    ? "ユーザー作成から始めます。"
                    : "既存ユーザーに鍵を追加する場合は、公開鍵の登録を選びます。"}{" "}
                SSH 接続の切り替えは鍵の準備後です。
              </span>
            </div>
          )}
          {d.provisioning ? (
            <p>作業ディレクトリは運用ユーザーに切り替えた後で確認します。</p>
          ) : missingUser || reconnect ? (
            <>
              <details open={!chooseActions}>
                <summary>手動で設定する場合の手順</summary>
                <ol>
                  <li>
                    {missingUser ? (
                      <>
                        管理者が <strong>{d.account.name}</strong>{" "}
                        の未作成を確認し、承認後にホーム付きで作成します。
                      </>
                    ) : (
                      <>
                        <strong>{d.account.name}</strong> は既に存在します。UID
                        と用途を確認してください。再作成は不要です。
                      </>
                    )}
                  </li>
                  <li>
                    鍵認証を使う場合は Alred 側で秘密鍵を管理し、実行サーバーの{" "}
                    {d.account.name} の <code>~/.ssh/authorized_keys</code>{" "}
                    に対応する公開鍵だけを登録します。
                  </li>
                  <li>
                    運用ユーザー用の SSH 接続先を選択または新規登録し、「
                    {d.account.name}{" "}
                    に切り替えて再診断」を押します。本人確認後に作業ディレクトリの作成を許可できます。
                  </li>
                </ol>
                <p>
                  {automatic
                    ? "自動設定は上の「今回の自動設定」で選択します。"
                    : "手動で準備するか、実行サーバーの「設定変更」で自動設定を許可してください。"}
                  次の画面で「同じサーバーで鍵認証を設定」を選ぶと接続先の入力を省けます。
                </p>
              </details>
            </>
          ) : (
            <p>
              {status === "同名あり"
                ? "既存ユーザーを使う場合は「名前を指定して確認」を選び直してください。新規作成には別の名前を指定します。"
                : "管理者にユーザー名と UID を確認してから再診断してください。"}
            </p>
          )}
        </>
      ) : prep === "ready" ? (
        <p>
          {canTest && (
            <Button
              variant="secondary"
              onClick={() => focusMissing("clab-trial-pattern")}
            >
              動作試験の選択へ
            </Button>
          )}
          通常ラボは作成または転送できます。必要な
          Image・資源・管理網はラボごとの起動前確認で照合します。
        </p>
      ) : workspace ? (
        <p>
          {d.confirmation
            ? "作成先を確認し、今回の作成を許可してください。"
            : prep === "account"
              ? "運用ユーザーと接続ユーザーを確認し、設定後に再診断してください。"
              : "登録先と診断した候補を照合し、作業ディレクトリを設定してください。"}
        </p>
      ) : tools.length || prep === "daemon" ? (
        <p>
          手順に沿って導入状況と権限を確認し、設定後にもう一度「サーバーを診断」を押してください。
        </p>
      ) : (
        <p>登録内容と未確認項目を確認し、再診断してください。</p>
      )}
      <div className="lab-actions">
        {bootstrap ? (
          <>
            {missingUser && !d.provisioning?.confirmation && (
              <Button
                variant={chooseActions || planning ? "secondary" : "primary"}
                onClick={() => jump("clab-step-専用ユーザー")}
              >
                運用ユーザーの作成手順
              </Button>
            )}
            {(reconnect || missingUser) && !d.provisioning?.confirmation && (
              <Button
                variant={
                  chooseActions || planning || missingUser
                    ? "secondary"
                    : "primary"
                }
                onClick={editSSH}
              >
                {d.account.name} での SSH 接続に切り替える
              </Button>
            )}
            <Button variant="secondary" onClick={() => jump("clab-account")}>
              運用ユーザーを変更
            </Button>
          </>
        ) : (
          workspace && (
            <Button
              onClick={() =>
                jump(
                  d.confirmation ? "clab-create-workspace" : "clab-workspace",
                )
              }
            >
              {d.confirmation ? "今回の作成を確認" : "実行環境を設定する"}
            </Button>
          )
        )}
        {!bootstrap &&
          tools.map(([id, name]) => (
            <Button key={id} onClick={() => jump("clab-step-" + id)}>
              {name}{" "}
              {d[id].status === "未導入"
                ? "の導入手順を確認"
                : "の確認手順を見る"}
            </Button>
          ))}
        {prep === "daemon" && (
          <Button
            onClick={() =>
              jump(
                d.daemon === "応答あり"
                  ? "clab-probe-password"
                  : "clab-step-Docker daemon",
              )
            }
          >
            {d.daemon === "応答あり"
              ? "再診断へ"
              : "Docker の応答を確認する手順"}
          </Button>
        )}
        {prep === "resources" && (
          <Button onClick={() => jump("clab-probe-password")}>再診断へ</Button>
        )}
      </div>
      {!bootstrap &&
        d.account.status === "本人確認済み" &&
        ["GROUP_UNCONFIRMED", "SUID_UNCONFIRMED"].includes(d.launch_access) && (
          <section aria-label="起動条件の確認">
            <p>
              <strong>起動権限は未確認です。</strong> {d.login.user}{" "}
              での管理起動は保留です。
              {prep === "ready" && "ラボの転送はできます。"}
            </p>
            {d.launch_checks ? (
              <dl className="clab-facts">
                <div>
                  <dt>clab_admins</dt>
                  <dd>{d.launch_checks.group}</dd>
                </div>
                <div>
                  <dt>Containerlab 実行ファイル</dt>
                  <dd>{d.launch_checks.binary}</dd>
                </div>
                <div>
                  <dt>マウント条件</dt>
                  <dd>{d.launch_checks.mount}</dd>
                </div>
              </dl>
            ) : (
              <p>不足項目を確認するには、運用ユーザーで再診断してください。</p>
            )}
            {d.launch_checks?.group === "グループなし" &&
              d.launch_checks.binary === "適合" && (
                <p>
                  <strong>
                    SUID が有効で、実行できる全員が root
                    相当になる恐れがあります。
                  </strong>{" "}
                  管理者が利用者の範囲を確認するまで起動を控えてください。
                </p>
              )}
            {d.steps.some((s: any) => s.item === "Containerlab 起動権限") && (
              <Button
                variant="secondary"
                onClick={() => jump("clab-step-Containerlab 起動権限")}
              >
                起動権限の確認手順を見る
              </Button>
            )}
          </section>
        )}
      <dl className="clab-facts">
        <div>
          <dt>Docker</dt>
          <dd>
            {item.environment_confirmed
              ? item.latest.result.docker_server_version
              : d.docker.version || d.docker.status}{" "}
            ／ {d.daemon}
          </dd>
        </div>
        <div>
          <dt>Containerlab</dt>
          <dd>{d.containerlab.version || d.containerlab.status}</dd>
        </div>
        <div>
          <dt>CPU・メモリ</dt>
          <dd>
            {s.cpu ? s.cpu + " vCPU" : "未確認"} ／{" "}
            {s.memory_mib ? s.memory_mib + " MiB" : "未確認"}
          </dd>
        </div>
        <div>
          <dt>ディスク空き（{d.capacity_path}）</dt>
          <dd>
            {d.capacity
              ? Math.floor(d.capacity.free_bytes / 2 ** 30) + " GiB"
              : "未確認"}
          </dd>
        </div>
        <div>
          <dt>仮想化支援・KVM</dt>
          <dd>
            {kvm.every(Boolean)
              ? "仮想化支援・デバイスあり"
              : kvm.includes(false)
                ? "N9Kv の利用要件不足"
                : "未確認"}
          </dd>
        </div>
        <div>
          <dt>作業ディレクトリ</dt>
          <dd>
            {d.directory.path || "未確認"} ／ {d.directory.status}
          </dd>
        </div>
        <div>
          <dt>導入済み Image</dt>
          <dd>
            {installed
              ? installed.length +
                " 件（N9Kv " +
                installed.filter(
                  (r: any) => r.repository === "vrnetlab/cisco_n9kv",
                ).length +
                " 件）"
              : d.inventory_complete
                ? "取得済み"
                : "未確認"}
          </dd>
        </div>
      </dl>
      <p>
        診断ユーザーの /dev/kvm 読み書き　
        {s.kvm.read && s.kvm.write ? "可能" : "不可または未確認"}（参考）。N9Kv
        の KVM 利用は起動後の稼働照会で確認します。Linux
        単独の試験には不要です。
      </p>
      {d.launch_access &&
        (bootstrap || ["ROOT", "GROUP_AND_SUID"].includes(d.launch_access)) && (
          <p>
            Containerlab 起動権限（{d.login.user}）　
            {(
              {
                ROOT: "root",
                GROUP_AND_SUID: "clab_admins 所属・SUID 確認済み",
                GROUP_UNCONFIRMED: "clab_admins 所属未確認",
                SUID_UNCONFIRMED: "SUID 未確認",
              } as Record<string, string>
            )[d.launch_access] ?? "未確認"}
          </p>
        )}
      {!kvm.every(Boolean) && (
        <p>
          N9Kv を使う場合は「資源と実行環境の詳細」で仮想化支援と KVM
          デバイスを確認してください。
        </p>
      )}
      {missing && (
        <p>
          指定した Image
          に未配置または要確認の項目があります。下の照合結果を確認してください。
        </p>
      )}
      {missing && prep !== "ready" && (
        <Button variant="secondary" onClick={() => open("clab-images")}>
          Container image 管理へ
        </Button>
      )}
    </section>
  );
}

type ReadyProps = {
  server: any;
  activeProject: string;
  request: Request;
  open: (page: string) => void;
};
function ReadyActions({ server, activeProject, request, open }: ReadyProps) {
  const { items, error, warning, loading } = useLabs(request);
  const labs = items.filter(
    (v) =>
      v.backend === "containerlab" &&
      (server.allowed_projects.includes("*") ||
        server.allowed_projects.includes(v.id)),
  );
  const [project, setProject] = useState("");
  const selected =
    labs.find((v) => v.id === (project || activeProject)) ?? labs[0];
  return (
    <section aria-label="次の操作">
      <div className="lab-actions">
        <Button variant="secondary" onClick={() => open("lab-create")}>
          ラボを作成
        </Button>
        <Button variant="secondary" onClick={() => open("lab-list")}>
          ラボ一覧へ
        </Button>
        <Button variant="secondary" onClick={() => open("clab-images")}>
          Container image 管理へ
        </Button>
      </div>
      {(error || warning) && <p>{error || warning}</p>}
      {selected ? (
        <>
          <label>
            転送元のラボ
            <select
              value={selected.id}
              onChange={(e) => setProject(e.target.value)}
            >
              {labs.map((v) => (
                <option key={v.id} value={v.id}>
                  {v.name}
                </option>
              ))}
            </select>
          </label>
          {selected.pending ? (
            <p>台帳の公開状態をラボ一覧で確認してください。</p>
          ) : (
            <TransferChoice
              key={selected.id}
              project={selected.id}
              server={server}
              request={request}
            />
          )}
        </>
      ) : (
        !loading &&
        !error && (
          <p>
            利用可能なラボがありません。ラボの作成後、このサーバーで利用できる
            Project を確認してください。
          </p>
        )
      )}
    </section>
  );
}

function TransferChoice({
  project,
  server,
  request,
}: {
  project: string;
  server: any;
  request: Request;
}) {
  const [plans, setPlans] = useState<any[]>([]);
  const [id, setId] = useState("");
  const [message, setMessage] = useState("転送できる世代を確認中…");
  const [show, setShow] = useState(false);
  useEffect(() => {
    let live = true;
    Promise.all([
      request("projects/" + project + "/lab-history?limit=100"),
      request("projects/" + project + "/lab-transfer-servers"),
    ])
      .then(([history, targets]) => {
        if (!live) return;
        const choices = history.plans.filter(
          (v: any) =>
            v.status === "current" ||
            (v.status === "candidate" && v.publishable),
        );
        if (history.pending)
          setMessage("ラボ一覧で台帳の公開状態を確認してください。");
        else if (
          !targets.items.some(
            (v: any) => v.id === server.id && v.revision === server.revision,
          )
        )
          setMessage("転送先の登録版と利用権限を確認してください。");
        else if (!choices.length)
          setMessage(
            "転送できる世代が見つかりません。ラボ一覧で生成状況を確認してください。",
          );
        else {
          setPlans(choices);
          setId(choices[0].plan_id);
          setMessage("");
        }
      })
      .catch((e) => {
        if (live) setMessage(e.message);
      });
    return () => {
      live = false;
    };
  }, [project, server.id, server.revision]);
  const plan = plans.find((v) => v.plan_id === id);
  if (!plan) return <p>{message}</p>;
  return (
    <>
      <div className="lab-actions">
        <label>
          転送する世代
          <select
            value={id}
            onChange={(e) => {
              setShow(false);
              setId(e.target.value);
            }}
          >
            {plans.map((v) => (
              <option value={v.plan_id} key={v.plan_id}>
                {v.status === "current" ? "現行台帳" : "公開候補"} ／ {v.lab_id}{" "}
                ／ {v.generation_id}
              </option>
            ))}
          </select>
        </label>
        <Button
          variant="secondary"
          aria-expanded={show}
          onClick={() => setShow(!show)}
        >
          {show ? "転送設定を閉じる" : "ラボを転送"}
        </Button>
      </div>
      <p>
        「ラボを転送」で転送設定とこの世代の転送履歴を開きます。確認するまでファイルは転送されません。
      </p>
      {show && (
        <p>
          起動前確認まで進む場合は、対応する構成で「実行用フォルダーも準備する」を選びます。
        </p>
      )}
      {show && (
        <LabTransfer
          planId={plan.plan_id}
          key={JSON.stringify([
            project,
            plan.lab_id,
            plan.generation_id,
            server.id,
            server.revision,
          ])}
          project={project}
          lab={plan.lab_id}
          generation={plan.generation_id}
          request={request}
          target={server}
        />
      )}
    </>
  );
}
