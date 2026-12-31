import React, { useEffect, useRef, useState } from "react";
import { Alert, Button, Title } from "@patternfly/react-core";
import { BastionConnection } from "./BastionConnection";
import { initialPlan } from "./ClabSetup";
import type { Server } from "./ClabServers";
import { projectLabel } from "./ClabOnboarding";
import { useJobState } from "./useJobState";

type Project = { id: string; name: string };
type Get = (path: string, body?: object) => Promise<any>;

export function ClabRefresh({
  server,
  projects,
  activeProject,
  get,
  change,
  close,
  completed,
  networkOpen,
}: {
  server: Server;
  projects: Project[];
  activeProject: string;
  get: Get;
  change: (path: string, body: object, revision: number) => Promise<any>;
  close: () => void;
  completed: (state: string, message: string) => Promise<void>;
  networkOpen: boolean;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const ssh = server.transport === "ssh";
  const allowed = projects.filter(
    (p) =>
      server.allowed_projects.includes("*") ||
      server.allowed_projects.includes(p.id),
  );
  const [project, select] = useState(
    !ssh
      ? ""
      : allowed.length === 1
        ? allowed[0].id
        : allowed.find((p) => p.id === activeProject)?.id || "",
  );
  const [connection, connect] = useState<any>(null);
  const [routeCount, count] = useState<number>();
  const [target, setTarget] = useState<{
    registered: boolean;
    endpoint: string;
  }>();
  const [password, reauth] = useState("");
  const [reason, why] = useState("実行サーバー状態の再取得");
  const [error, fail] = useState("");
  const [sending, send] = useState(false);
  const [id, track] = useState("");
  const { job, error: statusError } = useJobState(id, get, !id);
  const handled = useRef(false);
  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);
  useEffect(() => {
    let current = true;
    if (ssh)
      get(
        "admin/ssh-bastion/keys/status?profile=" +
          encodeURIComponent(server.ssh_profile!),
      )
        .then((value) => {
          if (current) setTarget(value);
        })
        .catch((e) => {
          if (current) fail(e.message);
        });
    return () => {
      current = false;
    };
  }, []);
  useEffect(() => {
    if (
      !job ||
      handled.current ||
      !["succeeded", "failed", "unknown", "cancelled"].includes(job.state)
    )
      return;
    handled.current = true;
    void completed(job.state, job.error || "");
  }, [job?.state]);
  const plan = initialPlan(server);
  const runtime = connection?.method === "runtime-password";
  const blocked =
    sending ||
    !!id ||
    !reason.trim() ||
    !password ||
    (ssh &&
      (!project ||
        !target?.registered ||
        !connection ||
        (runtime && (!connection.username.trim() || !connection.password))));
  async function submit() {
    if (blocked) return;
    send(true);
    fail("");
    try {
      const result = await change(
        "admin/clab-setup-jobs",
        {
          id: server.id,
          revision: server.revision,
          current_password: password,
          reason: reason.trim(),
          request_key: crypto.randomUUID().replaceAll("-", ""),
          plan: {
            ...plan,
            stage: "diagnose",
            account: "existing",
            root: server.runtime_root,
          },
          project_id: project || null,
          bastion: ssh ? connection : null,
        },
        server.revision,
      );
      track(result.id);
    } catch (e) {
      fail((e as Error).message);
    } finally {
      reauth("");
      connect((v: any) =>
        v ? { ...v, password: "", key_passphrase: "" } : null,
      );
      send(false);
    }
  }
  return (
    <dialog
      className="clab-refresh"
      ref={dialog}
      aria-labelledby="refresh-title"
      onCancel={(e) => {
        e.preventDefault();
        if (!sending) close();
      }}
    >
      <Title headingLevel="h2" id="refresh-title">
        サーバー状態の再取得
      </Title>
      <p>
        <strong>{server.id}</strong> ／{" "}
        {ssh ? target?.endpoint || server.ssh_profile : "ローカル"}
        {plan.username && (
          <>
            <br />
            運用ユーザー　{plan.username}
          </>
        )}
        <br />
        作業先　{server.runtime_root}
      </p>
      {id ? (
        <>
          <p role="status">
            状態を取得しています。閉じても処理は続きます。実行履歴で結果を確認できます。
          </p>
          {statusError && (
            <Alert isInline variant="warning" title={statusError}>
              再送せず実行履歴を確認してください。
            </Alert>
          )}
          <Button variant="secondary" onClick={close}>
            閉じる
          </Button>
        </>
      ) : (
        <>
          <p>
            サーバーの資源・権限、Docker・Containerlab、Bridge・IPv4・Gateway
            を確認します。設定変更やラボの起動は行いません。
          </p>
          {networkOpen && (
            <p>再取得後、管理ネットワークの未保存の入力はリセットされます。</p>
          )}
          {error && <Alert isInline variant="danger" title={error} />}
          {ssh && (
            <>
              <label>
                接続に利用する Project
                <select
                  disabled={sending}
                  value={project}
                  onChange={(e) => {
                    connect(null);
                    count(undefined);
                    reauth("");
                    select(e.target.value);
                  }}
                >
                  <option value="">選択してください</option>
                  {allowed.map((p) => (
                    <option value={p.id} key={p.id}>
                      {projectLabel(projects, p.id)}
                    </option>
                  ))}
                </select>
              </label>
              {!allowed.length && (
                <p role="alert">
                  利用できる Project
                  がありません。設定変更で利用範囲を確認してください。
                </p>
              )}
              {target && !target.registered && (
                <p role="alert">
                  ホスト鍵が未登録です。「詳細・動作試験」で登録してください。
                </p>
              )}
              {target?.registered && project && (
                <>
                  <BastionConnection
                    key={project}
                    project={project}
                    scope=""
                    request={get}
                    value={connection}
                    onChange={connect}
                    purpose="server"
                    selectOnlyRoute
                    compactStoredKey
                    disabled={sending}
                    onChoices={(rows) => count(rows.length)}
                    routesPath={`admin/clab-server-routes?server_id=${encodeURIComponent(server.id)}&project_id=${encodeURIComponent(project)}`}
                  />
                  {routeCount === 0 && (
                    <p role="status">
                      SSH 経路が表示されない場合は Project
                      の利用許可と接続先を確認してください。
                    </p>
                  )}
                </>
              )}
            </>
          )}
          <label>
            ログイン中の Alred 管理者のパスワード
            <input
              type="password"
              autoComplete="current-password"
              disabled={sending}
              value={password}
              onChange={(e) => reauth(e.target.value)}
            />
          </label>
          <label>
            取得理由
            <input
              disabled={sending}
              value={reason}
              onChange={(e) => why(e.target.value)}
            />
          </label>
          <div className="lab-actions">
            <Button variant="secondary" isDisabled={sending} onClick={close}>
              キャンセル
            </Button>
            <Button isDisabled={blocked} isLoading={sending} onClick={submit}>
              状態を再取得
            </Button>
          </div>
        </>
      )}
    </dialog>
  );
}
