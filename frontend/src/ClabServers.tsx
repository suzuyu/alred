import { observation, ServerStatus, Status } from "./ClabStatus";
import { ClabRefresh } from "./ClabRefresh";
import { ServerNetworks, networkStatus } from "./LabNetworks";
import { titles } from "./ClabTrial";
import { ClabOnboarding, pendingSetup, projectLabel } from "./ClabOnboarding";
import React, { useEffect, useState } from "react";
import { BastionConnection } from "./BastionConnection";
import { ClabSSH, supportsDirectSetup, type ProbeRoute } from "./ClabSSH";
import { CliCode } from "./OfflineAnalysis";
import { LabTemplates } from "./LabTemplates";
import { initialPlan, type SetupPlan } from "./ClabSetup";
import {
  ClabProbe,
  type FirstDiagnosis,
  ClabEnvironment,
} from "./ClabProbe";
import {
  Alert,
  Button,
  Checkbox,
  Form,
  FormGroup,
  TextInput,
  Title,
} from "@patternfly/react-core";

import { OperatorPolicy, validUser, type Policy } from "./ClabOperator";
import {Profiles,type Profile} from "./LabKind";
type Config = {
  cpu_policy?: {ratio: string; revision: number};
  kind_profiles?:Profile[];
  operator_setup?: Policy;
  name: string;
  transport: string;
  ssh_profile: string | null;
  runtime_root: string;
  docker_endpoint: string;
  allowed_projects: string[];
  enabled: boolean;
  allow_create_root?: boolean;
};
function profileSnapshot(profiles: Profile[] = []) {
  return JSON.stringify(profiles, (_, value) =>
    value && typeof value === "object" && !Array.isArray(value)
      ? Object.fromEntries(Object.keys(value).sort().map(key => [key, value[key]]))
      : value);
}
export type Server = Config & { id: string; revision: number };
const initial = (): Server => ({
  id: "local",
  revision: 0,
  name: "ローカルサーバー",
  transport: "local",
  ssh_profile: null,
  runtime_root: "/srv/alred-labs",
  docker_endpoint: "unix:///var/run/docker.sock",
  allowed_projects: [],
  enabled: true,
});

export function ClabServers({
  busy,
  get,
  change,
  open,
  activeProject,
  initialView,
}: {
  initialView?: { id: string; page: "network" | "diagnosis" | "kind"; nodeImage?: string };
  activeProject: string;
  open: (page: string, server?: string) => void;
  busy: boolean;
  get: (path: string, body?: object) => Promise<any>;
  change: (
    path: string,
    body: object,
    revision: number,
    diagnosis?: object,
  ) => Promise<any>;
}) {
  const [data, setData] = useState<any>(null),
    [draft, setDraft] = useState<Server>(initial);
  const [password, setPassword] = useState(""),
    [reason, setReason] = useState("");
  const [error, setError] = useState(""),
    [message, setMessage] = useState("");
  const [sshRevision, setSshRevision] = useState("");
  const [networkServer, setNetworkServer] = useState(initialView?.page === "network" ? initialView.id : "");
  const [refreshCount, setRefreshCount] = useState(0);
  const [refreshServer, setRefreshServer] = useState<Server>();
  const [notice, setNotice] = useState<{id: string; ok: boolean; text: string}>();
  const [networkVersion, setNetworkVersion] = useState(0);
  function requestRefresh(server: Server) {
    setNotice(undefined);
    setRefreshServer(server);
  }
  async function finishRefresh(state: string, failure: string) {
    if (!refreshServer) return;
    const id = refreshServer.id;
    try {
      const listing = await reload();
      const updated = listing.items.find((item:any) => item.server.id === id);
      const ok = state === "succeeded" && updated?.server.revision === refreshServer.revision &&
        updated.environment_confirmed;
      setNotice({id, ok, text: ok
        ? "状態を再取得しました。" + networkStatus(updated)
        : state === "succeeded" ? "最新の実行環境を確認できません。「詳細・動作試験」で結果を確認してください。"
        : "再取得が完了していません。実行履歴を確認してください。" + failure});
    } catch (e) {
      setNotice({id, ok:false, text:"一覧を更新できません。実行履歴を確認してください。" + (e as Error).message});
    } finally {
      if (id === networkServer) setNetworkVersion(n => n+1);
      if (id === probeServer) setProbeServer("");
      setRefreshServer(undefined);
    }
  }
  function openNetworks(id: string) {
    setUsageId("");
    setTemplateServer("");
    setProbeServer("");
    setNotice(undefined);
    setNetworkServer(networkServer === id ? "" : id);
  }
  const [probeServer, setProbeServer] = useState(initialView?.page === "diagnosis" ? initialView.id : "");
  const [startPlan, setStartPlan] = useState<SetupPlan>();
  const [review, setReview] = useState<{ before: Server; plan: SetupPlan }>();
  const [next, setNext] = useState<{ id: string; plan?: SetupPlan }>();
  const [first, setFirst] = useState<FirstDiagnosis>();
  const [routes, setRoutes] = useState<ProbeRoute[]>([]);
  const [project, setProject] = useState("");
  const [account, setAccount] = useState("clab");
  const [customRoot, setCustomRoot] = useState(false);
  const [enteredConnection, setConnection] = useState<any>(null);
  const ssh = draft.transport === "ssh";
  const projects = (data?.projects || []).filter(
    (p: any) =>
      (draft.allowed_projects.includes("*") ||
        draft.allowed_projects.includes(p.id)) &&
      (!ssh ||
        routes.some(
          (r) =>
            r.profile_id === draft.ssh_profile && r.projects.includes(p.id),
        )),
  );
  const target = projects.some((p: any) => p.id === project)
    ? project
    : ssh && projects.length === 1
      ? projects[0].id
      : "";
  const choices = routes.filter(
    (r) => r.profile_id === draft.ssh_profile && r.projects.includes(target),
  );
  const dedicatedRoute =
    choices.length === 1 && choices[0].dedicatedKey ? choices[0] : undefined;
  const connection = dedicatedRoute
    ? {
        route_id: dedicatedRoute.id,
        method: "stored-key",
        username: "",
        password: "",
        key_passphrase: "",
      }
    : enteredConnection;
  const routeKey = JSON.stringify([target, choices, sshRevision]);
  useEffect(() => {
    setConnection(null);
  }, [routeKey]);
  const [step, setStep] = useState("");
  function openProbe(id: string, plan?: SetupPlan) {
    setNotice(undefined);
    setEditing(false);
    setUsageId("");
    setNetworkServer("");
    setPassword("");
    setReview(undefined);
    setError("");
    setStep("");
    setFirst(undefined);
    setConnection(null);
    setOperatorPlan(undefined);
    setOperatorKey(undefined);
    setProbeServer(id);
    setStartPlan(plan);
    setTemplateServer("");
    setNext(undefined);
    setMessage("");
    requestAnimationFrame(() =>
      document.getElementById("clab-inspection")?.focus(),
    );
  }
  useEffect(() => {
    if (networkServer && data) document.getElementById("network-settings")?.scrollIntoView({block: "start"});
  }, [networkServer, !!data]);
  const [usageId, setUsageId] = useState("");
  const [templateServer, setTemplateServer] = useState("");
  async function reload() {
    const listing = await get("admin/clab-servers");
    setNotice(undefined);
    setData(listing);
    setRefreshCount(n => n+1);
    return listing;
  }
  useEffect(() => {
    let active = true;
    get("admin/clab-servers")
      .then((v) => {
        if (!active) return;
        setData(v);
        if (initialView?.page === "kind") {
          const target = v.items.find((i: any) => i.server.id === initialView.id);
          if (target) editProfiles(target.server, initialView.nodeImage);
          else setError("指定された実行サーバーを確認できません。一覧を更新してください。");
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, []);
  const [operatorPlan, setOperatorPlan] = useState<SetupPlan>();
  const [operatorKey, setOperatorKey] = useState<{
    profile: string;
    ref: string;
  }>();
  const [previousLogin, setPreviousLogin] = useState("");
  const [nodeHint, setNodeHint] = useState("");
  function editProfiles(server: Server, image = "") {
    edit(server);
    setNodeHint(image);
    setDirectId("");
    requestAnimationFrame(() => document.getElementById("kind-profiles")?.focus());
  }
  function edit(
    server: Server,
    operator?: SetupPlan,
    diagnosisProject = "",
    login = "",
    ref?: string,
  ) {
    setNotice(undefined);
    setFirst(undefined);
    setEditing(true);
    setNodeHint("");
    setNetworkServer("");
    setUsageId("");
    setRoutes([]);
    setSshRevision("");
    setPreviousLogin(login);
    // Capture the preference once. Only a permitted route can make it the target.
    const editingSSH = server.revision && server.transport === "ssh" && !operator;
    setProject(diagnosisProject || (editingSSH ? activeProject : ""));
    setConnection(null);
    setCustomRoot(false);
    setAccount(initialPlan(server).username || (server.revision ? "" : "clab"));
    setOperatorKey(
      ref && server.ssh_profile
        ? { profile: server.ssh_profile, ref }
        : undefined,
    );
    setOperatorPlan(operator);
    setProbeServer("");
    setNext(undefined);
    setReview(undefined);
    setTemplateServer("");
    requestAnimationFrame(() =>
      document.getElementById("clab-registration")?.focus(),
    );
    setDraft({ ...server, allowed_projects: [...server.allowed_projects] });
    setPassword("");
    setReason("");
    setMessage("");
    setError("");
  }
  const quick = !review && draft.enabled;
  const operator =
    operatorPlan?.username ?? draft.operator_setup?.username ?? account;
  function suggestedRoot(username: string) {
    if (draft.revision || customRoot) return draft.runtime_root;
    return validUser(username)
      ? "/home/" + username + "/alred-clab"
      : "/srv/alred-labs";
  }
  function connectionProblem() {
    if (!ssh) return;
    if (!projects.length)
      return issue("#clab-ssh-settings", "診断できる Project がありません。SSH 接続先の利用許可とホスト鍵を確認してください。");
    if (!target)
      return issue("#clab-registration-project", "診断に利用する Project を 1 つ選んでください。");
    if (!connection || !choices.some(
      (r) => r.id === connection.route_id && r.methods.includes(connection.method),
    ))
      return issue('#clab-diagnosis select[id$="-route"]', "診断用の SSH 経路と認証方式を選んでください。");
    if (connection.method === "runtime-password") {
      if (!connection.username.trim() || (operatorPlan && connection.username.trim() !== operator))
        return issue('#clab-diagnosis input[id$="-user"]', "診断用の SSH ユーザー名を入力してください。");
      if (!connection.password)
        return issue('#clab-diagnosis input[id$="-password"]', "診断用の SSH パスワードを入力してください。");
    }
    if (operator && !validUser(operator))
      return issue("#clab-diagnosis-user", "診断する運用ユーザー名を確認してください。");
  }
  const connectionIssue = connectionProblem();
  const validConnection = !connectionIssue;
  async function save(diagnose = false) {
    setError("");
    setMessage("");
    setNext(undefined);
    const { id, revision, ...config } = draft;
    if (!config.operator_setup) delete config.operator_setup;
    try {
      const plan: SetupPlan = {
        ...(operatorPlan ?? initialPlan(draft)),
        root: draft.runtime_root,
        ...(ssh
          ? { account: operator ? "existing" : "login", username: operator }
          : {}),
      };
      const reply = await change(
        "admin/clab-servers",
        {
          id,
          revision,
          config,
          current_password: password,
          reason,
          ...(draft.transport === "ssh" && !review && draft.enabled
            ? { ssh_revision: sshRevision }
            : {}),
        },
        revision,
        diagnose
          ? {
              plan: { ...plan, account: "existing", stage: "diagnose" },
              ...(ssh ? { ssh_revision: sshRevision } : {}),
              project_id: target || null,
              bastion: ssh ? connection : null,
              current_password: password,
              reason,
              request_key: crypto.randomUUID().replaceAll("-", ""),
            }
          : undefined,
      );
      const result = diagnose ? reply.server : reply;
      setDraft(result);
      setEditing(false);
      setOperatorPlan(undefined);
      setConnection(null);
      setMessage(diagnose ? "登録は保存済みです。" : "登録を保存しました。");
      setPassword("");
      setReason("");
      let listing;
      try {
        listing = await get("admin/clab-servers");
      } catch (e) {
        setError(
          (diagnose
            ? reply.job
              ? "診断を受け付けました（Job " + reply.job + "）。"
              : "診断の受付を確認できません。"
            : "") +
            "一覧を取得できません。再登録せず、実行履歴と一覧を確認してください。" +
            (e as Error).message,
        );
        return;
      }
      setData(listing);
      const saved = listing.items.find((i: { server: Server }) => i.server.id === id)?.server;
      if (!saved || saved.revision !== result.revision) {
        setError(
          "登録内容が再度変更されました。診断の実行履歴と最新の登録内容を確認してください。",
        );
        return;
      }
      if (profileSnapshot(config.kind_profiles) !== profileSnapshot(saved.kind_profiles)) {
        setMessage("");
        setError("保存後の kind の Image 取得環境が入力内容と一致しません。再登録せず、設定変更で保存内容と実行履歴を確認してください。" +
          (reply.job ? " 診断 Job " + reply.job : ""));
        return;
      }
      if ((saved.cpu_policy?.ratio ?? "2") !== (config.cpu_policy?.ratio ?? "2") ||
          (saved.cpu_policy?.revision ?? 0) !== (result.cpu_policy?.revision ?? 0)) {
        setError("保存後の CPU 許容倍率が一致しません。設定変更から最新の値を確認してください。");
        return;
      }
      const status = result.revision === revision && (result.cpu_policy?.revision ?? 0) !== (config.cpu_policy?.revision ?? 0)
        ? "CPU 許容倍率を保存しました。以前の転送記録から起動前確認をやり直してください。"
        : result.revision === revision
        ? "登録内容に変更はありません。revision を維持しました。"
        : config.kind_profiles?.length
          ? "kind の Image 取得環境を保存し、登録内容の一致を確認しました。"
          : "登録を保存しました。";
      if (diagnose) {
        openProbe(result.id, plan);
        if (reply.job) {
          setFirst({
            job: reply.job,
            project: target,
            reason,
            connection: ssh
              ? {
                  route_id: connection.route_id,
                  username: connection.username,
                  method: connection.method,
                }
              : null,
          });
          setMessage(
            status + "下のサーバー診断で結果を確認してください。",
          );
        } else {
          setMessage("登録は保存済みです。");
          setError(
            "診断の受付を確認できません。実行履歴を確認し、未受付の場合は診断だけを実行してください。" +
              reply.failure,
          );
        }
        return;
      }
      setNext(
        result.enabled
          ? { id: result.id, plan: review?.plan ?? operatorPlan }
          : undefined,
      );
      setMessage(
        review
          ? "実行環境の設定を保存しました。ディレクトリはまだ作成していません。再診断して設定を確認してください。"
          : (result.revision === revision || config.kind_profiles?.length ? status : "実行サーバーを保存しました。") + "登録だけでは接続・起動しません。",
      );
      setReview(undefined);
      requestAnimationFrame(() =>
        document.getElementById("clab-saved")?.focus(),
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPassword("");
      setConnection((v: any) =>
        v ? { ...v, password: "", key_passphrase: "" } : null,
      );
    }
  }
  const text = (key: "id" | "name" | "docker_endpoint", label: string) => (
    <FormGroup label={label} fieldId={`clab-server-${key}`} key={key}>
      <TextInput
        id={`clab-server-${key}`}
        value={draft[key]}
        isDisabled={busy || (key === "id" && draft.revision > 0)}
        onChange={(_, value) => setDraft({ ...draft, [key]: value })}
      />
    </FormGroup>
  );
  const selected = data?.items.find(
    (v: any) =>
      v.server.id ===
      (probeServer || next?.id || (draft.revision ? draft.id : "")),
  );
  const originalProfile =
    operatorPlan &&
    data?.items.find((i: any) => i.server.id === draft.id)?.server.ssh_profile;
  const switching =
    !!operatorPlan &&
    !!draft.ssh_profile &&
    draft.ssh_profile !== originalProfile;
  const showRegistration = !operatorPlan || switching;
  const switchLabel = operator + " に切り替えて再診断";
  const switchHelp = !routes.length
    ? "SSH 接続先の利用許可とホスト鍵の登録状況を確認してください。"
    : !target
      ? "診断に利用する Project を選んでください。"
      : !validConnection
        ? "再診断の SSH 経路と運用ユーザーの認証情報を確認してください。"
        : !password
          ? "現在 Alred にログインしている管理者のパスワードを入力してください。"
          : !reason.trim()
            ? "変更理由を入力してください。"
            : "接続先と作業ディレクトリを確認し、「" +
              switchLabel +
              "」を押してください。";
  function registrationProblem() {
    if (!draft.id) return issue("#clab-server-id", "server ID を入力してください。");
    if (!draft.name) return issue("#clab-server-name", "表示名を入力してください。");
    if (!draft.allowed_projects.length)
      return issue("#clab-server-all-projects", "利用可能な Project を 1 つ以上選んでください。");
    if (ssh && !draft.ssh_profile)
      return issue("#clab-ssh-settings", "SSH 接続先を選ぶか、新しい接続先を保存してください。");
    if (ssh && quick && !sshRevision)
      return issue("#clab-ssh-settings", "登録済みの SSH 接続先と Project の利用許可を確認してください。");
    if (draft.operator_setup) {
      if (!validUser(draft.operator_setup.username))
        return issue("#clab-policy-user", "自動設定を許可するユーザー名を確認してください。");
      if (!draft.operator_setup.actions.length)
        return issue("#clab-policy-enabled", "自動設定の項目を 1 つ以上選ぶか、許可を外してください。");
    }
    if (!draft.runtime_root.trim())
      return issue("#clab-diagnosis-root", "ラボの作業ディレクトリを入力してください。");
    if (!draft.docker_endpoint)
      return issue("#clab-server-docker_endpoint", "詳細設定で Docker の接続先を入力してください。");
  }
  const authIssue = !password
    ? issue("#clab-server-password", "Alred 管理者の現在のパスワードを入力してください。")
    : !reason.trim()
      ? issue("#clab-server-reason", "変更理由を入力してください。")
      : undefined;
  const registrationIssue = registrationProblem();
  const diagnosisIssue = registrationIssue || connectionIssue || authIssue;
  const cannotSave = !!(
    busy || (operatorPlan && draft.ssh_profile === originalProfile) ||
    registrationIssue || authIssue
  );
  const [editing, setEditing] = useState(false);
  const [opening, setOpening] = useState(false);
  const [directId, setDirectId] = useState("");
  const [batch, setBatch] = useState<Server | null | undefined>(() =>
    pendingSetup() ? null : undefined,
  );
  function startBatch(server: Server | null) {
    edit(initial());
    setEditing(false);
    setDirectId(server?.id || "");
    setBatch(server);
  }
  async function configure(server: Server) {
    let direct = false;
    if (
      server.enabled &&
      server.transport === "ssh" &&
      server.ssh_profile &&
      /^\/home\/[^/]+\/[^/]+$/.test(server.runtime_root)
    ) {
      setOpening(true);
      try {
        direct = await supportsDirectSetup(
          get,
          server.ssh_profile,
          !!server.operator_setup?.actions.includes("key"),
        );
      } catch (e) {
        // The detailed editor also reports definition errors and allows a local edit.
        edit(server);
        setDirectId("");
        setError((e as Error).message);
        return;
      } finally {
        setOpening(false);
      }
    }
    if (direct) startBatch(server);
    else {
      setDirectId("");
      edit(server);
    }
  }
  function changeTransport(
    value: string,
    transport: string,
    original: Server | null,
  ) {
    if (transport === "direct") return startBatch(original);
    setBatch(undefined);
    if (original?.transport === transport) return edit(original);
    const local = transport === "local";
    const current = value === "direct" ? original || initial() : draft;
    const next: Server = {
      ...current,
      transport,
      operator_setup: undefined,
      ssh_profile: local ? null : "",
      allow_create_root: false,
    };
    if (!next.revision) {
      next.runtime_root = local
        ? initial().runtime_root
        : "/home/clab/alred-clab";
      if (current.name === initial().name || current.name === "外部サーバー")
        next.name = local ? initial().name : "外部サーバー";
      if (!current.id || current.id === "local")
        next.id =
          local &&
          !data.items.some((i: { server: Server }) => i.server.id === "local")
            ? "local"
            : "";
    }
    edit(next);
  }
  function modes(value: string, original: Server | null, locked: boolean) {
    return (
      <div className="clab-mode">
        <label htmlFor="clab-server-transport">接続方式</label>
        <select
          id="clab-server-transport"
          value={value}
          disabled={locked}
          onChange={(event) =>
            changeTransport(value, event.target.value, original)
          }
        >
          {(!original || original.id === directId) && (
            <option value="direct">SSH 直接接続（一括セットアップ）</option>
          )}
          <option value="local">ローカルサーバー</option>
          <option value="ssh">
            SSH 詳細設定（踏み台・登録済み接続先など）
          </option>
        </select>
        <small>
          {value === "direct"
            ? "接続先の個別指定・登録のみ・CLI は「SSH 詳細設定」を選びます。"
            : value === "ssh"
              ? "ここでは SSH 経路の利用範囲は自動で変更されません。"
              : "Alred と同じサーバーを使います。"}{" "}
          切り替えると未保存の入力や確認内容はリセットされます。
        </small>
      </div>
    );
  }
  if (batch !== undefined && data)
    return (
      <ClabOnboarding
        server={batch}
        modeSelector={(locked) => modes("direct", batch, locked)}
        ids={data.items.map((item: { server: Server }) => item.server.id)}
        projects={data.projects}
        active={activeProject}
        get={get}
        change={change}
        busy={busy}
        close={(id, images) => {
          setBatch(undefined);
          reload().catch((e) => setError(e.message));
          if (images) open("clab-images", id);
          else if (id) openProbe(id);
        }}
      />
    );
  return (
    <section className="clab-servers">
      <Title headingLevel="h1">Containerlab 実行サーバー</Title>
      {!editing && !probeServer && data && (
        <Button
          variant={next ? "secondary" : "primary"}
          isDisabled={busy || opening}
          onClick={() => startBatch(null)}
        >
          実行サーバーを追加
        </Button>
      )}
      {error && <Alert isInline variant="danger" title={error} />}
      {message && (
        <div id="clab-saved" tabIndex={-1}>
          <Alert isInline variant="success" title={message} />
          {next && (
            <Button
              isDisabled={busy || opening}
              onClick={() => openProbe(next.id, next.plan)}
            >
              サーバー診断へ進む
            </Button>
          )}
        </div>
      )}
      {data && (
        <>
          {refreshServer && <ClabRefresh server={refreshServer} projects={data.projects}
            activeProject={activeProject} get={get} change={change}
            networkOpen={networkServer === refreshServer.id}
            close={()=>setRefreshServer(undefined)} completed={finishRefresh}/>}
          {notice && <Alert isInline variant={notice.ok ? "success" : "warning"}
            title={notice.id + "　" + notice.text} />}
          {!editing && data.items.length > 0 && (
            <div className="clab-list-wrap">
              <table
                className="pf-v6-c-table pf-m-compact clab-list"
                aria-label="Containerlab 実行サーバー一覧"
              >
                <thead>
                  <tr>
                    {[
                      "ID / 名前",
                      "接続方式",
                      "利用可能 Project",
                      "状態",
                      "総合状態（前回の診断）",
                      "操作",
                    ].map((h) => (
                      <th key={h}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((item: any) => (
                    <tr key={item.server.id}>
                      <td data-label="ID / 名前">
                        <strong>{item.server.id}</strong>
                        {item.server.name !== item.server.id && (
                          <div>{item.server.name}</div>
                        )}
                      </td>
                      <td data-label="接続方式">
                        {item.server.transport === "local"
                          ? "ローカル"
                          : `SSH: ${item.server.ssh_profile}`}
                      </td>
                      <td data-label="利用可能 Project">
                        {item.server.allowed_projects
                          .map((p: string) =>
                            p === "*"
                              ? "すべて"
                              : projectLabel(data.projects, p),
                          )
                          .join(", ")}
                      </td>
                      <td data-label="状態">
                        {item.server.enabled ? "有効" : "無効"} /{" "}
                        <span className="clab-revision">
                          revision {item.server.revision}
                        </span>
                      </td>
                      <td data-label="総合状態（前回の診断）">
                        <Status item={item} step={item.server.id === probeServer ? step : ""} />
                        <div><small>{networkStatus(item)}</small></div>
                        {item.trial_passes?.map((v: any) =>
                          v.pattern === "linux" &&
                          !v.stale &&
                          v.project === item.smoke_pass?.project ? null : (
                            <div key={v.pattern + v.project}>
                              <b>
                                {titles[v.pattern]}　
                                {v.stale ? "再試験を推奨" : "合格"}
                              </b>
                              　{projectLabel(data.projects, v.project)}{" "}
                              <small>
                                {new Date(v.at).toLocaleString("ja-JP")}
                              </small>
                            </div>
                          ),
                        )}
                        {item.smoke_pass && (
                          <div>
                            <strong>動作試験合格</strong>　
                            {projectLabel(
                              data.projects,
                              item.smoke_pass.project,
                            )}
                            <br />
                            <small>
                              {new Date(item.smoke_pass.at).toLocaleString(
                                "ja-JP",
                              )}
                            </small>
                          </div>
                        )}
                      </td>
                      <td data-label="操作">
                        <Button variant="secondary" size="sm"
                          isDisabled={busy || opening || !item.server.enabled || item.latest?.state === "RUNNING"}
                          aria-label={item.server.id + " の状態を再取得"}
                          onClick={()=>requestRefresh(item.server)}>状態を再取得</Button>
                        <Button
                          variant="link"
                          isDisabled={busy || opening}
                          aria-label={item.server.id + " の利用状況"}
                          aria-expanded={usageId === item.server.id}
                          onClick={() => {
                            setTemplateServer("");
                            setNetworkServer("");
                            setProbeServer("");
                            setUsageId(
                              usageId === item.server.id ? "" : item.server.id,
                            );
                            requestAnimationFrame(() =>
                              document.getElementById("server-usage")?.focus(),
                            );
                          }}
                        >
                          利用状況
                        </Button>
                        <Button
                          variant="link"
                          isDisabled={busy || opening}
                          onClick={() => configure(item.server)}
                          aria-label={item.server.id + " の設定変更"}
                        >
                          設定変更
                        </Button>
                        <Button
                          variant="link"
                          isDisabled={busy || opening}
                          onClick={() => openProbe(item.server.id)}
                          aria-label={`${item.server.name} の詳細・動作試験`}
                        >
                          詳細・動作試験
                        </Button>
                        <Button variant="link" isDisabled={busy || opening} aria-label={item.server.id + " の管理ネットワーク"}
                          aria-expanded={networkServer === item.server.id}
                          onClick={() => openNetworks(item.server.id)}>
                          管理ネットワーク
                        </Button>
                        <Button variant="link" isDisabled={busy || opening} aria-label={item.server.id+" の Image 取得環境"} onClick={() => editProfiles(item.server)}>Image 取得環境</Button>
                        <details>
                          <summary>その他</summary>
                          <Button
                            variant="link"
                            isDisabled={busy || opening}
                            onClick={() => {
                              setUsageId("");
                              setProbeServer("");
                              setNetworkServer("");
                              setTemplateServer(item.server.id);
                              requestAnimationFrame(() =>
                                document
                                  .getElementById("clab-templates")
                                  ?.focus(),
                              );
                            }}
                            aria-label={`${item.server.name} の変換テンプレート`}
                          >
                            変換テンプレート
                          </Button>
                        </details>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {networkServer && <ServerNetworks key={networkServer + ":" + networkVersion}
            item={data.items.find((v:any)=>v.server.id===networkServer)}
            refresh={requestRefresh} id={networkServer} get={get} change={change} close={() => setNetworkServer("")} />}
          {data.items
            .filter((item: any) => item.server.id === usageId)
            .map((item: any) => {
              const scopes: string[] = item.server.allowed_projects;
              const all = scopes.includes("*");
              const projects = all
                ? data.projects.map((p: { id: string }) => p.id)
                : scopes;
              const counts = new Map<string, number>();
              for (const lab of item.labs ?? []) {
                counts.set(lab.scope, (counts.get(lab.scope) ?? 0) + 1);
              }
              return (
                <section
                  key={usageId}
                  id="server-usage"
                  className="usage-panel"
                  tabIndex={-1}
                >
                  <Title headingLevel="h2">{usageId} の利用状況</Title>
                  <ServerStatus key={refreshCount + ":" + item.server.revision + ":" + item.latest?.id}
                    item={item} get={get} disabled={busy || opening}
                    diagnose={()=>openProbe(usageId)} network={()=>openNetworks(usageId)}
                    images={()=>open("clab-images", usageId)} />
                  <div>
                    <strong>
                      利用可能な Project{"　"}
                      {all
                        ? "すべて（今後作成する Project を含む）"
                        : projects.length + " 件"}
                    </strong>
                    <ul>
                      {projects.map((id: string) => (
                        <li key={id}>
                          {projectLabel(data.projects, id)}{"　"}
                          {item.usage_error
                            ? "管理記録を確認できません"
                            : "未撤去の管理ラボ " +
                              (counts.get(id) ?? 0) +
                              " 件"}
                        </li>
                      ))}
                    </ul>
                  </div>
                  <p>
                    管理ラボの保存済み記録です。各 Project の稼働照会で
                    CPU・メモリ使用量を更新できます。
                  </p>
                  {item.usage_error && (
                    <Alert
                      variant="warning"
                      isInline
                      title={item.usage_error}
                    />
                  )}
                  {item.labs?.length ? (
                    <>
                      <Alert
                        variant="warning"
                        isInline
                        title="未撤去のラボがあります。登録変更の前に元の Project で稼働状況を確認し、撤去してください。"
                      />
                      <ul>
                        {item.labs.map((lab: any, i: number) => {
                          const obs = lab.observation;
                          return (
                            <li key={i}>
                              <strong>
                                {lab.scope
                                  ? projectLabel(data.projects, lab.scope)
                                  : "Project 照合不能"}
                              </strong>
                              {" ／ "}
                              {lab.lab}
                              {" ／ "}
                              {lab.instance}
                              <p>
                                {obs
                                  ? new Date(obs.at * 1000).toLocaleString() +
                                    " 時点　稼働 " +
                                    obs.running +
                                    " / " +
                                    obs.total +
                                    " 台"
                                  : "未撤去・稼働状態は要確認"}
                              </p>
                              {obs?.usage?.length ? (
                                obs.usage.map((u: any, n: number) => (
                                  <p key={n}>
                                    コンテナ {n + 1}　CPU {u.cpu} ／ メモリ{" "}
                                    {u.memory}
                                  </p>
                                ))
                              ) : (
                                <p>CPU・メモリ使用量　未取得</p>
                              )}
                            </li>
                          );
                        })}
                      </ul>
                    </>
                  ) : (
                    !item.usage_error && (
                      <p>未撤去の管理ラボの記録はありません。</p>
                    )
                  )}
                  <div className="clab-status-actions">
                    {item.server.enabled && item.server.transport === "ssh" && (
                      <Button
                        isDisabled={
                          busy ||
                          opening ||
                          !!item.usage_error ||
                          !!item.labs?.length
                        }
                        onClick={() => configure(item.server)}
                      >
                        利用する Project を変更
                      </Button>
                    )}
                    <Button
                      variant="secondary"
                      onClick={() => reload().catch((e) => setError(e.message))}
                    >
                      記録を再読込
                    </Button>
                    <Button
                      variant="link"
                      isDisabled={opening}
                      onClick={() => setUsageId("")}
                    >
                      閉じる
                    </Button>
                  </div>
                </section>
              );
            })}
          {templateServer && (
            <section id="clab-templates" tabIndex={-1}>
              <LabTemplates
                key={templateServer}
                server={templateServer}
                get={get}
                change={change}
              />
            </section>
          )}
          {!editing && !data.items.length && <p>実行サーバーは未登録です。</p>}
          {data.items
            .filter((item: any) => item.server.id === probeServer)
            .map((item: any) => (
              <section
                id="clab-inspection"
                tabIndex={-1}
                key={
                  item.server.id +
                  ":" +
                  item.server.revision +
                  ":" +
                  !!startPlan
                }
              >
                <ClabProbe
                  server={item.server}
                  projects={data.projects}
                  busy={busy}
                  get={get}
                  change={change}
                  refreshed={reload}
                  item={item}
                  open={(page) => open(page, item.server.id)}
                  activeProject={activeProject}
                  editSSH={(plan, project, login, ref) =>
                    edit(item.server, plan, project, login, ref)
                  }
                  startPlan={startPlan}
                  onStep={setStep}
                  first={first}
                  adopt={(path, allow, plan) => {
                    edit({
                      ...item.server,
                      runtime_root: path,
                      allow_create_root: allow,
                    });
                    setReview({ before: item.server, plan });
                  }}
                />
                <ClabEnvironment item={item} />
                <Button variant="link" onClick={() => setProbeServer("")}>
                  環境確認を閉じる
                </Button>
              </section>
            ))}
          {editing && !probeServer && (
            <section
              id="clab-registration"
              className={operatorPlan ? "clab-switch" : undefined}
              tabIndex={-1}
            >
              {!review && !operatorPlan && (
                <Button
                  variant="link"
                  isDisabled={busy}
                  onClick={() => {
                    edit(initial());
                    setEditing(false);
                  }}
                >
                  一覧に戻る
                </Button>
              )}
              <Title headingLevel="h2">
                {operatorPlan
                  ? draft.name + " の SSH 接続を切り替え"
                  : review
                    ? "実行環境の設定を確認"
                    : draft.revision
                      ? draft.name + " の設定変更"
                      : "実行サーバーを追加"}
              </Title>
              <Form onSubmit={(e) => e.preventDefault()}>
                {review ? (
                  <div className="clab-workspace">
                    <strong>
                      {draft.name}（{draft.id}）
                    </strong>
                    <p>
                      ラボの作業ディレクトリ　{review.before.runtime_root} →{" "}
                      {draft.runtime_root}
                    </p>
                    <p>
                      ディレクトリの作成許可　
                      {review.before.allow_create_root
                        ? "許可"
                        : "不許可"} →{" "}
                      {draft.allow_create_root ? "許可" : "不許可"}
                    </p>
                    <p>
                      保存後に再診断してください。ファイルの移動やディレクトリの作成は行いません。
                    </p>
                    <Button
                      variant="link"
                      isDisabled={busy}
                      onClick={() => {
                        edit(review.before);
                        openProbe(review.before.id, review.plan);
                      }}
                    >
                      変更を破棄して診断に戻る
                    </Button>
                  </div>
                ) : (
                  <>
                    {operatorPlan ? (
                      <div>
                        <ol
                          className="clab-steps"
                          aria-label="SSH 接続の切り替え手順"
                        >
                          <li aria-current={!switching ? "step" : undefined}>
                            1　{operator} の接続先を用意
                          </li>
                          <li aria-current={switching ? "step" : undefined}>
                            2　切り替えて再診断
                          </li>
                        </ol>
                        <p>
                          現在の接続　<strong>{previousLogin}</strong>（
                          {originalProfile}） → 運用ユーザー{" "}
                          <strong>{operator}</strong>
                          {switching && "（" + draft.ssh_profile + "）"}
                        </p>
                        {switching && (
                          <p>
                            実行サーバーはまだ切り替わっていません。切り替えると自動設定と作業ディレクトリの作成許可を解除します。
                          </p>
                        )}
                      </div>
                    ) : (
                      <>
                        {modes(
                          draft.transport,
                          draft.revision ? selected.server : null,
                          busy,
                        )}
                        {text("id", "server ID")}
                        {text("name", "表示名")}
                        <FormGroup label="利用可能 Project">
                          <Checkbox
                            id="clab-server-all-projects"
                            label="すべての Project（今後作成する Project を含む）"
                            isDisabled={busy}
                            isChecked={draft.allowed_projects.includes("*")}
                            onChange={(_, checked) =>
                              setDraft({
                                ...draft,
                                allowed_projects: checked ? ["*"] : [],
                              })
                            }
                          />
                          {!draft.allowed_projects.includes("*") &&
                            data.projects.map((p: any) => (
                              <Checkbox
                                key={p.id}
                                id={`clab-server-project-${p.id}`}
                                label={p.name}
                                isDisabled={busy}
                                isChecked={draft.allowed_projects.includes(
                                  p.id,
                                )}
                                onChange={(_, checked) =>
                                  setDraft({
                                    ...draft,
                                    allowed_projects: checked
                                      ? [...draft.allowed_projects, p.id]
                                      : draft.allowed_projects.filter(
                                          (id) => id !== p.id,
                                        ),
                                  })
                                }
                              />
                            ))}
                        </FormGroup>
                      </>
                    )}
                    {draft.transport === "ssh" && (
                      <ClabSSH
                        key={
                          draft.revision
                            ? draft.id +
                              ":" +
                              draft.revision +
                              ":" +
                              !!operatorPlan
                            : "new"
                        }
                        operator={operatorPlan?.username}
                        operatorKey={operatorKey}
                        switching={switching}
                        diagnosisProject={operatorPlan ? project : undefined}
                        serverId={draft.id}
                        selected={draft.ssh_profile || ""}
                        projects={data.projects}
                        allowed={draft.allowed_projects}
                        request={get}
                        choose={(id) => {
                          setPassword("");
                          setConnection(null);
                          setRoutes([]);
                          setSshRevision("");
                          setDraft((old) => ({
                            ...old,
                            ssh_profile: id,
                            runtime_root: suggestedRoot(account),
                            operator_setup: undefined,
                            allow_create_root: false,
                          }));
                        }}
                        onReady={setSshRevision}
                        onRoutes={setRoutes}
                      />
                    )}
                    {!operatorPlan && (
                      <>
                        {draft.transport === "ssh" && (
                          <OperatorPolicy
                            policy={draft.operator_setup}
                            change={(policy) =>
                              setDraft({
                                ...draft,
                                operator_setup: policy,
                                runtime_root: suggestedRoot(
                                  policy?.username ?? account,
                                ),
                              })
                            }
                          />
                        )}
                        <fieldset className="clab-setup" disabled={busy}>
                          <legend>リソース管理</legend>
                          <label>CPU オーバーコミット許容倍率{" "}
                            <select value={draft.cpu_policy?.ratio ?? "2"}
                              onChange={e => setDraft({...draft, cpu_policy: {
                                ratio: e.target.value, revision: draft.cpu_policy?.revision ?? 0,
                              }})}>
                              {["1", "1.25", "1.5", "2", "2.5", "3", "4"].map(r =>
                                <option key={r} value={r}>{r.includes(".") ? r : r + ".0"} 倍{r === "2" ? "（既定）" : r === "1" ? "（通常は超過なし）" : ""}</option>)}
                            </select>
                          </label>
                          <p>空き vCPU に倍率を掛けた上限までは注意表示で起動できます。上限を超える場合は、最大 4 倍まで管理者の特別許可が必要です。</p>
                          <p>倍率だけの変更は「診断せずに保存」で更新できます。再転送は不要です。起動前確認はやり直してください。</p>
                        </fieldset>
                        <Profiles
                          snapshot={observationForDraft(data.items, draft)}
                          saved={selected?.server.kind_profiles}
                          nodeHint={nodeHint}
                          value={draft.kind_profiles??[]} projects={data.projects} disabled={busy} change={kind_profiles=>setDraft({...draft,kind_profiles})}/>
                        <Checkbox
                          id="clab-server-enabled"
                          label="利用を許可する"
                          isDisabled={busy}
                          isChecked={draft.enabled}
                          onChange={(_, checked) =>
                            setDraft({ ...draft, enabled: checked })
                          }
                        />
                      </>
                    )}
                    {quick && showRegistration && (
                      <fieldset id="clab-diagnosis" className="clab-setup" disabled={busy}>
                        <legend>
                          {switching
                            ? operator + " での再診断"
                            : draft.revision
                              ? "更新して再診断する場合"
                              : "登録して診断する場合"}
                        </legend>
                        <p>
                          {switching ? (
                            <>
                              作業ディレクトリ <code>{draft.runtime_root}</code>
                              （変更なし）
                            </>
                          ) : (
                            "管理者のパスワードと理由は登録と診断の両方に使います。ユーザー・権限・作業先は変更しません。"
                          )}
                        </p>
                        <div className="composition-fields">
                          {!operatorPlan && (
                            <label>
                              ラボの作業ディレクトリ（絶対パス）
                              <input
                                id="clab-diagnosis-root"
                                value={draft.runtime_root}
                                style={{ width: "100%" }}
                                readOnly={!!draft.revision}
                                onChange={(e) => {
                                  setCustomRoot(true);
                                  setDraft({
                                    ...draft,
                                    runtime_root: e.target.value,
                                    allow_create_root: false,
                                  });
                                }}
                              />
                            </label>
                          )}
                          {ssh && !operatorPlan && !draft.operator_setup && (
                            <label>
                              診断する運用ユーザー（空欄で SSH
                              ログインユーザー）
                              <input
                                id="clab-diagnosis-user"
                                value={account}
                                maxLength={32}
                                onChange={(e) => {
                                  const name = e.target.value;
                                  setDraft({
                                    ...draft,
                                    runtime_root: suggestedRoot(name),
                                  });
                                  setAccount(name);
                                }}
                              />
                            </label>
                          )}
                          <label htmlFor="clab-registration-project">
                            診断に利用する Project
                            <select
                              id="clab-registration-project"
                              aria-required={ssh}
                              value={target}
                              onChange={(e) => setProject(e.target.value)}
                            >
                              <option value="">
                                {ssh ? "選択してください" : "指定なし"}
                              </option>
                              {projects.map((p: any) => (
                                <option key={p.id} value={p.id}>
                                  {p.name}
                                </option>
                              ))}
                            </select>
                          </label>
                        </div>
                        {ssh && !operatorPlan && (
                          <p>診断には選択した Project の SSH 経路を使います。ここでの選択はサーバーや Image の利用許可に影響しません。</p>
                        )}
                        {!!draft.revision && !operatorPlan && (
                          <p>作業先は「詳細・動作試験」で変更できます。</p>
                        )}
                        {draft.operator_setup && (
                          <p>
                            上で許可した項目を診断後の候補にします。設定済みの項目を外し、残りは変更前に確認します。
                          </p>
                        )}
                        {ssh &&
                          (dedicatedRoute ? (
                            <p>
                              再診断 SSH 経路{" "}
                              <strong>{dedicatedRoute.id}</strong>（{operator}{" "}
                              の専用鍵を使用）
                            </p>
                          ) : choices.length ? (
                            <BastionConnection
                              key={routeKey}
                              project={target}
                              scope=""
                              purpose="server"
                              labelOverride={
                                draft.revision ? "再診断 SSH" : "初回 SSH"
                              }
                              request={async () => ({ items: choices })}
                              routesPath="registration"
                              selectOnlyRoute
                              value={connection}
                              onChange={setConnection}
                            />
                          ) : operatorPlan ? null : (
                            <p>
                              {projects.length > 0
                                ? "診断に利用する Project を選ぶと SSH 経路を表示します。"
                                : "利用可能な Project、SSH 接続先とホスト鍵を確認してください。登録だけで先に進むこともできます。"}
                            </p>
                          ))}
                      </fieldset>
                    )}
                    {!operatorPlan && (
                      <details
                        key={draft.id + ":" + draft.revision}
                        className="clab-advanced"
                      >
                        <summary>詳細設定</summary>
                        {text("docker_endpoint", "Docker の接続先")}
                        <p>
                          実行サーバー内で Docker と通信する Unix
                          ソケットです。通常は既定値のままで、Docker
                          の導入前でも登録できます。
                        </p>
                        <p>
                          ラボの作業ディレクトリ　
                          <code>{draft.runtime_root}</code>
                        </p>
                        <p>
                          生成した構成ファイルの転送先です。「詳細・動作試験」で変更できます。
                        </p>
                        {draft.allow_create_root && (
                          <Button
                            variant="secondary"
                            isDisabled={busy}
                            onClick={() =>
                              setDraft({ ...draft, allow_create_root: false })
                            }
                          >
                            作成許可を取り消す（保存時に反映）
                          </Button>
                        )}
                      </details>
                    )}
                  </>
                )}
                {showRegistration && (
                  <>
                    <FormGroup
                      label={
                        switching
                          ? "Alred 管理者のパスワード（接続の切り替え）"
                          : "Alred 管理者の現在のパスワード"
                      }
                      fieldId="clab-server-password"
                    >
                      <TextInput
                        id="clab-server-password"
                        type="password"
                        autoComplete="current-password"
                        value={password}
                        isDisabled={busy}
                        onChange={(_, value) => setPassword(value)}
                      />
                    </FormGroup>
                    {ssh && (
                      <small>
                        Alred のログインパスワードを使います。SSH
                        接続先には送信しません。
                      </small>
                    )}
                    <FormGroup label="変更理由" fieldId="clab-server-reason">
                      <TextInput
                        id="clab-server-reason"
                        value={reason}
                        isDisabled={busy}
                        onChange={(_, value) => setReason(value)}
                      />
                    </FormGroup>
                    {switching && (
                      <strong role="status">
                        {busy ? "切り替えと再診断を処理中です。" : switchHelp}
                      </strong>
                    )}
                    {quick && !operatorPlan && (
                      <div id="clab-diagnosis-help" role="status">
                        {!busy && diagnosisIssue && (
                          <>
                            <strong>{diagnosisIssue.message}</strong>
                            <Button variant="link" onClick={() => focusRegistrationField(diagnosisIssue.selector)}>
                              入力欄へ移動
                            </Button>
                            {!registrationIssue && connectionIssue && (
                              <p>保存だけ行う場合は「診断せずに保存」を開いてください。</p>
                            )}
                          </>
                        )}
                      </div>
                    )}
                    {quick && (
                      <Button
                        isDisabled={cannotSave || !validConnection}
                        aria-describedby={operatorPlan ? undefined : "clab-diagnosis-help"}
                        onClick={() => save(true)}
                      >
                        {switching
                          ? switchLabel
                          : draft.revision
                            ? "更新して再診断"
                            : "登録して診断"}
                      </Button>
                    )}
                    {!operatorPlan &&
                      (quick ? (
                        <details className="clab-advanced">
                          <summary>
                            診断せずに保存（登録のみ・更新のみ）
                          </summary>
                          <p>
                            実行サーバーの登録だけを保存します。接続や診断は行いません。
                          </p>
                          <Button
                            variant="secondary"
                            isDisabled={cannotSave}
                            onClick={() => save()}
                          >
                            登録・更新
                          </Button>
                        </details>
                      ) : (
                        <Button
                          variant="primary"
                          isLoading={busy}
                          isDisabled={cannotSave}
                          onClick={() => save()}
                        >
                          {review ? "実行環境の設定を保存" : "登録・更新"}
                        </Button>
                      ))}
                  </>
                )}
                {operatorPlan && (
                  <Button
                    variant="link"
                    isDisabled={busy}
                    onClick={() => {
                      edit(selected.server);
                      openProbe(selected.server.id, operatorPlan);
                    }}
                  >
                    切り替えずに診断に戻る
                  </Button>
                )}
              </Form>
              {!operatorPlan && data?.store_path && (
                <details className="clab-advanced">
                  <summary>登録定義と同等の CLI</summary>
                  <Button
                    variant="link"
                    onClick={() => {
                      const { id, revision, ...config } = draft;
                      const url = URL.createObjectURL(
                        new Blob([JSON.stringify(config, null, 2)], {
                          type: "application/json",
                        }),
                      );
                      const anchor = document.createElement("a");
                      anchor.href = url;
                      anchor.download = "clab-server.json";
                      anchor.click();
                      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
                    }}
                  >
                    登録定義を取得
                  </Button>
                  <p>
                    {draft.transport === "ssh" &&
                      "SSH 接続先と経路の定義は別途必要です。"}
                    同等の CLI：取得した clab-server.json を実行 directory
                    へ配置してください。登録だけでは接続しません。
                  </p>
                  <CliCode
                    label="実行サーバー登録の CLI"
                    code={[
                      "alred",
                      "clab-server",
                      "registry",
                      "--store",
                      data.store_path,
                      "--id",
                      draft.id,
                      "--server-config",
                      "clab-server.json",
                      "--revision",
                      String(draft.revision),
                    ]
                      .map((v) =>
                        /^[A-Za-z0-9_./:=+-]+$/.test(String(v))
                          ? String(v)
                          : "'" + String(v).replaceAll("'", "'\\''") + "'",
                      )
                      .join(" ")}
                  />
                </details>
              )}
            </section>
          )}
        </>
      )}
    </section>
  );
}

function issue(selector: string, message: string) {
  return { selector, message };
}

function focusRegistrationField(selector: string) {
  const form = document.getElementById("clab-registration");
  const field = form?.querySelector<HTMLElement>(selector);
  const details = field?.closest("details");
  if (details) details.open = true;
  field?.focus({ preventScroll: true });
  field?.scrollIntoView({ block: "center" });
}

function observationForDraft(items: any[], server: Server) {
  const item = items.find(({ server: saved }) =>
    saved.id === server.id && saved.revision === server.revision &&
    saved.transport === server.transport && saved.ssh_profile === server.ssh_profile &&
    saved.docker_endpoint === server.docker_endpoint,
  );
  return item && observation(item);
}
