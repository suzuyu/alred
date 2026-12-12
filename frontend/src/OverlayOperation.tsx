import { ApprovalRequest } from "./ApprovalRequest";
import { openOverlayWork, workDate } from "./overlayWorkNavigation";
import { ChangeReservation } from "./ChangeReservation";
import { OverlayWithdrawal } from "./OverlayWithdrawal";
import { CliCode, InlineJob } from "./OfflineAnalysis";
import { ManagedApply } from "./ManagedApply";
import React, { useEffect, useState } from "react";
import {
  Alert,
  Checkbox,
  Button,
  Form,
  FormGroup,
  TextInput,
  Title,
} from "@patternfly/react-core";

export function OverlayOperation({
  ident,
  request,
  embedded = false,
  onChanged,
  workReview = false,
  blocked = "",
}: {
  workReview?: boolean;
  blocked?: string;
  embedded?: boolean;
  onChanged?: () => void;
  ident: string;
  request: (path: string, body?: object) => Promise<any>;
}) {
  const [confirmed, setConfirmed] = useState(false);
  const [requestNotice, setRequestNotice] = useState("");
  const [approvalOpen, setApprovalOpen] = useState(false);
  useEffect(() => setApprovalOpen(false), [ident]);
  useEffect(() => setRequestNotice(""), [ident]);
  const [acknowledgeUnverified, setAcknowledgeUnverified] = useState(false);
  const [reservationOpen, setReservationOpen] = useState(false);
  const [withdrawalOpen, setWithdrawalOpen] = useState(false);
  useEffect(() => setWithdrawalOpen(false), [ident]);
  useEffect(() => setReservationOpen(false), [ident]);
  const [view, setView] = useState<any>(null),
    [error, setError] = useState("");
  const [expiry, setExpiry] = useState("");
  const [phrase, setPhrase] = useState("");
  useEffect(() => setExpiry(""), [ident]);
  const [password, setPassword] = useState(""),
    [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false),
    [tick, setTick] = useState(0);
  const [executionJob, setExecutionJob] = useState("");
  const [executionDone, setExecutionDone] = useState(false);
  useEffect(() => setExecutionJob(""), [ident]);
  useEffect(() => {
    let active = true;
    setView(null);
    setConfirmed(false);
    setAcknowledgeUnverified(false);
    setError("");
    setPassword("");
    setPhrase("");
    const deadline = expiry ? new Date(`${expiry}+09:00`) : null;
    if (deadline && !Number.isFinite(deadline.getTime())) return;
    void request(
      `jobs/${ident}/overlay-operation${deadline ? `?approval_expires_at=${encodeURIComponent(deadline.toISOString())}` : ""}`,
    )
      .then((v) => {
        if (active) {
          setView(v);
          if (!expiry && v.proposed_expiry)
            setExpiry(
              new Date(new Date(v.proposed_expiry).getTime() + 9 * 3600000)
                .toISOString()
                .slice(0, 16),
            );
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [ident, expiry, tick]);
  const expiryFields = (
    <FormGroup label="承認期限（JST+9）" fieldId={`approval-expiry-${ident}`}>
      <div className="approval-expiry-presets">
        {[1, 7].map((days) => (
          <Button
            key={days}
            variant="secondary"
            isDisabled={
              busy ||
              !!blocked ||
              days > (view?.approval_lifetime?.max_days ?? 30)
            }
            onClick={() =>
              setExpiry(
                new Date(
                  new Date(view.approval_now).getTime() +
                    days * 86400000 +
                    9 * 3600000,
                )
                  .toISOString()
                  .slice(0, 16),
              )
            }
          >
            {days === 1 ? "1 日後" : "1 週間後"}
          </Button>
        ))}
      </div>
      <TextInput
        id={`approval-expiry-${ident}`}
        aria-label="承認期限（JST+9）"
        type="datetime-local"
        value={expiry}
        onChange={(_, v) => setExpiry(v)}
        isDisabled={busy || !!blocked}
      />
      <p>
        既定 {view?.approval_lifetime?.default_days ?? 7} 日・最大{" "}
        {view?.approval_lifetime?.max_days ?? 30}{" "}
        日。新規投入開始時点で有効期限を確認します。
      </p>
    </FormGroup>
  );
  return (
    <section
      aria-label={
        workReview ? "作業前チェック・追加確認" : "Overlay の承認と実行状態"
      }
      className="account-action-boundary"
    >
      <Title headingLevel="h2">
        {workReview ? "作業前チェック・追加確認" : "承認と実行状態"}
      </Title>
      {blocked && <Alert isInline variant="warning" title={blocked} />}
      {requestNotice && (
        <Alert isInline variant="success" title={requestNotice} />
      )}
      {!workReview &&
        view &&
        !approvalOpen &&
        view.can_request_approval &&
        !view.approval_valid &&
        ["PLANNED", "planned", "plan_ready"].includes(view.state) && (
          <ApprovalRequest
            ident={ident}
            request={request}
            onChanged={(message) => {
              setApprovalOpen(false);
              setRequestNotice(message);
              setTick((t) => t + 1);
              onChanged?.();
            }}
          />
        )}
      {!workReview &&
        view &&
        !view.approval_valid &&
        !view.approval &&
        !view.linked_execution &&
        ["PLANNED", "planned", "plan_ready"].includes(view.state) &&
        view.approval_request?.state === "requested" && (
          <Alert isInline variant="info" title="承認待ち">
            申請は完了しています。承認担当者は「計画・承認 →
            承認待ち」から確認してください。
          </Alert>
        )}
      {!workReview &&
        view &&
        !view.approval_valid &&
        (view.can_approve ||
          view.can_rework_request ||
          view.can_reconcile ||
          view.warning_acceptance) && (
          <Button
            variant="secondary"
            isDisabled={busy}
            aria-expanded={approvalOpen}
            onClick={() => {
              setApprovalOpen((v) => !v);
              setPassword("");
              setReason("");
              setPhrase("");
              setAcknowledgeUnverified(false);
            }}
          >
            {approvalOpen
              ? "承認の入力を閉じる"
              : !view.can_approve && view.can_rework_request
                ? "申請内容・差し戻しを確認する"
                : view.is_plan_creator
                  ? "自分で承認する"
                  : "承認内容を確認する"}
          </Button>
        )}
      {!workReview &&
        approvalOpen &&
        view?.can_rework_request &&
        view.approval_request?.state === "requested" && (
          <ApprovalRequest
            ident={ident}
            request={request}
            mode="rework"
            onChanged={(message) => {
              setApprovalOpen(false);
              setRequestNotice(message);
              setTick((t) => t + 1);
              onChanged?.();
            }}
          />
        )}
      <p>
        承認は計画内容への明示確認です。この操作だけでは機器へ接続しません。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {!workReview && (
        <Button variant="link" onClick={() => setWithdrawalOpen((v) => !v)}>
          計画の取り下げ・予約解放
        </Button>
      )}
      {withdrawalOpen && (
        <OverlayWithdrawal
          ident={ident}
          request={request}
          onChanged={() => {
            setTick((t) => t + 1);
            onChanged?.();
          }}
        />
      )}
      {view && (
        <>
          <p>
            Change ID：{view.change_id} ／ Operation 状態：{view.state}
          </p>
          {view.linked_execution && (
            <Alert
              isInline
              variant="info"
              title="準備計画から開始した作業は終了済みです"
            >
              実行 Change ID：{view.linked_execution.change_id} ／ 作業状態：
              {view.linked_execution.state}
              <Button variant="link" onClick={() => openOverlayWork(ident)}>
                終了した作業の結果・ログを見る
              </Button>
            </Alert>
          )}
          {view.preparation_only && !view.linked_execution && (
            <Alert
              isInline
              variant="info"
              title="計画済み（PLANNED）・作業前チェック待ち"
            >
              保存済みデータをもとに計画を承認できます。承認後は「作業・実績」から作業を開始し、
              専用の作業ページで Before を新規収集して再計画します。
              入力・対象・投入／切り戻し Config が一致すれば再承認は不要です。
            </Alert>
          )}
          {view.verification_reason && (
            <Alert
              isInline
              variant="warning"
              title={view.verification_reason}
            />
          )}
          {!embedded && view.can_start_work && (
            <>
              <p>
                作業対象 Fabric：{view.scope_name || view.scope_id}
                。ヘッダーの選択にかかわらず、この計画の範囲で変更予約を取得してください。
              </p>
              <Button
                variant="secondary"
                isDisabled={busy || !!blocked}
                onClick={() => setReservationOpen(true)}
              >
                対象 Fabric の変更予約
              </Button>
              <Button
                variant="secondary"
                isDisabled={busy || !!blocked}
                onClick={async () => {
                  setBusy(true);
                  setError("");
                  try {
                    await request(`jobs/${ident}/overlay-start-work`, {});
                    setError("");
                    setTick((t) => t + 1);
                    if (!embedded) openOverlayWork(ident);
                    onChanged?.();
                  } catch (e) {
                    setError((e as Error).message);
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                {view.work_started_at
                  ? "保持中の作業を再開"
                  : "作業を開始して排他を保持"}
              </Button>
            </>
          )}
          {!embedded && reservationOpen && view.can_start_work && (
            <ChangeReservation
              project={view.project_id}
              scope={view.scope_id}
              request={request}
              manage={request}
              onClose={() => setReservationOpen(false)}
              onChanged={() => {
                setError("");
                setTick((t) => t + 1);
                onChanged?.();
              }}
            />
          )}
          {view.work_started_at && (
            <p>
              作業開始（JST+9）：{workDate(view.work_started_at)}
              。完了または未投入での取消後、ヘッダーの変更予約から排他を返却してください。
            </p>
          )}
          {!embedded && (view.work_started_at || !view.preparation_only) && (
            <Button variant="secondary" onClick={() => openOverlayWork(ident)}>
              作業ページを開く
            </Button>
          )}
          {view.can_verify && (
            <Button
              isDisabled={busy || !!blocked}
              onClick={async () => {
                setBusy(true);
                setError("");
                try {
                  await request(`jobs/${ident}/overlay-preparation-verify`, {
                    confirmation: view.verification_confirmation,
                  });
                  setTick((t) => t + 1);
                  onChanged?.();
                } catch (e) {
                  setError((e as Error).message);
                } finally {
                  setBusy(false);
                }
              }}
            >
              作業前チェック・事前承認を引き継ぐ
            </Button>
          )}
          {view.before_fail_ack && (
            <Alert
              isInline
              variant="warning"
              title="FAIL before を明示確認して作成した計画です"
            >
              理由：{view.before_fail_ack.reason} ／ 確認者：
              {view.before_fail_ack.actor}
              。投入・保存の正常性確認は免除されません。
            </Alert>
          )}
          {view.maintenance_notice && <Alert isInline variant="warning" title={view.maintenance_notice} />}
          {view.blocked_reason && !view.warning_acceptance && (
            <Alert
              isInline
              variant={view.approval_valid ? "info" : "warning"}
              title={view.blocked_reason}
            />
          )}
          {!view.can_approve &&
            !view.approval_valid &&
            !view.warning_acceptance &&
            view.blocked_reason && (
              <p>
                承認権限は IAM と管理 → 基本ロール →「Overlay
                計画の承認」で確認してください。権限のある担当者へ承認を依頼できます。
              </p>
            )}
          {view.approval && (
            <p>
              承認 ID：{view.approval.approval_id} ／ 期限：
              {workDate(view.approval.expires_at)}（JST+9）
            </p>
          )}
          {view.summary && (
            <>
              <p>
                設定対象：{view.targets.join("、")} ／
                保存方針：{view.summary.constraints?.save_on_success === false ? "設定保存を禁止" : "正常性確認に成功した後だけ保存を許可"} ／ 切り戻し：手動
              </p>
              <details>
                <summary>承認する plan と根拠の hash</summary>
                <dl>
                  {Object.entries(view.summary.artifacts).map(
                    ([name, hash]) => (
                      <React.Fragment key={name}>
                        <dt>{name}</dt>
                        <dd>
                          <code>{String(hash)}</code>
                        </dd>
                      </React.Fragment>
                    ),
                  )}
                </dl>
              </details>
            </>
          )}
          {(workReview || approvalOpen) &&
            view?.can_approve &&
            !view?.can_verify &&
            !view?.approval &&
            !view?.can_reconcile &&
            !view?.warning_acceptance &&
            (workReview ? (
              <details>
                <summary>
                  再承認の期限：{workDate(view.proposed_expiry)}（JST+9）
                </summary>
                <p>
                  新しい計画承認が必要です。期限を変更する場合だけ指定してください。
                </p>
                {expiryFields}
              </details>
            ) : (
              expiryFields
            ))}
          {(workReview || approvalOpen) &&
            ((view.can_approve && !view.can_verify) ||
              view.can_reconcile ||
              view.warning_acceptance) && (
              <Form
                onSubmit={async (e) => {
                  e.preventDefault();
                  setBusy(true);
                  setError("");
                  try {
                    await request(
                      `jobs/${ident}/${view.warning_acceptance ? "overlay-warning-accept" : view.can_reconcile ? "overlay-approval-reconcile" : "overlay-approve"}`,
                      {
                        confirmation: view.warning_acceptance
                          ? view.warning_acceptance.confirmation
                          : view.can_reconcile
                            ? view.reconciliation_confirmation
                            : view.confirmation,
                        confirm_change_id: workReview ? view.change_id : phrase,
                        approval_expires_at: view.approval_expires_at,
                        current_password: password,
                        reason,
                        acknowledge_unverified: acknowledgeUnverified,
                      },
                    );
                    setTick((t) => t + 1);
                    onChanged?.();
                  } catch (e) {
                    setError((e as Error).message);
                  } finally {
                    setPassword("");
                    setBusy(false);
                  }
                }}
              >
                {view.warning_acceptance && (
                  <Alert
                    isInline
                    variant="info"
                    title="承認済みの計画と内容は同一です"
                  >
                    有効な事前承認を維持し、未検証の機種・OS
                    の警告だけを理由・本人確認付きで受け入れます。投入は次の工程で実行します。
                  </Alert>
                )}
                {view.summary?.capability_warning && (
                  <Alert
                    isInline
                    variant="warning"
                    title="機種・OS の投入検証が未登録です"
                  >
                    <p>{view.summary.capability_warning.message}</p>
                    <details>
                      <summary>機器別の未検証機能を表示</summary>
                      <ul>
                        {Object.entries(
                          view.summary.capability_warning.devices,
                        ).map(([host, item]: [string, any]) => (
                          <li key={host}>
                            {host}: {item.model} / {item.release} / {item.role}
                            （{item.level}）<br />
                            未検証機能：
                            {item.missing_capabilities?.join(", ") || "なし"}
                          </li>
                        ))}
                      </ul>
                    </details>
                    <Checkbox
                      id="acknowledge-unverified"
                      label={
                        view.warning_acceptance
                          ? "未検証の機種・OS と生成 Config・切り戻し手順を確認し、警告を受け入れる"
                          : "未検証の機種・OS と生成 Config・切り戻し手順を確認して承認する"
                      }
                      isChecked={acknowledgeUnverified}
                      isDisabled={busy || !!blocked}
                      onChange={(_, v) => setAcknowledgeUnverified(v)}
                    />
                  </Alert>
                )}
                {workReview ? (
                  !view.summary?.capability_warning && (
                    <Checkbox
                      id={`work-confirm-${ident}`}
                      label="表示中の対象機器・投入／切り戻し Config を確認しました"
                      isChecked={confirmed}
                      onChange={(_, v) => setConfirmed(v)}
                      isDisabled={busy || !!blocked}
                    />
                  )
                ) : (
                  <FormGroup label="確認した Change ID">
                    <TextInput
                      aria-label="確認した Change ID"
                      value={phrase}
                      onChange={(_, v) => setPhrase(v)}
                      isRequired
                      isDisabled={busy || !!blocked}
                    />
                  </FormGroup>
                )}
                <FormGroup label="承認理由">
                  <TextInput
                    aria-label="承認理由"
                    value={reason}
                    onChange={(_, v) => setReason(v)}
                    isRequired
                    maxLength={500}
                    isDisabled={busy || !!blocked}
                  />
                </FormGroup>
                <FormGroup label="承認の本人確認（現在のパスワード）">
                  <TextInput
                    aria-label="承認の本人確認（現在のパスワード）"
                    type="password"
                    value={password}
                    onChange={(_, v) => setPassword(v)}
                    autoComplete="current-password"
                    isRequired
                    isDisabled={busy || !!blocked}
                  />
                </FormGroup>
                {!busy && (
                  <p className="approval-input-hint" role="status">
                    {blocked ||
                      (workReview &&
                      !view.summary?.capability_warning &&
                      !confirmed
                        ? "対象機器・Config の確認チェックが必要です。"
                        : !workReview && phrase !== view.change_id
                          ? "確認した Change ID が表示中の計画と一致していません。"
                          : view.summary?.capability_warning &&
                              !acknowledgeUnverified
                            ? "未検証の機種・OS の確認チェックが必要です。"
                            : !reason.trim()
                              ? "承認理由を入力してください。"
                              : !password
                                ? "ご自身のログインパスワードを入力してください。"
                                : "確認内容を送信できます。この操作だけでは設定投入しません。")}
                  </p>
                )}
                <Button
                  type="submit"
                  isDisabled={
                    busy ||
                    !!blocked ||
                    (workReview
                      ? !view.summary?.capability_warning && !confirmed
                      : phrase !== view.change_id) ||
                    !reason.trim() ||
                    !password ||
                    (!!view.summary?.capability_warning &&
                      !acknowledgeUnverified)
                  }
                >
                  {view.warning_acceptance
                    ? "再認証して警告を受け入れ、事前承認を引き継ぐ"
                    : view.can_reconcile
                      ? "再認証して承認記録を照合"
                      : view.preparation_only
                        ? "再認証して計画を事前承認"
                        : "再認証して計画を承認"}
                </Button>
              </Form>
            )}
        </>
      )}
      <Button
        variant="secondary"
        isDisabled={busy || !!blocked}
        onClick={() => setTick((t) => t + 1)}
      >
        Operation 状態を再取得
      </Button>
      {view?.cli && (
        <details>
          <summary>同等の CLI（対話承認）</summary>
          <p>
            CLI では OS 利用者による対話承認になります。Web
            の担当者分離・再認証を代用するものではありません。
          </p>
          <CliCode code={view.cli} label="承認の CLI" />
        </details>
      )}
      {executionJob && (
        <InlineJob
          ident={executionJob}
          request={request}
          onFinished={() => {
            setExecutionDone(true);
            setTick((t) => t + 1);
          }}
        />
      )}
      {!embedded &&
        (!executionJob || executionDone) &&
        view?.available_actions?.map((action: string) => (
          <ManagedApply
            key={`${ident}-${view.state}-${action}`}
            action={action}
            ident={ident}
            view={view}
            request={request}
            accepted={(id) => {
              setExecutionDone(false);
              setExecutionJob(id);
            }}
          />
        ))}
      <p>
        {view?.summary?.constraints?.save_on_success === false
          ? "切り戻し後は正常性確認を実行し、復元を確認して保存せずに終了してください。"
          : "切り戻し後は正常性確認を実行し、復元を確認して保存方法を選択してください。"}
        各操作の完了状態を確認してください。
      </p>
    </section>
  );
}
