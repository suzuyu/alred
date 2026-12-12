import React, { useEffect, useState } from "react";
import { openOverlayWork } from "./overlayWorkNavigation";
import { OverlayWorkRelease } from "./OverlayWorkRelease";
import {
  Alert,
  Button,
  FormSelect,
  FormSelectOption,
  Modal,
  ModalHeader,
  ModalBody,
  ModalFooter,
  TextInput,
} from "@patternfly/react-core";

type Request = (path: string, body?: object) => Promise<any>;
export function ChangeReservation({
  project,
  scope,
  request,
  manage,
  onClose,
  onChanged,
}: {
  project: string;
  scope: string;
  request: Request;
  manage: Request;
  onClose: () => void;
  onChanged: () => void;
}) {
  const [value, setValue] = useState<any>(null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const [password, setPassword] = useState(""),
    [reason, setReason] = useState(""),
    [minutes, setMinutes] = useState("30"),
    [mode, setMode] = useState("write");
  async function load() {
    setValue(
      await request(
        `projects/${project}/change-reservation-preview?scope_id=${encodeURIComponent(scope)}`,
      ),
    );
  }
  useEffect(() => {
    let live = true;
    void request(
      `projects/${project}/change-reservation-preview?scope_id=${encodeURIComponent(scope)}`,
    )
      .then((v) => {
        if (live) setValue(v);
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [project, scope]);
  async function update(action: string) {
    setBusy(true);
    setError("");
    try {
      await manage(`projects/${project}/change-reservations`, {
        scope_id: scope,
        confirmation:
          action === "release" ? value.own.confirmation : value.confirmation,
        action,
        minutes: Number(minutes),
        exclusion: mode,
        version: value.own?.version || 1,
        current_password: password,
        reason,
      });
      setPassword("");
      await load();
      onChanged();
      if (action === "acquire") onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPassword("");
      setBusy(false);
    }
  }
  return (
    <Modal
      isOpen
      variant="medium"
      onClose={() => {
        if (!busy) onClose();
      }}
      aria-labelledby="reservation-title"
    >
      <ModalHeader title="変更・保存の予約" labelId="reservation-title" />
      <ModalBody>
        <p>
          選択 Fabric
          の全機器を予約します。機器への接続や設定投入は、各画面で実行するまで行いません。未操作
          10
          分または指定時間の経過で予約が失効します。実行中・要確認の機器ロックは保持されます。
        </p>
        {error && <Alert isInline variant="danger" title={error} />}
        {value && (
          <>
            <p>予約対象：{value.count} 台</p>
            <details>
              <summary>対象機器</summary>
              <ul>
                {value.hostnames.map((h: string) => (
                  <li key={h}>{h}</li>
                ))}
              </ul>
            </details>
            {value.conflicts.map((c: any) => (
              <Alert
                key={c.id}
                isInline
                variant="warning"
                title={`${c.owner_name}${c.same_user ? "（自分）" : ""} が予約中${c.work_active ? "（Overlay 作業の排他保持中）" : c.busy ? "（実行中／復旧確認待ち）" : ""}`}
              >
                {c.work_job_id ? <>
                  <p>保持中の計画：{c.work_change_id || c.work_job_id}。再ログイン後も作業排他は維持されます。元の作業を再開して状態を確認し、未投入での取消または完了後に「変更排他の取得・返却」から返却してください。</p>
                  <Button variant="secondary" isDisabled={busy} onClick={() => { onClose(); openOverlayWork(c.work_job_id); }}>保持中の Overlay 作業を開く</Button>{" "}
                  <Button variant="secondary" isDisabled={busy} onClick={async () => {
                    setBusy(true); setError("");
                    try {
                      await request(`jobs/${c.work_job_id}/overlay-start-work`, {});
                      onChanged(); onClose(); openOverlayWork(c.work_job_id);
                    } catch (e) { setError((e as Error).message); }
                    finally { setBusy(false); }
                  }}>このログインで作業を再開</Button>
                  <OverlayWorkRelease ident={c.work_job_id} request={manage} onChanged={() => { void load(); onChanged(); }} />
                </> : <p>管理者も実行中の排他を上書きしません。実行履歴とロック管理で状態を確認してください。</p>}
              </Alert>
            ))}
            {value.own?.work_active && (
              <Alert isInline variant="info" title="Overlay 作業の排他を保持中">
                収集・投入・保存の間は時間切れで解放しません。未投入での取消または保存完了後、予約を返却してください。
              </Alert>
            )}
            <label htmlFor="reservation-minutes">予約時間</label>
            <FormSelect
              id="reservation-minutes"
              value={minutes}
              onChange={(_, v) => setMinutes(v)}
              isDisabled={busy}
            >
              {[15, 30, 60, 120].map((n) => (
                <FormSelectOption key={n} value={String(n)} label={`${n} 分`} />
              ))}
            </FormSelect>
            <label htmlFor="reservation-mode">他の実行者への制限</label>
            <FormSelect
              id="reservation-mode"
              value={mode}
              onChange={(_, v) => setMode(v)}
              isDisabled={busy || !!value.own?.active}
            >
              <FormSelectOption
                value="write"
                label="変更・保存を禁止（読み取り収集は許可）"
              />
              <FormSelectOption
                value="all"
                label="機器アクセスを禁止（読み取り収集も禁止）"
              />
            </FormSelect>
            <label htmlFor="reservation-reason">作業理由</label>
            <TextInput
              id="reservation-reason"
              value={reason}
              onChange={(_, v) => setReason(v)}
              isDisabled={busy}
            />
            <label htmlFor="reservation-password">
              自分のログインパスワード（再認証）
            </label>
            <TextInput
              id="reservation-password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(_, v) => setPassword(v)}
              isDisabled={busy}
            />
            {value.own?.scope_changed && (
              <Alert
                isInline
                variant="warning"
                title="台帳・予約範囲が変更されています。現在の予約を返却して再取得してください。"
              />
            )}
            {value.own?.active && (
              <p>
                自分の予約：
                {new Date(value.own.expires_at * 1000).toLocaleString()}{" "}
                まで。予約の延長は再認証を伴う明示操作です。
              </p>
            )}
          </>
        )}
      </ModalBody>
      <ModalFooter>
        {value?.own?.active ? (
          <>
            <Button
              isDisabled={
                busy || !password || !reason.trim() || value.own.scope_changed
              }
              onClick={() => void update("extend")}
            >
              予約を延長
            </Button>
            <Button
              variant="secondary"
              isDisabled={busy || !password || !reason.trim()}
              onClick={() => void update("release")}
            >
              予約を返却
            </Button>
          </>
        ) : (
          <Button
            isDisabled={
              busy ||
              !value ||
              !!value?.conflicts.length ||
              !password ||
              !reason.trim()
            }
            onClick={() => void update("acquire")}
          >
            予約して変更・保存を許可
          </Button>
        )}
        <Button variant="link" isDisabled={busy} onClick={onClose}>
          閉じる
        </Button>
      </ModalFooter>
    </Modal>
  );
}
