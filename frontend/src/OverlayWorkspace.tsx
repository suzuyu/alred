import {
  OverlayAutomatic,
  CompleteWithoutSave,
  automaticTab,
} from "./OverlayAutomatic";
import { OverlayRecovery } from "./OverlayRecovery";
import { RollbackReview } from "./RollbackReview";
import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Checkbox,
  TextInput,
  Title,
  Tabs,
  Tab,
  TabTitleText,
} from "@patternfly/react-core";
import { DeviceCollection } from "./DeviceCollection";
import { InlineJob, OfflineResult, CliCode } from "./OfflineAnalysis";
import { OverlayOperation } from "./OverlayOperation";
import { ManagedApply } from "./ManagedApply";
import { ChangeReservation } from "./ChangeReservation";
import { OverlayWorkRelease } from "./OverlayWorkRelease";
import { AfterReview } from "./AfterReview";
import { OverlayWithdrawal } from "./OverlayWithdrawal";
import { yaml } from "./OverlayPlans";
import { openOverlayWork, workDate } from "./overlayWorkNavigation";

type Request = (path: string, body?: object) => Promise<any>;
type Job = { id: string; state: string; withdrawn?: boolean };
const last = (rows: Job[] = []) => rows[rows.length - 1];
const pending = (job?: Job) =>
  !!job && ["queued", "running", "cancel_requested"].includes(job.state);
function rollbackTab(operation: any, phases: Record<string, Job[]>) {
  if (phases.rollback?.length || phases["verify-rollback"]?.length || phases["save-rollback"]?.length)
    return true;
  if (operation?.state === "rollback_required")
    return !operation.available_actions?.includes("after");
  return ["device_state_unknown", "rolled_back", "rolled_back_and_verified", "rollback_closed", "rollback_health_failed"].includes(operation?.state);
}
const status = (job?: Job) =>
  !job
    ? "未実施"
    : pending(job)
      ? "実行中"
      : job.state === "succeeded"
        ? "処理完了"
        : "要確認";

const stepTitle = (name: string, job?: Job) => (
  <TabTitleText>
    <span className="overlay-step-name">{name}</span>
    <small className="overlay-step-status">{status(job)}</small>
  </TabTitleText>
);

export function OverlayWorkspace({
  ident,
  request,
  administrator,
  access,
  project,
  scope,
  onSelectScope,
}: {
  onSelectScope: (project: string, scope: string) => void;
  ident: string;
  request: Request;
  administrator: boolean;
  access: string;
  project: string;
  scope: string;
}) {
  const [work, setWork] = useState<any>(null),
    [operation, setOperation] = useState<any>(null);
  const [error, setError] = useState(""),
    [tick, setTick] = useState(0),
    [tab, setTab] = useState(0);
  const [busy, setBusy] = useState(false),
    [preview, setPreview] = useState<any>(null);
  const [failPassword, setFailPassword] = useState("");
  const [resumePassword, setResumePassword] = useState("");
  const [ack, setAck] = useState(false),
    [reason, setReason] = useState("");
  const [reservations, setReservations] = useState(false),
    [accepted, setAccepted] = useState<Job | null>(null);
  const [retryBefore, setRetryBefore] = useState(false);
  const [automatic, setAutomatic] = useState<any>(null);
  const autoStage = useRef("");
  const autoRunning = pending(automatic?.job);
  const restored = useRef(false);
  const refresh = () => setTick((t) => t + 1);
  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      try {
        const w = await request(`jobs/${ident}/overlay-workspace`);
        if (w.id !== ident) {
          if (live) openOverlayWork(w.id);
          return;
        }
        const plan = last(w.plans.filter((p: Job) => !p.withdrawn));
        const op = await request(
          `jobs/${plan?.state === "succeeded" ? plan.id : ident}/overlay-operation`,
        ).catch((e) => {
          if (live) setError((e as Error).message);
          return null;
        });
        if (!live) return;
        setWork(w);
        setOperation(op);
        if (!restored.current) {
          restored.current = true;
          const state = op?.state;
          setTab(
            rollbackTab(op, w.phases)
              ? 5
              : ["completed", "after_completed"].includes(state) ||
                  w.phases.save?.length
                ? 4
                : state === "apply_completed" || w.phases.after?.length
                  ? 3
                  : ["approved", "apply_running"].includes(state) ||
                      w.phases.apply?.length
                    ? 2
                    : w.plans.length || last(w.before)?.state === "succeeded"
                      ? 1
                      : 0,
          );
        }
        if (op) setError("");
        const jobs = [
          ...w.before,
          ...w.plans,
          ...Object.values(w.phases).flat(),
        ] as Job[];
        if (accepted && jobs.some((j) => j.id === accepted.id))
          setAccepted(null);
        if (
          jobs.some(pending) ||
          (accepted && !jobs.some((j) => j.id === accepted.id))
        )
          timer = setTimeout(load, 2000);
      } catch (e) {
        if (live) {
          setError((e as Error).message);
          setOperation(null);
          setWork(null);
        }
      }
    }
    void load();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [ident, tick, accepted?.id]);
  const before = last(work?.before),
    plan = last(work?.plans?.filter((p: Job) => !p.withdrawn));
  useEffect(() => {
    setPreview(null);
    setAck(false);
    setReason("");
  }, [before?.id, work?.before_refresh_required]);
  useEffect(() => {
    setRetryBefore(false);
  }, [ident, before?.id]);
  useEffect(() => {
    setResumePassword("");
  }, [ident, project, scope]);
  const phase = (action: string) => last(work?.phases?.[action]);
  const resumeRollback =
    automatic?.progress?.plan_job === ident &&
    automatic?.save_on_success === false &&
    ["paused", "review_required", "failed"].includes(automatic?.progress?.state) &&
    operation?.state === "rollback_required" &&
    !phase("rollback") &&
    phase("apply")?.state === "succeeded" &&
    phase("after")?.state === "succeeded";
  const resumeVerification = phase("rollback")?.state === "succeeded" &&
    (operation?.available_actions?.includes("verify-rollback") || operation?.state === "rolled_back_and_verified");
  const resumeAfter = work?.manual_after_resumable && operation?.state === "rollback_required";
  const resumeAction = resumeAfter ? "After の正常性確認" : resumeRollback ? "切り戻し" : "復元確認";
  const matching = work?.project_id === project && work?.scope_id === scope;
  const locked =
    !!work?.preparation && (!work?.own_work || !work?.reservation_active);
  const running =
    autoRunning ||
    [
      before,
      plan,
      accepted,
      ...Object.values(work?.phases || {}).map((v) => last(v as Job[])),
    ].some((j) => pending(j || undefined));
  const beforeRetryBlocked = !work?.preparation
    ? "この計画は準備計画に紐付いていません。新しい Before を収集して計画を作成してください。"
    : Object.values(work.phases).some((v: any) => v.length)
      ? "投入・確認工程の実行記録があります。Before は変更せず、After または復旧後確認を利用してください。"
      : running
        ? "この作業の処理が実行中です。完了または中断処理の終了を待ち、作業状態を更新してください。"
        : [before, ...work.plans].some(
              (j: Job | undefined) => j?.state === "unknown",
            )
          ? "実行結果が不明な処理があります。実行履歴で状態を確認してから再実行してください。"
          : !matching
            ? "この作業の対象範囲を選択してから Before を再実行してください。"
            : locked
              ? "作業担当者の変更排他が必要です。変更排他の取得・返却と、作業の再開を確認してください。"
              : "";
  const needsPlanReset =
    !!plan && !["failed", "cancelled"].includes(plan.state);
  const currentPlan = plan?.state === "succeeded" ? plan.id : "";
  const receive = (id: string) => {
    setRetryBefore(false);
    setAccepted({ id, state: "queued" });
    refresh();
  };
  async function replan(execute = false) {
    setBusy(true);
    setError("");
    try {
      const base = `projects/${work.project_id}/overlay-plan`;
      if (execute) {
        const job = await request(base + "-jobs", {
          scope_id: work.scope_id,
          confirmation: preview.confirmation,
          request_key: preview.request_key,
        });
        setPreview(null);
        receive(job.id);
      } else {
        const handoff = await request(
          `projects/${work.project_id}/overlay-preparations/${ident}?scope_id=${encodeURIComponent(work.scope_id)}`,
        );
        const candidates = await request(
          `projects/${work.project_id}/health-before-candidates?scope_id=${encodeURIComponent(work.scope_id)}`,
        );
        const source = candidates.items.find((c: any) => c.id === before?.id);
        if (!source)
          throw Error(
            "この作業の before を参照できません。収集結果・権限・保持状態を確認してください。",
          );
        const document = {
          ...handoff.change_set,
          metadata: {
            ...handoff.change_set.metadata,
            change_id: source.change_id,
          },
        };
        const value = await request(base + "-preview", {
          scope_id: work.scope_id,
          preparation_job: ident,
          allocation_id: handoff.allocation_id,
          before_job: before.id,
          reference_mode: "before",
          device_groups: [],
          change_set: yaml(document),
          acknowledge_before_fail: ack,
          before_fail_reason: ack ? reason : "",
          before_fail_password: ack ? failPassword : "",
        });
        setPreview({ ...value, request_key: crypto.randomUUID() });
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const jobResult = (job?: Job) =>
    job && (
      <InlineJob
        key={job.id}
        ident={job.id}
        request={request}
        onFinished={refresh}
      />
    );
  const action = (name: string) => (
    <>
      {jobResult(phase(name))}
      {operation?.available_actions?.includes(name) &&
        currentPlan &&
        !running &&
        !locked &&
        matching && (
          <ManagedApply
            key={`${currentPlan}-${operation.state}-${name}`}
            ident={currentPlan}
            action={name}
            view={operation}
            request={request}
            accepted={receive}
          />
        )}
      {!operation?.available_actions?.includes(name) && !phase(name) && (
        <p>前工程・承認・権限などの実行条件が整うと操作できます。</p>
      )}
    </>
  );
  return (
    <Card>
      <CardBody>
        <Title headingLevel="h1">Overlay 作業</Title>
        {error && <Alert isInline variant="danger" title={error} />}
        <details>
          <summary>計画の取り下げ・割当予約の解放</summary>
          <OverlayWithdrawal
            ident={ident}
            request={request}
            onChanged={refresh}
          />
        </details>
        {!work && (
          <Button variant="secondary" onClick={refresh}>
            作業状態を再取得
          </Button>
        )}
        {operation?.maintenance_notice && <Alert isInline variant="warning" title={operation.maintenance_notice} />}
        {operation?.blocked_reason && (
          <Alert
            isInline
            variant={operation.approval_valid ? "info" : "warning"}
            title={operation.blocked_reason}
          />
        )}
        {work && (
          <>
            <p>
              Project：{work.project_name} ／ Fabric：{work.scope_name} ／
              設定対象：{work.targets.join("、")}
            </p>
            <p>
              作業 ID：{ident} ／ Operation：{operation?.state || "確認中"} ／
              変更排他：
              {work.reservation_active
                ? "保持中"
                : work.work_started_at
                  ? "返却済み／未保持"
                  : "未保持"}
            </p>
            {work.work_started_at && (
              <p>作業開始（JST+9）：{workDate(work.work_started_at)}</p>
            )}
            {operation?.approval && (
              <p>
                承認期限（JST+9）：{workDate(operation.approval.expires_at)}
              </p>
            )}
            <Button variant="secondary" onClick={refresh} isDisabled={busy}>
              作業状態を更新
            </Button>{" "}
            <Button
              variant="secondary"
              onClick={() => setReservations(true)}
              isDisabled={!matching}
            >
              変更排他の取得・返却
            </Button>
            {matching && !work.preparation && !work.reservation_active &&
              (resumeAfter || (work.automatic_supported && (resumeRollback || resumeVerification))) && (
              <Alert isInline variant="info" title={resumeAfter ? "元の変更予約で After を再収集" : resumeRollback ? "切り戻し待ちの作業を再開" : "切り戻し後の復元確認を再開"}>
                {resumeAfter && <p>本人確認後、「4. 正常性確認（After）」から再収集できます。</p>}
                <label htmlFor="restoration-resume-password">作業担当者のログインパスワード</label>
                <TextInput id="restoration-resume-password" type="password"
                  autoComplete="current-password" value={resumePassword}
                  onChange={(_, value) => setResumePassword(value)} />
                <Button variant="secondary" isDisabled={busy || running || !resumePassword}
                  onClick={async () => {
                    setBusy(true);
                    setError("");
                    try {
                      await request(`jobs/${ident}/${resumeAfter ? "overlay-resume-after" : "overlay-resume-restoration"}`, {
                        current_password: resumePassword,
                        reason: `${resumeAction}を同じ作業予約で再開`,
                      });
                      refresh();
                    } catch (e) {
                      setError((e as Error).message);
                    } finally {
                      setResumePassword("");
                      setBusy(false);
                    }
                  }}>{resumeAfter ? "本人確認して元の変更予約を引き継ぐ" : `本人確認して${resumeAction}を再開`}</Button>
              </Alert>
            )}
            {!matching && (
              <Alert
                isInline
                variant="warning"
                title="ヘッダーでこの作業と同じ Project・Fabric を選択してください。表示する計画の対象は変わりません。"
              />
            )}
            {matching && work.own_work && work.reservation_active && (
              <OverlayWorkRelease
                ident={ident}
                request={request}
                onChanged={refresh}
              />
            )}
            {!matching && (
              <Button
                variant="secondary"
                onClick={() => onSelectScope(work.project_id, work.scope_id)}
              >
                この作業の対象範囲を選択
              </Button>
            )}
            {work.work_started_at && !work.reservation_active && (
              <Alert
                isInline
                variant={
                  ["completed", "rollback_closed"].includes(
                    operation?.state || "",
                  )
                    ? "success"
                    : "warning"
                }
                title={
                  operation?.state === "rollback_closed"
                    ? "切り戻し作業の終了・排他返却を記録済みです。正常性の結果は下の切り戻し対応で確認してください。"
                    : operation?.state === "completed"
                      ? "作業完了・排他返却を記録済みです。設定保存の実施有無は終了証跡で確認してください。"
                      : "この作業の排他は保持されていません。未完了の工程がある場合は状態・復旧方法を確認してください。"
                }
              />
            )}
            {matching &&
              work.preparation &&
              work.own_work &&
              work.work_started_at &&
              !work.reservation_active &&
              !Object.values(work.phases).some((rows: any) => rows.length) &&
              !["completed", "rollback_closed", "cancelled"].includes(
                operation?.state || "",
              ) && (
                <Alert
                  isInline
                  variant="info"
                  title="取得した変更予約をこの作業へ引き継いでください"
                >
                  同じ Fabric
                  の変更予約を取得した後、下のボタンで作業を再開してください。
                  再開後は新しい Before
                  を収集して再計画します。この操作だけでは機器へ接続しません。
                  <Button
                    variant="secondary"
                    isDisabled={
                      busy ||
                      running ||
                      [before, ...work.plans].some(
                        (job: Job | undefined) => job?.state === "unknown",
                      )
                    }
                    onClick={async () => {
                      setBusy(true);
                      setError("");
                      try {
                        await request(`jobs/${ident}/overlay-start-work`, {});
                        setTab(0);
                        setRetryBefore(true);
                        setPreview(null);
                        refresh();
                      } catch (e) {
                        setError((e as Error).message);
                      } finally {
                        setBusy(false);
                      }
                    }}
                  >
                    取得済みの変更予約で作業を再開
                  </Button>
                </Alert>
              )}
            {locked && !work.work_started_at && (
              <Alert
                isInline
                variant="warning"
                title="作業担当者の変更排他が必要です。変更排他を取得し、保持中の作業を再開してください。"
              />
            )}
            {matching && !work.work_started_at && locked && (
              <OverlayOperation
                ident={ident}
                request={request}
                onChanged={refresh}
              />
            )}
            {matching &&
              work.work_started_at &&
              work.preparation &&
              work.reservation_active &&
              access === "none" && (
                <Alert
                  isInline
                  variant="info"
                  title="このログインでは機器アクセスをまだ再開していません"
                >
                  保持中の変更予約をこのログインへ引き継ぎます。この操作だけでは収集・設定投入は実行しません。
                  <Button
                    variant="secondary"
                    isDisabled={busy || running || !work.own_work}
                    onClick={async () => {
                      setBusy(true);
                      setError("");
                      try {
                        await request(`jobs/${ident}/overlay-start-work`, {});
                        refresh();
                      } catch (e) {
                        setError((e as Error).message);
                      } finally {
                        setBusy(false);
                      }
                    }}
                  >
                    この作業の機器アクセスを再開
                  </Button>
                </Alert>
              )}
            {accepted && (
              <Alert
                isInline
                variant="info"
                title={`実行を受け付けました：${accepted.id}。状態を確認しています。再送しないでください。`}
              />
            )}
            <p className="muted">
              「処理完了」は正常性の合格を意味しません。各工程の判定・根拠を確認してください。
            </p>
            {(work.preparation || work.automatic_supported) && (
              <OverlayAutomatic
                key={ident}
                ident={ident}
                request={request}
                onChanged={refresh}
                revision={tick}
                canStart={
                  !!(operation?.approval_valid || operation?.can_verify) &&
                  !operation?.maintenance_notice &&
                  matching &&
                  !locked &&
                  !running &&
                  !["completed", "rollback_closed"].includes(operation?.state)
                }
                onStatus={(value) => {
                  setAutomatic(value);
                  const stage = `${value?.job.id}:${value?.progress.stage}:${value?.progress.state}`;
                  if (stage !== autoStage.current && value) {
                    autoStage.current = stage;
                    // A previous automatic run can arrive after a manual rollback.
                    if (!pending(value.job) && rollbackTab(operation, work.phases)) return;
                    setTab(
                      automaticTab(
                        value.progress.stage,
                        value.progress.state === "paused" &&
                          value.progress.code !== "WEBUI_OVERLAY_AUTO_PAUSED",
                      ),
                    );
                  }
                }}
                onReview={setTab}
              />
            )}
            <Tabs
              className="overlay-work-steps"
              mountOnEnter
              unmountOnExit
              activeKey={tab}
              onSelect={(_, key) => {
                restored.current = true;
                setTab(Number(key));
                setPreview(null);
              }}
              aria-label="Overlay 作業の工程"
            >
              <Tab
                eventKey={0}
                title={stepTitle("1. 正常性確認（Before）", before)}
              >
                <p>
                  設定対象と必要な観測対象を確認し、作業開始後の before
                  を収集します。
                </p>
                {before && (
                  <section aria-label="Before の再実行">
                    <Button
                      variant="primary"
                      isDisabled={!!beforeRetryBlocked}
                      aria-expanded={retryBefore}
                      aria-controls="overlay-before-retry"
                      onClick={() => setRetryBefore(true)}
                    >
                      同じ作業で Before を再取得
                    </Button>
                    {retryBefore && (
                      <Button
                        variant="link"
                        onClick={() => setRetryBefore(false)}
                      >
                        再実行の入力を閉じる
                      </Button>
                    )}
                    <p>
                      取得済みの結果は履歴に残し、新しい Before
                      を収集します。対象と接続設定を確認してから実行してください。
                    </p>
                    {beforeRetryBlocked && (
                      <Alert
                        isInline
                        variant="warning"
                        title={beforeRetryBlocked}
                      />
                    )}
                  </section>
                )}
                {work.before_refresh_required && (
                  <Alert
                    isInline
                    variant="info"
                    title="新しい Before を収集してください。旧結果は履歴として保持しています。"
                  />
                )}
                {!beforeRetryBlocked && (!before || retryBefore) && (
                  <div id="overlay-before-retry">
                    {needsPlanReset ? (
                      <OverlayWithdrawal
                        ident={ident}
                        request={request}
                        restartBefore
                        onChanged={() => {
                          setPreview(null);
                          refresh();
                        }}
                      />
                    ) : (
                      <DeviceCollection
                        key={ident + (before?.id || "")}
                        projectId={work.project_id}
                        scopeId={work.scope_id}
                        request={request}
                        administrator={administrator}
                        access={access}
                        overlayBefore
                        overlayWork={ident}
                        initialTargets={work.targets}
                        onAccepted={receive}
                        hideResult
                      />
                    )}
                  </div>
                )}
                {jobResult(before)}
                {work.before.length > 1 && (
                  <details>
                    <summary>過去の Before 収集結果</summary>
                    {work.before.slice(0, -1).map((j: Job) => (
                      <details key={j.id}>
                        <summary>
                          {j.id}（{j.state}）
                        </summary>
                        {jobResult(j)}
                      </details>
                    ))}
                  </details>
                )}
                {before?.state === "succeeded" &&
                  !work.before_refresh_required && (
                    <Button onClick={() => setTab(1)}>
                      重複確認・投入内容確認へ
                    </Button>
                  )}
              </Tab>
              <Tab
                eventKey={1}
                title={stepTitle("2. 重複確認・投入内容確認", plan)}
              >
                {work.preparation &&
                  (!plan || ["failed", "cancelled"].includes(plan.state)) && (
                    <>
                      <p>
                        新しい before から競合・Capability・投入／切り戻し
                        Config を再検証します。承認済みの入力や Config
                        が変わった場合は再承認が必要です。
                      </p>
                      <label>
                        ログインパスワード（FAIL 受入の本人確認）
                        <TextInput
                          type="password"
                          autoComplete="current-password"
                          aria-label="FAIL 受入のログインパスワード"
                          value={failPassword}
                          onChange={(_, value) => {
                            setFailPassword(value);
                            setPreview(null);
                          }}
                        />
                      </label>
                      <Checkbox
                        id="workspace-ack-fail"
                        label="Before の FAIL の根拠を確認し、理由を記録して計画に利用する"
                        isChecked={ack}
                        onChange={(_, value) => {
                          setAck(value);
                          setPreview(null);
                        }}
                      />
                      {ack && (
                        <TextInput
                          aria-label="FAIL before の利用理由"
                          value={reason}
                          onChange={(_, value) => {
                            setReason(value);
                            setPreview(null);
                          }}
                        />
                      )}
                      <Button
                        isDisabled={
                          busy ||
                          running ||
                          !matching ||
                          locked ||
                          before?.state !== "succeeded" ||
                          work.before_refresh_required ||
                          (ack && !reason.trim())
                        }
                        onClick={() => void replan()}
                      >
                        作業前チェックの入力を確認
                      </Button>
                      {preview && (
                        <>
                          <CliCode code={preview.cli} label="再計画の CLI" />
                          <Button
                            isDisabled={busy || running || locked || !matching}
                            onClick={() => void replan(true)}
                          >
                            重複確認・再計画を実行
                          </Button>
                        </>
                      )}
                    </>
                  )}
                {plan && (
                  <InlineJob
                    ident={plan.id}
                    request={request}
                    showResult={false}
                    onFinished={refresh}
                  />
                )}
                {currentPlan && (
                  <>
                    <OfflineResult
                      ident={currentPlan}
                      request={request}
                      hideOperations
                    />
                    <div className="overlay-work-review">
                      <OverlayOperation
                        ident={currentPlan}
                        request={request}
                        embedded
                        workReview
                        blocked={
                          !matching
                            ? "この作業の Project・Fabric をヘッダーで選択してください。"
                            : locked
                              ? "変更予約を取得し、この作業を再開してください。"
                              : running
                                ? "関連処理の完了を待ってください。"
                                : ""
                        }
                        onChanged={refresh}
                      />
                    </div>
                    <Button
                      onClick={() => setTab(2)}
                      isDisabled={
                        !operation?.available_actions?.includes("apply")
                      }
                    >
                      設定投入へ
                    </Button>
                  </>
                )}
              </Tab>
              <Tab
                eventKey={2}
                title={stepTitle("3. 設定投入", phase("apply"))}
              >
                {action("apply")}
                <Button variant="link" onClick={() => setTab(3)}>
                  正常性確認（After）へ
                </Button>
              </Tab>
              <Tab
                eventKey={3}
                title={stepTitle("4. 正常性確認（After）", phase("after"))}
              >
                {phase("after") && (
                  <>
                    <h3>After を再実行</h3>
                    <p>
                      再実行は正常性確認だけを行います。設定を再投入せず、新しい結果で保存可否を判定します。
                    </p>
                  </>
                )}
                {action("after")}
                {(work.phases.after?.length || 0) > 1 && (
                  <details>
                    <summary>過去の After 収集結果</summary>
                    {work.phases.after.slice(0, -1).map((j: Job) => (
                      <details key={j.id}>
                        <summary>
                          {j.id}（{j.state}）
                        </summary>
                        {jobResult(j)}
                      </details>
                    ))}
                  </details>
                )}
                <Button variant="link" onClick={() => setTab(4)}>
                  差分確認・設定保存・完了へ
                </Button>
              </Tab>
              <Tab
                eventKey={4}
                title={stepTitle("5. 差分確認・設定保存・完了", phase("save"))}
              >
                <p>
                  After の
                  Checklist・根拠・ログ比較を確認してください。設定保存と排他返却はそれぞれ明示操作です。
                </p>
                {currentPlan &&
                  !running &&
                  (operation?.has_after_result ||
                    phase("after")?.state === "succeeded" ||
                    ["after_completed", "completed"].includes(
                      operation?.state,
                    ) ||
                    (operation?.state === "rollback_required" &&
                      operation?.available_actions?.includes("after"))) && (
                    <AfterReview
                      key={`${currentPlan}-${phase("after")?.id}`}
                      ident={currentPlan}
                      request={request}
                      onChanged={refresh}
                    />
                  )}
                {jobResult(phase("after"))}
                {action("save")}
                {currentPlan &&
                  !running &&
                  ["after_completed", "rollback_required"].includes(
                    operation?.state,
                  ) && (
                    <CompleteWithoutSave
                      ident={currentPlan}
                      request={request}
                      onChanged={refresh}
                    />
                  )}
                {operation?.state === "completed" && (
                  <Alert
                    isInline
                    variant="success"
                    title="作業が完了しました。設定保存の実施有無と変更排他を確認してください。"
                  />
                )}
                <Button
                  variant="secondary"
                  isDisabled={!matching || running}
                  onClick={() => setReservations(true)}
                >
                  完了確認・変更排他を返却
                </Button>
              </Tab>
              <Tab
                eventKey={5}
                title={<TabTitleText>切り戻し対応</TabTitleText>}
              >
                <Alert
                  isInline
                  variant="warning"
                  title="失敗・応答不明時は状態を確認してください。自動再投入・自動 rollback は行いません。"
                />
                {currentPlan && (
                  <div className="overlay-work-review">
                    <OverlayOperation
                      ident={currentPlan}
                      request={request}
                      embedded
                      blocked={
                        autoRunning
                          ? "自動実行中です。中断後に工程を確認してください。"
                          : ""
                      }
                      onChanged={refresh}
                    />
                  </div>
                )}
                <p>
                  {!phase("apply")
                    ? "投入工程は未実施です。設定を戻す必要はありません。未投入の作業中止・計画の取り下げを使用してください。"
                    : [
                          "rolled_back",
                          "rollback_health_failed",
                          "rolled_back_and_verified",
                          "rollback_closed",
                        ].includes(operation?.state || "")
                      ? "切り戻し投入は実施済みです。再投入せず、切り戻し後確認・比較・作業終了へ進んでください。"
                      : "投入結果と現在の設定を確認して切り戻します。固定 Before と After、実際の running-config が一致する機器は NO_CHANGE として送信を省略します。結果不明・設定の変化があれば停止します。"}
                </p>
                {action("rollback")}
                {currentPlan &&
                  !running &&
                  operation?.state === "completed" && (
                    <OverlayRecovery
                      ident={currentPlan}
                      request={request}
                      onChanged={refresh}
                    />
                  )}
                {action("verify-rollback")}
                {currentPlan &&
                  !running &&
                  [
                    "rollback_health_failed",
                    "rolled_back_and_verified",
                    "rollback_closed",
                    "completed",
                  ].includes(operation?.state || "") && (
                    <RollbackReview
                      allowClose={matching}
                      key={`${currentPlan}-${phase("verify-rollback")?.id}-${phase("save-rollback")?.state}`}
                      ident={currentPlan}
                      request={request}
                      onChanged={refresh}
                      saveAction={action("save-rollback")}
                    />
                  )}
              </Tab>
            </Tabs>
            {reservations && (
              <ChangeReservation
                project={work.project_id}
                scope={work.scope_id}
                request={request}
                manage={request}
                onClose={() => setReservations(false)}
                onChanged={refresh}
              />
            )}
          </>
        )}
      </CardBody>
    </Card>
  );
}
