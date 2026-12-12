import React, { useEffect, useState } from "react";
import { Alert, Button, Checkbox, TextInput } from "@patternfly/react-core";

export function OverlayWithdrawal({
  ident,
  request,
  onChanged,
  restartBefore = false,
  releaseOnly = false,
}: {
  ident: string;
  request: (path: string, body?: object) => Promise<any>;
  onChanged?: () => void;
  restartBefore?: boolean;
  releaseOnly?: boolean;
}) {
  const [view, setView] = useState<any>(null),
    [error, setError] = useState("");
  const [reason, setReason] = useState(""),
    [password, setPassword] = useState("");
  const [release, setRelease] = useState(false),
    [busy, setBusy] = useState(false),
    [done, setDone] = useState(false);
  const [released, setReleased] = useState(false);
  useEffect(() => {
    let live = true;
    setView(null);
    setError("");
    setDone(false);
    setPassword("");
    setReason("");
    setRelease(releaseOnly);
    void request(
      `jobs/${ident}/${restartBefore ? "overlay-restart-before" : "overlay-withdrawal"}`,
    )
      .then((v) => {
        if (live) setView(v);
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [ident, restartBefore, releaseOnly]);
  const controlId = ident + (restartBefore ? "-restart" : "-withdraw");
  return (
    <section
      aria-label={
        restartBefore
          ? "Before 再取得の確認"
          : releaseOnly
            ? "割当予約の解放"
            : "計画の取り下げ・予約解放"
      }
    >
      <h2>
        {restartBefore
          ? "Before 再取得の確認"
          : releaseOnly
            ? "割当予約の解放"
            : "計画の取り下げ・予約解放"}
      </h2>
      <p>
        {restartBefore
          ? "同じ作業 ID のまま Before を再取得します。作業・準備計画・変更予約・VLAN／VNI／IP の割当予約・過去の結果は保持します。古い Before に基づく実行計画を無効化し、再取得後に工程 2 で重複と投入／切り戻し内容を再検証します。この確認後に収集の入力へ進みます。まだ機器へは接続しません。"
          : releaseOnly
            ? "取り下げ済み計画に残っている VLAN／VNI／IP の割当予約を解放します。番号・アドレスは再割当の対象になります。計画履歴は保持します。"
            : "取り下げは計画を無効にします。計画・Config・収集結果・承認履歴は削除しません。機器へ接続しません。"}
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {done ? (
        <Alert
          isInline
          variant="success"
          title={
            restartBefore
              ? "再実行の準備ができました。新しい Before を収集してください。"
              : released
                ? "割当予約を解放しました。計画は取り下げ済みです。"
                : view?.reservations.some((r: any) => r.state !== "released")
                  ? "計画を取り下げました。割当予約は再計画のため保持しています。"
                  : "計画を取り下げました。保持中の割当予約はありません。"
          }
        />
      ) : (
        view && (
          <>
            <p>
              {restartBefore
                ? "新しい Before で再検証する計画です。準備計画は保持します。"
                : view.withdrawn
                  ? "計画は取り下げ済みです。残っている予約の解放を確認できます。"
                  : "この作業に紐付く次の計画を取り下げます。"}
            </p>
            <ul>
              {view.plans.map((p: any) => (
                <li key={p.id}>
                  {p.change_id}：
                  {restartBefore && p.id === view.root_job
                    ? "準備計画を保持"
                    : restartBefore
                      ? p.withdrawn
                        ? "無効化済み（履歴を保持）"
                        : "古い Before に基づく実行計画を無効化"
                      : p.withdrawn
                        ? "取り下げ済み"
                        : "取り下げ対象"}
                </li>
              ))}
            </ul>
            <p>
              作業排他：
              {view.work_reserved
                ? restartBefore
                  ? "保持します"
                  : "計画の無効化後に返却します"
                : "保持なし"}
            </p>
            {releaseOnly &&
              !view.reservations.some((r: any) => r.state !== "released") && (
                <Alert
                  isInline
                  variant="info"
                  title="解放する割当予約はありません。"
                />
              )}
            <ul>
              {view.reservations.map((r: any) => (
                <li key={r.id}>
                  割当予約 {r.id}：
                  {restartBefore
                    ? r.state === "released"
                      ? "解放済み（利用できません）"
                      : "保持します（番号・アドレスを確保）"
                    : r.state}
                </li>
              ))}
            </ul>
            {!restartBefore &&
              !releaseOnly &&
              view.reservations.some((r: any) => r.state !== "released") && (
                <Checkbox
                  id={`withdraw-release-${ident}`}
                  label="VNI／VLAN／IP の割当予約も解放する"
                  isChecked={release}
                  onChange={(_, v) => setRelease(v)}
                />
              )}
            {!restartBefore && (
              <p>
                割当予約を残す場合は再計画に利用できます。解放すると番号・アドレスは再割当の対象になります。
              </p>
            )}
            <label htmlFor={`withdraw-reason-${controlId}`}>
              {restartBefore
                ? "再取得の理由"
                : releaseOnly
                  ? "予約解放の理由"
                  : "取り下げ・解放の理由"}
            </label>
            <TextInput
              id={`withdraw-reason-${controlId}`}
              value={reason}
              onChange={(_, v) => setReason(v)}
              isDisabled={busy}
            />
            <label htmlFor={`withdraw-password-${controlId}`}>
              {restartBefore
                ? "再取得の本人確認パスワード"
                : releaseOnly
                  ? "予約解放の本人確認パスワード"
                  : "取り下げの本人確認パスワード"}
            </label>
            <TextInput
              id={`withdraw-password-${controlId}`}
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(_, v) => setPassword(v)}
              isDisabled={busy}
            />
            <Button
              variant={restartBefore ? "primary" : "danger"}
              isDisabled={
                busy ||
                !password ||
                !reason.trim() ||
                (releaseOnly &&
                  (!view.withdrawn ||
                    !view.reservations.some(
                      (r: any) => r.state !== "released",
                    )))
              }
              onClick={async () => {
                setBusy(true);
                setError("");
                try {
                  const answer = await request(
                    `jobs/${ident}/${restartBefore ? "overlay-restart-before" : "overlay-withdrawal"}`,
                    {
                      confirmation: view.confirmation,
                      release_allocation: restartBefore ? false : release,
                      current_password: password,
                      reason,
                    },
                  );
                  setReleased(!!answer.result?.allocation_released);
                  setDone(true);
                  onChanged?.();
                } catch (e) {
                  setError((e as Error).message);
                  setView(null);
                } finally {
                  setPassword("");
                  setBusy(false);
                }
              }}
            >
              {restartBefore
                ? "現在の確認結果を無効化して再取得へ進む"
                : releaseOnly
                  ? "予約の解放を確定"
                  : "取り下げ・選択した予約解放を確定"}
            </Button>
          </>
        )
      )}
      {error && (
        <Button
          variant="secondary"
          onClick={async () => {
            setError("");
            try {
              setView(
                await request(
                  `jobs/${ident}/${restartBefore ? "overlay-restart-before" : "overlay-withdrawal"}`,
                ),
              );
            } catch (e) {
              setError((e as Error).message);
            }
          }}
        >
          {restartBefore ? "再取得の条件を再確認" : "取り下げ対象を再確認"}
        </Button>
      )}
    </section>
  );
}
