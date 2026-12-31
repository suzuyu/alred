import React, { useState, useRef, useEffect } from "react";
import { Button, Title, Alert } from "@patternfly/react-core";
import type { Server } from "./ClabServers";
import "./clab-onboarding.css";

const storage = "clab-setup-job";
export const pendingSetup = () => sessionStorage.getItem(storage) || "";
const labels: Record<string, string> = {
  host: "初回確認したホスト鍵を保存",
  user: "運用ユーザーとホームを作成",
  key: "Alred の専用鍵を準備し、公開鍵を登録",
  docker: "docker グループに追加（root 相当）",
  clab_admins: "clab_admins グループに追加（root 相当）",
  dir: "作業ディレクトリがなければ作成",
  profile: "共通 SSH 接続先と Web 専用経路を追加",
  server: "実行サーバーに運用接続先を設定",
  verify: "運用鍵で再接続して環境を診断",
  operator: "運用ユーザーの確認",
};
const consent: Record<string, string> = {
  sharing: "表示された Project の利用範囲を承認します",
  trust: "この接続先のホスト鍵を信頼します",
  server: "表示された対象と変更内容を確認しました",
  profile:
    "共通 SSH 定義の変更と、他の実行サーバーの再確認が必要になることを了承します",
  groups: "運用ユーザーへの root 相当の権限付与を承認します",
};
type Result = {
  id: string;
  server: string;
  state: string;
  next?: "trust" | "apply" | "done";
  remaining: number;
  required?: string[];
  fingerprint?: string;
  key_type?: string;
  host: string;
  port: number;
  project: string;
  projects?: string[];
  before_projects?: string[];
  sync_profile?: boolean;
  revision: number;
  operator: string;
  login: string;
  root: string;
  profile: string;
  reuse: boolean;
  uid?: number;
  changes?: string[];
  skipped?: string[];
  done?: string[];
  current?: string;
  message?: string;
  error?: string;
  preparation?: string;
  launch?: string;
  directory?: string;
  docker?: string;
  containerlab?: string;
  daemon?: string;
  registered_keys?: string[];
  installation?: string;
  guide?: string;
  route: string;
};
export function projectLabel(
  projects: { id: string; name: string }[],
  id: string,
) {
  const name = projects.find((p) => p.id === id)?.name;
  if (!name) return id;
  return projects.some((p) => p.name === name && p.id !== id)
    ? name + "（" + id + "）"
    : name;
}

export function ClabOnboarding({
  server,
  modeSelector,
  ids,
  projects,
  active,
  busy,
  get,
  change,
  close,
}: {
  server: Server | null;
  modeSelector: (locked: boolean) => React.ReactNode;
  ids: string[];
  projects: { id: string; name: string }[];
  active: string;
  busy: boolean;
  get: (path: string) => Promise<Result>;
  change: (
    path: string,
    body: object,
    revision: number,
  ) => Promise<{ id: string }>;
  close: (id?: string, images?: boolean) => void;
}) {
  const initial =
    projects.find((p) => p.id === active)?.id ||
    (projects.length === 1 ? projects[0].id : "");
  const [all, setAll] = useState(
    server?.allowed_projects.includes("*") || false,
  );
  const [selected, setSelected] = useState<string[]>(
    server && !server.allowed_projects.includes("*")
      ? server.allowed_projects
      : initial
        ? [initial]
        : [],
  );
  const recipients = all ? ["*"] : selected;
  const candidates = projects.filter(
    (p) =>
      (all || selected.includes(p.id)) &&
      (!server ||
        server.allowed_projects.includes("*") ||
        server.allowed_projects.includes(p.id)),
  );
  const project =
    candidates.find((p) => p.id === active)?.id || candidates[0]?.id || "";
  const label = (id: string) => projectLabel(projects, id);
  const scopeText = (ids: string[]) =>
    ids.includes("*")
      ? "すべて（今後作成する Project を含む）"
      : ids.map(label).join("、");
  const [filter, setFilter] = useState("");
  const visible = projects.filter((p) =>
    label(p.id).toLowerCase().includes(filter.trim().toLowerCase()),
  );
  const [name, setName] = useState(server?.name || "");
  const [customRoot, setCustomRoot] = useState("");
  const [id, setId] = useState(() => {
    if (server) return server.id;
    let n = 1;
    while (ids.includes("clab" + String(n).padStart(2, "0"))) n++;
    return "clab" + String(n).padStart(2, "0");
  });
  const [host, setHost] = useState(""),
    [port, setPort] = useState("22"),
    [user, setUser] = useState(
      server?.operator_setup?.username ||
        server?.runtime_root.match(/^\/home\/([^/]+)\//)?.[1] ||
        "clab",
    );
  const options = server
    ? server.operator_setup?.actions || []
    : ["user", "key", "docker", "clab_admins"];
  const [actions, setActions] = useState<string[]>([...options, "dir"]);
  const [login, setLogin] = useState(""),
    [sudo, setSudo] = useState(false),
    [reason, setReason] = useState("");
  const [password, setPassword] = useState(""),
    [ssh, setSSH] = useState("");
  const [recovered] = useState(() => !!pendingSetup());
  const [job, setJob] = useState(pendingSetup),
    [result, setResult] = useState<Result>(),
    [error, setError] = useState("");
  const [approved, setApproved] = useState<string[]>([]),
    [sending, setSending] = useState(false);
  const lock = useRef(false),
    top = useRef<HTMLDivElement>(null);
  const root =
    server?.runtime_root || customRoot || "/home/" + user + "/alred-clab";
  const clear = () => {
    setPassword("");
    setSSH("");
    setApproved([]);
  };
  const waiting =
    job && !error && (!result || ["running", "queued"].includes(result.state));
  const step = error
    ? "error"
    : waiting
      ? "waiting"
      : !job
        ? "input"
        : result?.state === "succeeded" && result.next
          ? result.next
          : "error";
  const trust = step === "trust";
  const missing = (result?.required || []).filter((k) => !approved.includes(k));
  const disabled = busy || sending;
  const title = {
    input: "接続先と設定項目を入力",
    waiting: "処理中",
    trust: "初回のホスト鍵を確認",
    apply: "変更内容を確認",
    done: "診断結果",
    error: "確認が必要です",
  }[step];
  useEffect(() => {
    top.current?.focus();
  }, [step]);
  useEffect(() => {
    if (!job) return;
    let active = true,
      timer: number;
    let retries = 0;
    async function poll() {
      try {
        const r = await get("admin/clab-onboarding/" + job);
        if (!active) return;
        retries = 0;
        setResult(r);
        if (["running", "queued"].includes(r.state))
          timer = window.setTimeout(poll, 1100);
        else if (r.state !== "succeeded" || r.next === "done") clear();
        else
          timer = window.setTimeout(() => {
            clear();
            setError("確認期限が切れました。入力に戻って再確認してください。");
          }, r.remaining * 1000);
      } catch {
        if (active && ++retries <= 3) {
          timer = window.setTimeout(poll, 1500);
          return;
        }
        if (active) {
          clear();
          setError(
            "処理結果を取得できません。一覧と実行履歴で完了した項目を確認してください。",
          );
        }
      }
    }
    poll();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [job]);
  function leave(retry = false, diagnose?: string, images = false) {
    sessionStorage.removeItem(storage);
    clear();
    setJob("");
    setResult(undefined);
    setError("");
    if (!retry) close(diagnose, images);
  }
  async function send() {
    if (lock.current || disabled) return;
    lock.current = true;
    setSending(true);
    const revision = result?.revision ?? server?.revision ?? 0;
    const body = {
      phase: result?.next || "start",
      id: result?.server || id,
      revision,
      current_password: password,
      reason,
      request_key: Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) =>
        b.toString(16).padStart(2, "0"),
      ).join(""),
      ssh_password: ssh || null,
      ...(result
        ? {
            parent: result.id,
            approvals: result.required,
            fingerprint: result.fingerprint,
          }
        : {
            project,
            allowed_projects: recipients,
            name: name.trim() || id,
            host,
            port: Number(port),
            operator: user,
            root,
            login,
            sudo_login: sudo,
            actions: actions.filter((a) => a !== "dir"),
            create_root: actions.includes("dir"),
          }),
    };
    if (step === "apply") clear();
    try {
      const reply = await change("admin/clab-onboarding", body, revision);
      setApproved([]);
      setResult(undefined);
      sessionStorage.setItem(storage, reply.id);
      setJob(reply.id);
    } catch (e) {
      clear();
      setError((e as Error).message);
    } finally {
      lock.current = false;
      setSending(false);
    }
  }
  const ready = result?.preparation === "ready";
  const launch =
    ready &&
    result?.launch === "GROUP_AND_SUID" &&
    !!result.installation &&
    !["照合不能", "併存・別実体が優先", "未導入"].includes(result.installation);
  const checks = (
    keys: string[],
    values: string[],
    update: (v: string[]) => void,
    names: Record<string, string>,
  ) =>
    keys.map((key) => (
      <label className="check" key={key}>
        <input
          type="checkbox"
          checked={values.includes(key)}
          onChange={(e) =>
            update(
              e.target.checked
                ? [...values, key]
                : values.filter((v) => v !== key),
            )
          }
        />
        {names[key]}
      </label>
    ));
  const actionLabel = (k: string) =>
    result?.sync_profile && k === "profile"
      ? "専用 SSH 接続先と経路の利用範囲を更新"
      : k === "server" && result?.before_projects?.length
        ? "実行サーバーの登録を更新"
        : labels[k] || k;
  const list = (keys?: string[]) =>
    keys?.map((k) => <li key={k}>{actionLabel(k)}</li>);
  const current = result?.current?.split(".")[0];
  const remaining =
    result?.changes?.filter(
      (k) => !result.done?.includes(k) && !result.skipped?.includes(k),
    ) || [];
  const resume = !!result && !password && !sending;
  return (
    <section className="clab-onboarding">
      <div tabIndex={-1} ref={top}>
        <Title headingLevel="h1">
          {server
            ? server.name + " の設定変更"
            : recovered
              ? "実行サーバーの一括セットアップ"
              : "実行サーバーを追加"}
        </Title>
        <h2>{title}</h2>
      </div>
      {result?.host && (
        <div className="target">
          <span>
            <strong>{result.server}</strong>　{result.host}（ポート{" "}
            {result.port}）
          </span>
          <span>診断　{label(result.project)}</span>
          <span>
            運用ユーザー　<b>{result.operator}</b>
            {result.uid && "（UID " + result.uid + "）"}
          </span>
          <code>{result.root}</code>
          <div className="scope-summary">
            {!!result.before_projects?.length &&
              JSON.stringify(result.before_projects) !==
                JSON.stringify(result.projects) && (
                <p>変更前　{scopeText(result.before_projects)}</p>
              )}
            <strong>
              利用可能な Project　
              {scopeText(result.projects || [result.project])}
            </strong>
          </div>
        </div>
      )}
      {step === "input" && (
        <form
          autoComplete="off"
          onSubmit={(e) => {
            e.preventDefault();
            void send();
          }}
        >
          {modeSelector(disabled)}
          {!projects.length && (
            <p role="status">
              利用できる Project がありません。先に Project を作成してください。
            </p>
          )}
          <div className="columns">
            <fieldset disabled={disabled} className="destination">
              <legend>接続先</legend>
              <label>
                サーバー ID
                <input
                  required
                  pattern="[a-z0-9][a-z0-9_\-]{0,63}"
                  value={id}
                  disabled={!!server}
                  onChange={(e) => setId(e.target.value)}
                />
              </label>
              {!server && (
                <label>
                  表示名（省略時は ID）
                  <input
                    value={name}
                    maxLength={128}
                    onChange={(e) => setName(e.target.value)}
                    placeholder={id}
                  />
                </label>
              )}
              <div
                className="scope-selection"
                role="group"
                aria-label="利用可能な Project"
              >
                <strong>利用可能な Project</strong>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={all}
                    onChange={(e) => setAll(e.target.checked)}
                  />
                  すべての Project（今後作成する Project を含む）
                </label>
                {!all && (
                  <>
                    {projects.length > 6 && (
                      <input
                        type="search"
                        aria-label="Project を絞り込む"
                        placeholder="Project を絞り込む"
                        value={filter}
                        onChange={(e) => setFilter(e.target.value)}
                      />
                    )}
                    <div className="scope-list">
                      {visible.map((p) => (
                        <label className="check" key={p.id}>
                          <input
                            type="checkbox"
                            checked={selected.includes(p.id)}
                            onChange={(e) =>
                              setSelected(
                                e.target.checked
                                  ? [...selected, p.id]
                                  : selected.filter((k) => k !== p.id),
                              )
                            }
                          />
                          {label(p.id)}
                        </label>
                      ))}
                      {!visible.length && (
                        <span>該当する Project がありません。</span>
                      )}
                    </div>
                  </>
                )}
                <p aria-live="polite">
                  {project
                    ? (all ? "全 Project" : selected.length + " 件を選択") +
                      "　／　診断は " +
                      label(project) +
                      " で行います。"
                    : selected.length && server
                      ? "現在の Project を 1 件残して追加し、確認後に解除してください。"
                      : "1 件以上選択してください。"}
                </p>
                {(all || selected.length > 1) && (
                  <p>
                    運用ユーザー、Docker と Image を共有します。ラボと操作権限は
                    Project ごとに管理します。
                  </p>
                )}
              </div>
              {server ? (
                <p>登録済み SSH 接続先　{server.ssh_profile}</p>
              ) : (
                <>
                  <label>
                    直接接続する IP アドレス
                    <input
                      required
                      value={host}
                      onChange={(e) => setHost(e.target.value.trim())}
                    />
                  </label>
                  <label>
                    SSH ポート
                    <input
                      type="number"
                      min="1"
                      max="65535"
                      required
                      value={port}
                      onChange={(e) => setPort(e.target.value)}
                    />
                  </label>
                </>
              )}
              <label>
                運用ユーザー名
                <input
                  required
                  value={user}
                  disabled={!!server}
                  onChange={(e) => setUser(e.target.value.trim())}
                />
              </label>
              <p>
                作業先　<code>{root}</code>
              </p>
              {!server && (
                <details>
                  <summary>作業先を変更</summary>
                  <label>
                    ホーム直下の絶対パス
                    <input
                      value={customRoot}
                      placeholder={root}
                      onChange={(e) => setCustomRoot(e.target.value)}
                    />
                  </label>
                </details>
              )}
            </fieldset>
            <fieldset disabled={disabled}>
              <legend>今回の設定項目</legend>
              <p>
                {server
                  ? "登録時に許可された項目だけ選択できます。"
                  : "推奨項目を選択済みです。"}
                設定済みの項目は省略します。
              </p>
              {checks([...options, "dir"], actions, setActions, labels)}
              <p>
                既存の運用鍵で接続できる場合はユーザー、鍵、所属を変更しません。Docker
                と Containerlab は事前に導入してください。
              </p>
            </fieldset>
            <fieldset disabled={disabled}>
              <legend>初回設定用の SSH 認証</legend>
              <p>
                {options.length
                  ? "登録済みの運用鍵を使う場合は空欄で進めます。"
                  : "登録済みの運用鍵で接続します。管理用 SSH の入力は不要です。"}
              </p>
              {options.length > 0 && (
                <>
                  <label>
                    管理用 SSH ユーザー名
                    <input
                      value={login}
                      onChange={(e) => {
                        setLogin(e.target.value.trim());
                        setSudo(false);
                        setSSH("");
                      }}
                    />
                  </label>
                  <label>
                    管理用 SSH パスワード
                    <input
                      autoComplete="off"
                      type="password"
                      required={!!login}
                      value={ssh}
                      onChange={(e) => setSSH(e.target.value)}
                    />
                  </label>
                  <label className="check">
                    <input
                      type="checkbox"
                      disabled={!login}
                      checked={sudo}
                      onChange={(e) => setSudo(e.target.checked)}
                    />
                    今回の SSH パスワードを sudo にも使う
                  </label>
                </>
              )}
            </fieldset>
            <fieldset disabled={disabled}>
              <legend>Alred の本人確認</legend>
              <label>
                現在ログイン中の Alred 管理者のパスワード
                <input
                  type="password"
                  autoComplete="off"
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                />
              </label>
              <label>
                変更理由
                <input
                  value={reason}
                  required
                  maxLength={256}
                  onChange={(e) => setReason(e.target.value)}
                />
              </label>
              <p>
                パスワードは今回の確認と実行にだけ使います。確認時は設定を変更しません。
              </p>
            </fieldset>
          </div>
          {options.includes("key") && !actions.includes("key") && (
            <p>公開鍵を登録しない場合は、登録済みの運用鍵が必要です。</p>
          )}
          <Button type="submit" isDisabled={disabled || !project}>
            接続して設定内容を確認
          </Button>
        </form>
      )}
      {step === "waiting" && (
        <p role="status">
          {!!result?.changes?.length && (
            <strong>
              変更 {result.changes.length - remaining.length} /{" "}
              {result.changes.length} 件　
            </strong>
          )}
          {current ? actionLabel(current) : "接続先を照合しています"}
          。再読み込み後も実行結果を確認できます。
        </p>
      )}
      {step === "error" && (
        <>
          <Alert
            variant="warning"
            isInline
            title={
              error ||
              result?.message ||
              "操作を完了できませんでした。実行履歴とサーバーの状態を確認してください。"
            }
          />
          {!!result?.changes?.length && (
            <>
              <p>
                停止した処理　{labels[current || ""] || "状態の照合"}
                （結果未確認）
              </p>
              {remaining.length > 0 && (
                <details open>
                  <summary>未完了・要確認</summary>
                  <ul>{list(remaining)}</ul>
                </details>
              )}
            </>
          )}
          {result?.registered_keys && (
            <p>
              登録済み　{result.registered_keys.join("、")}　取得した鍵　
              {result.fingerprint}
            </p>
          )}
          {result?.error && (
            <p>
              {result.error}
              　処理を再送せず、現状を確認してから再計画してください。
            </p>
          )}
        </>
      )}
      {!!result?.done?.length && (
        <details>
          <summary>確認済みの処理（{result.done.length} 件）</summary>
          <ul>{list(result.done)}</ul>
        </details>
      )}
      {(trust || step === "apply") && result && (
        <div className="columns">
          <fieldset>
            <legend>
              {trust
                ? "初回信頼（TOFU）"
                : "変更予定（" + result.changes?.length + " 件）"}
            </legend>
            {trust ? (
              <p>
                未登録のホストです。まだ SSH
                ログインしていません。初回の相手が正しいかは自動判定できません。接続先と指紋を確認し、信頼できる検証環境でのみ進めてください。鍵は最終承認後に保存します。
              </p>
            ) : (
              <>
                <p>
                  {result.reuse
                    ? "登録済みの鍵を使用"
                    : "管理用 SSH　" + result.login + "（sudo）"}{" "}
                  → {result.operator} ／ {result.profile}
                </p>
                <p>
                  直接接続　{result.route}{" "}
                  {result.changes?.includes("profile") && "（Web 専用）"}
                </p>
                <ul>{list(result.changes)}</ul>
                {result.installation !== "RPM 管理" && (
                  <p>
                    Containerlab　{result.installation}。{result.guide}
                  </p>
                )}
                {result.docker !== "導入済み" && (
                  <p>
                    Docker　{result.docker}
                    。導入状況を管理者に確認してください。自動導入は行いません。
                  </p>
                )}
                {!!result.skipped?.length && (
                  <details>
                    <summary>
                      設定済み・省略（{result.skipped.length} 件）
                    </summary>
                    <ul>{list(result.skipped)}</ul>
                  </details>
                )}
                <p>途中で停止した場合、完了した変更は残ります。</p>
              </>
            )}
            <p>
              ホスト鍵　{result.key_type}
              <br />
              <code>{result.fingerprint}</code>
            </p>
          </fieldset>
          <fieldset disabled={disabled}>
            <legend>承認</legend>
            {resume ? (
              <p>
                再読み込みで認証情報を破棄しました。一覧に戻り、登録済みなら「設定変更」、未登録なら「実行サーバーを追加」から再確認してください。
              </p>
            ) : (
              <>
                {checks(result.required || [], approved, setApproved, consent)}
                <p aria-live="polite">
                  {missing.length
                    ? "未承認 " + missing.length + " 件"
                    : "承認済みです。次へ進めます。"}
                </p>
                <Button
                  isDisabled={disabled || !!missing.length}
                  onClick={send}
                >
                  {trust
                    ? "信頼して診断を続ける"
                    : "確認した内容でセットアップを実行"}
                </Button>
              </>
            )}
          </fieldset>
        </div>
      )}
      {step === "done" && result && (
        <fieldset>
          <legend>
            {result.changes?.length === 0
              ? "変更はありません"
              : "セットアップ結果"}
          </legend>
          <p>
            運用ユーザー <b>{result.operator}</b> で再診断しました。作業先は「
            {result.directory}」です。
          </p>
          <p>
            <strong>転送準備　{ready ? "完了" : "要確認"}</strong>
            　／　起動条件　
            {launch ? "権限確認済み（起動試験は未実施）" : "要確認"}
          </p>
          <p>
            Docker　{result.docker}（{result.daemon}）　Containerlab　
            {result.containerlab}
          </p>
          <p>導入状況　{result.installation}</p>
          {launch && (
            <p>
              登録は完了しました。実際に動作を試すには「Linux 2
              台の試験へ」を選びます。 次の画面では 1
              回の承認で、実行環境の確認から Linux 2
              台の起動・疎通確認・停止・撤去まで進みます。
            </p>
          )}
          {!launch && <p>{result.guide}</p>}
          {!launch && (
            <p>
              「詳細・動作試験」で導入手順、所属グループ、起動権限と作業先を確認してください。
            </p>
          )}
          <div className="target">
            <Button onClick={() => leave(false, result.server)}>
              {launch ? "Linux 2 台の試験へ" : "詳細・動作試験を開く"}
            </Button>
            {ready && (
              <Button
                variant="secondary"
                onClick={() => leave(false, result.server, true)}
              >
                Image 配布へ
              </Button>
            )}
          </div>
        </fieldset>
      )}
      {!recovered && ["apply", "trust", "error"].includes(step) && (
        <Button
          isDisabled={disabled}
          variant="secondary"
          onClick={() => leave(true)}
        >
          入力に戻る
        </Button>
      )}
      {!waiting && (
        <Button variant="link" isDisabled={disabled} onClick={() => leave()}>
          一覧に戻る
        </Button>
      )}
    </section>
  );
}
