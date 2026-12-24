import { ChangeReservation } from "./ChangeReservation";
import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  FormSelect,
  FormSelectOption,
} from "@patternfly/react-core";
type Request = (path: string, body?: object) => Promise<any>;

export function DeviceAccess({
  reauthenticating,
  project,
  scope,
  request,
  onChange,
  manage,
}: {
  reauthenticating: boolean;
  project: string;
  scope: string;
  request: Request;
  onChange: (mode: string) => void;
  manage: Request;
}) {
  const [clock, setClock] = useState(Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setClock(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const [reservation, setReservation] = useState(false);
  const [value, setValue] = useState<any>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const current = useRef(request),
    changed = useRef(onChange),
    generation = useRef(0),
    sequence = useRef(0),
    mutating = useRef(false);
  current.current = request;
  changed.current = onChange;
  useEffect(() => {
    setReservation(false);
    setValue(null);
    setError("");
    setBusy(false);
    mutating.current = false;
    changed.current("none");
  }, [project, scope]);
  useEffect(() => {
    const ticket = ++generation.current;
    let timer: number;
    // The server has rotated the cookie, but the response can take minutes.
    // Pause polling without changing the selected mode in other forms.
    if (reauthenticating) return;
    async function poll() {
      const version = sequence.current;
      try {
        const result = await current.current(
          `projects/${project}/device-access?scope_id=${encodeURIComponent(scope || project)}`,
        );
        if (ticket !== generation.current) return;
        if (version === sequence.current && !mutating.current) {
          setValue({ ...result, receivedAt: Date.now() });
          changed.current(result.mode);
          setError("");
        }
      } catch (e) {
        if (ticket !== generation.current) return;
        if (version === sequence.current && !mutating.current) {
          setValue(null);
          setError((e as Error).message);
          changed.current("none");
        }
      }
      if (ticket === generation.current) timer = window.setTimeout(poll, 3000);
    }
    if (project) void poll();
    return () => {
      ++generation.current;
      window.clearTimeout(timer);
    };
  }, [project, scope, reauthenticating]);
  async function change(mode: string) {
    if (mode === "write") {
      setReservation(true);
      return;
    }
    const ticket = generation.current;
    ++sequence.current;
    mutating.current = true;
    setBusy(true);
    changed.current("none");
    setError("");
    try {
      const result = await request(`projects/${project}/device-access`, {
        scope_id: scope || project,
        mode,
      });
      if (ticket !== generation.current) return;
      setValue({ ...result, receivedAt: Date.now() });
      onChange(result.mode);
    } catch (e) {
      if (ticket === generation.current) {
        setValue(null);
        changed.current("none");
        setError((e as Error).message);
      }
    } finally {
      if (ticket === generation.current) {
        setBusy(false);
        mutating.current = false;
        ++sequence.current;
      }
    }
  }
  const lease = value?.reservation;
  const remaining = lease
    ? Math.max(
        0,
        Math.ceil(
          lease.expires_at -
            (value.server_time + (clock - value.receivedAt) / 1000),
        ),
      )
    : 0;
  const stale = value && clock - value.receivedAt > 15000;
  const reservationLabel =
    error || stale
      ? "確認できません"
      : !lease
        ? "未取得"
        : lease.status === "protected"
          ? "設定変更開始済み・保護継続"
          : lease.status === "finishing"
            ? "期限切れ・収集終了待ち"
            : lease.status === "released"
              ? "返却済み"
              : lease.status === "expired" || remaining === 0
                ? "期限切れ・再取得が必要"
                : `残り ${Math.floor(remaining / 60)} 分 ${remaining % 60} 秒`;
  return (
    <div className="device-access-control">
      <label htmlFor="header-device-access">機器アクセス</label>
      <FormSelect
        id="header-device-access"
        value={value?.mode || "none"}
        isDisabled={reauthenticating || !project || !value || busy}
        onChange={(_, mode) => void change(mode)}
      >
        <FormSelectOption
          value="none"
          label="収集済みデータのみ（接続しない）"
        />
        <FormSelectOption
          value="read"
          label="読み取りのみ（許可済み show）"
          isDisabled={!value?.can_read}
        />
        <FormSelectOption
          value="write"
          label="変更・保存を許可"
          isDisabled={!value?.can_write}
        />
      </FormSelect>
      {project && reauthenticating && <small>変更予約：再認証後に更新</small>}
      {!reauthenticating && (value?.can_write || lease || error) && (
        <Button
          variant="link"
          className={
            lease?.status === "active" && remaining <= 300
              ? "reservation-clock warning"
              : "reservation-clock"
          }
          onClick={() => setReservation(true)}
          aria-label="変更予約の残り時間"
        >
          変更予約：{reservationLabel}
        </Button>
      )}
      {!reauthenticating && value?.can_write && (
        <Button variant="link" onClick={() => setReservation(true)}>
          変更予約を管理
        </Button>
      )}
      {reservation && (
        <ChangeReservation
          project={project}
          scope={scope}
          request={request}
          manage={manage}
          onClose={() => setReservation(false)}
          onChanged={() => {
            void current
              .current(
                `projects/${project}/device-access?scope_id=${encodeURIComponent(scope)}`,
              )
              .then((v) => {
                setValue({ ...v, receivedAt: Date.now() });
                changed.current(v.mode);
              });
          }}
        />
      )}
      {!!value?.pending && (
        <small role="status">
          {value.pending} 件の中断待ち（送信中の応答を待ちます）
        </small>
      )}
      {error && <Alert isInline variant="danger" title={error} />}
    </div>
  );
}
