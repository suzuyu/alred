import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  FormGroup,
  TextInput,
} from "@patternfly/react-core";

const stages: Record<string, string> = {
  queued: "開始待ち",
  before: "1. 正常性確認（Before）",
  replan: "2. 重複確認・投入内容確認",
  apply: "3. 設定投入",
  after: "4. 正常性確認（After）",
  review: "5. 差分確認・設定保存・完了",
  save: "5. 設定保存",
  finished: "完了",
};
export const automaticTab = (stage: string, paused = false) =>
  ({
    before: paused ? 1 : 0,
    replan: 1,
    apply: 2,
    after: 3,
    review: 4,
    save: 4,
    finished: 4,
  })[stage] ?? 0;
const active = (v: any) =>
  ["queued", "running", "cancel_requested"].includes(v?.job?.state);

export function OverlayAutomatic({
  ident,
  request,
  onChanged,
  onStatus,
  onReview,
  canStart,
  revision,
}: {
  ident: string;
  request: (path: string, body?: object) => Promise<any>;
  onChanged: () => void;
  onStatus: (value: any) => void;
  onReview: (tab: number) => void;
  canStart: boolean;
  revision: number;
}) {
  const [username, setUsername] = useState(""),
    [password, setPassword] = useState(""),
    [current, setCurrent] = useState(""),
    [reason, setReason] = useState(""),
    [port, setPort] = useState("22");
  const [save, setSave] = useState(false),
    [ack, setAck] = useState(false),
    [busy, setBusy] = useState(false);
  const [targets, setTargets] = useState<any>(null),
    [value, setValue] = useState<any>(null),
    [error, setError] = useState(""),
    [statusError, setStatusError] = useState(""),
    [loaded, setLoaded] = useState(false),
    [opened, setOpened] = useState(false),
    [poll, setPoll] = useState(0);
  const callbacks = useRef({ onChanged, onStatus, request });
  callbacks.current = { onChanged, onStatus, request };
  const last = useRef("");
  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    setLoaded(false);
    async function load() {
      try {
        const reply = await callbacks.current.request(`jobs/${ident}/overlay-auto-latest`);
        const v = reply?.available === false ? null : reply;
        if (!live) return;
        setValue(v);
        setLoaded(true);
        setStatusError("");
        callbacks.current.onStatus(v);
        const signature = JSON.stringify([
          v?.job.id,
          v?.job.state,
          v?.progress,
        ]);
        if (signature !== last.current) {
          const initial = !last.current;
          last.current = signature;
          if (v) setSave(v.save_on_success);
          if (v && !initial) callbacks.current.onChanged();
        }
      } catch (e) {
        if (live) {
          setStatusError((e as Error).message);
          setLoaded(false);
        }
      }
      if (live) timer = setTimeout(load, 2000);
    }
    void load();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [ident, poll]);
  useEffect(() => {
    let live = true;
    setTargets(null);
    setAck(false);
    if (opened && canStart && !active(value)) {
      void callbacks.current.request(`jobs/${ident}/overlay-auto-preview`)
        .then((v) => {
          if (live) setTargets(v);
        })
        .catch((e) => {
          if (live) setError(e.message);
        });
    }
    return () => {
      live = false;
    };
  }, [
    ident,
    opened,
    canStart,
    revision,
    value?.job.id,
    value?.job.state,
  ]);
  const running = active(value);
  const paused = value?.progress.state === "paused";
  const unresolved = value?.progress.state === "review_required";
  const complete = value?.progress.state === "completed";
  async function start() {
    setBusy(true);
    setError("");
    try {
      await request(`jobs/${ident}/overlay-auto`, {
        preview_confirmation: targets.confirmation,
        username,
        password,
        ssh_port: Number(port),
        current_password: current,
        reason,
        save_on_success: save,
        acknowledge_automatic: ack,
        request_key: crypto.randomUUID().replaceAll("-", ""),
      });
      setOpened(false);
      setLoaded(false);
      setPoll((v) => v + 1);
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
      setPassword("");
      setCurrent("");
    }
  }
  return (
    <section aria-label="自動実行の状態" className="overlay-auto-status">
      <h2>自動実行</h2>
      {error && <Alert isInline variant="danger" title={error} />}
      {statusError && <Alert isInline variant="warning" title={statusError} />}
      {!loaded && !statusError && (
        <p role="status">自動実行の状態を確認しています。</p>
      )}
      {value && (
        <Alert
          isInline
          variant={
            complete ? "success" : paused || unresolved ? "warning" : "info"
          }
          title={`自動実行：${running ? (value.job.state === "cancel_requested" ? "中断処理中" : "実行中") : complete ? "完了" : paused ? "判断待ち" : "状態確認が必要"} ／ ${stages[value.progress.stage] || "状態確認"}`}
        >
          {running && (
            <p>
              サーバーで次の工程へ進みます。工程ごとの実行操作は不要です。画面を開き直しても状態を復元します。
            </p>
          )}
          {value.progress.reason && <p>{value.progress.reason}</p>}
          {paused && (
            <p>
              {value.progress.stage === "before"
                ? "工程 2 で Before の根拠を確認し、受入可能な FAIL の理由・本人確認と再計画を実施してください。収集不完全は工程 1 で再収集が必要です。"
                : value.progress.stage === "replan"
                  ? "工程 2 で計画の差分・追加確認・承認条件を確認してください。"
                  : ["review", "save"].includes(value.progress.stage)
                    ? "工程 5 で機器状態と設定差分を確認し、受入可能な判定を明示確認してください。"
                    : "停止した工程の結果を確認してください。送信結果不明・設定競合は自動再実行できません。"}
            </p>
          )}
          <p>
            Job ID：{value.job.id} ／ 設定保存：
            {value.progress.saved
              ? "実施済み"
              : complete
                ? "保存せず終了"
                : "未実施"}
          </p>
          <Button
            variant="link"
            onClick={() =>
              onReview(
                automaticTab(
                  value.progress.stage,
                  paused && value.progress.code !== "WEBUI_OVERLAY_AUTO_PAUSED",
                ),
              )
            }
          >
            {paused || unresolved
              ? "停止した工程・必要な対応を確認"
              : "実行工程の結果を表示"}
          </Button>
          {running && (
            <Button
              variant="secondary"
              isDisabled={value.job.state === "cancel_requested" || busy}
              onClick={() => {
                void request(`jobs/${value.job.id}/cancel`, {
                  reason: "自動実行を中断して工程を確認",
                })
                  .then(() => setPoll((v) => v + 1))
                  .catch((e) => setError(e.message));
              }}
            >
              自動実行を中断
            </Button>
          )}
        </Alert>
      )}
      {!running && !complete && (
        <>
          {paused && (
            <p>
              必要な確認・受け入れを完了したら、下から自動実行を再開できます。完了済みの設定投入・After
              は繰り返しません。
            </p>
          )}
          {unresolved && (
            <p>
              各工程の送信結果と機器状態の確認が必要です。結果不明のまま自動実行を再開しないでください。
            </p>
          )}
          {!canStart && loaded && (
            <p>
              再開には有効な承認・作業担当者の変更予約・同じ対象範囲が必要です。必要な確認を該当工程で完了してください。
            </p>
          )}
          <Button
            variant="secondary"
            isDisabled={!loaded || !canStart || unresolved || busy}
            onClick={() => {
              setOpened((v) => !v);
              setPassword("");
              setCurrent("");
              setAck(false);
            }}
          >
            {opened
              ? "自動実行の入力を閉じる"
              : value
                ? "確認・受け入れ後、自動実行を再開"
                : "承認済み作業を自動実行"}
          </Button>
          {opened && (
            <div>
              <p>
                Before・重複確認・承認内容との照合・投入・After・差分確認の未完了工程を順に実行します。条件を満たさない判定・設定不一致・応答不明では停止します。
              </p>
              <p>
                直接 SSH
                接続に対応します。停止時に機器パスワードを破棄するため、再開時は再入力してください。
              </p>
              {targets && (
                <>
                  <p>設定対象：{targets.targets.join("、")}</p>
                  <p>観測対象：{targets.before_targets.join("、")}</p>
                </>
              )}
              <fieldset disabled={busy || running}>
                <FormGroup
                  label="自動実行の SSH ポート"
                  fieldId="auto-device-port"
                >
                  <TextInput
                    id="auto-device-port"
                    type="number"
                    min={1}
                    max={65535}
                    value={port}
                    onChange={(_, v) => setPort(v)}
                  />
                </FormGroup>
                <FormGroup
                  label="自動実行の機器ユーザー名"
                  fieldId="auto-device-user"
                >
                  <TextInput
                    id="auto-device-user"
                    value={username}
                    onChange={(_, v) => setUsername(v)}
                  />
                </FormGroup>
                <FormGroup
                  label="自動実行の機器パスワード"
                  fieldId="auto-device-password"
                >
                  <TextInput
                    id="auto-device-password"
                    type="password"
                    autoComplete="off"
                    value={password}
                    onChange={(_, v) => setPassword(v)}
                  />
                </FormGroup>
                <FormGroup label="自動実行の理由" fieldId="auto-reason">
                  <TextInput
                    id="auto-reason"
                    value={reason}
                    onChange={(_, v) => setReason(v)}
                  />
                </FormGroup>
                <FormGroup
                  label="自分の現在のパスワード（自動実行）"
                  fieldId="auto-password"
                >
                  <TextInput
                    id="auto-password"
                    type="password"
                    value={current}
                    onChange={(_, v) => setCurrent(v)}
                  />
                </FormGroup>
                <Checkbox
                  id="auto-save"
                  label="確認を完了したら設定保存も実行する"
                  isChecked={save}
                  onChange={(_, v) => setSave(v)}
                />
                <Checkbox
                  id="auto-ack"
                  label="対象・保存有無を確認し、判断が必要な場合は停止する自動実行を開始します"
                  isChecked={ack}
                  onChange={(_, v) => setAck(v)}
                />
                <Button
                  isDisabled={
                    !loaded ||
                    !canStart ||
                    !targets ||
                    !ack ||
                    !username ||
                    !password ||
                    !current ||
                    !reason.trim() ||
                    !Number.isInteger(Number(port)) ||
                    Number(port) < 1 ||
                    Number(port) > 65535
                  }
                  onClick={() => void start()}
                >
                  {value ? "未完了工程の自動実行を再開" : "自動実行を開始"}
                </Button>
              </fieldset>
            </div>
          )}
        </>
      )}
    </section>
  );
}

export function CompleteWithoutSave({
  ident,
  request,
  onChanged,
}: {
  ident: string;
  request: (path: string, body?: object) => Promise<any>;
  onChanged: () => void;
}) {
  const [password, setPassword] = useState(""),
    [reason, setReason] = useState(""),
    [ack, setAck] = useState(false),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  async function complete() {
    setBusy(true);
    setError("");
    try {
      await request(`jobs/${ident}/overlay-complete-without-save`, {
        current_password: password,
        reason,
        acknowledged: ack,
      });
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPassword("");
      setBusy(false);
    }
  }
  return (
    <details>
      <summary>設定保存せずに終了</summary>
      <p>
        After
        と設定差分の確認を完了し、変更排他を返却します。再起動時に設定を維持するには別途保存が必要です。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <FormGroup label="保存せず終了する理由" fieldId="without-save-reason">
        <TextInput
          id="without-save-reason"
          value={reason}
          onChange={(_, v) => setReason(v)}
        />
      </FormGroup>
      <FormGroup
        label="自分の現在のパスワード（保存せず終了）"
        fieldId="without-save-password"
      >
        <TextInput
          type="password"
          id="without-save-password"
          value={password}
          onChange={(_, v) => setPassword(v)}
        />
      </FormGroup>
      <Checkbox
        id="without-save-ack"
        label="判定・差分を確認し、設定保存せず終了します"
        isChecked={ack}
        onChange={(_, v) => setAck(v)}
      />
      <Button
        isDisabled={busy || !ack || !password || !reason.trim()}
        onClick={() => void complete()}
      >
        設定保存せず終了・排他返却
      </Button>
    </details>
  );
}
