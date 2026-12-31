import {WaitingProvider} from "./waiting/Waiting";
import {WaitingSettings} from "./waiting/Settings";
import {ActivityCenter, type Activity} from "./ActivityCenter";
import type { CollectionDraft } from "./CollectionAssist";
import {LatestInspection} from "./InspectionVerdicts";
import { WorkPolicy } from "./WorkPolicy";
import { OverlayWorkspace } from "./OverlayWorkspace";
import { overlayWorkId } from "./overlayWorkNavigation";
import { defaultBranding, applyFavicon } from "./Branding";
import { ResourceAllocation } from "./ResourceAllocation";
import { TopologyPage } from "./TopologyPage";
import { OverlayWorkflows } from "./OverlayWorkflows";
import { OverlayPlans } from "./OverlayPlans";
import { EvidenceImport } from "./EvidenceImport";
import { DirectChanges } from "./DirectChanges";
import { OverlayDiagnostics } from "./OverlayDiagnostics";
import { LogDiagnostics } from "./LogDiagnostics";
import { AiManagement, useAiAccess } from "./AiManagement";
import { ManualHelp } from "./ManualHelp";
import { ChatContext, useChatPanel } from "./AiChat";
import { RuleManagement, SavedResults } from "./SavedResults";
import { DefinitionEditor } from "./DefinitionEditor";
import { DeviceAccess } from "./DeviceAccess";
import { DownloadSettings } from "./DownloadSettings";
import { StorageManagement } from "./StorageManagement";
import { JobArtifacts } from "./JobArtifacts";
import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Form,
  FormGroup,
  TextInput,
  Title,
  Nav,
  NavList,
  NavItem,
  NavExpandable,
  Masthead,
  MastheadMain,
  MastheadContent,
  FormSelect,
  FormSelectOption,
} from "@patternfly/react-core";
import "@patternfly/react-core/dist/styles/base.css";
import "./style.css";
import "@patternfly/chatbot/dist/css/main.css";
import "./ai.css";
import { AppearanceMenu, useAppearance } from "./Appearance";
import { AccountMenu } from "./AccountMenu";
import { Accounts } from "./Accounts";
import { ProjectInventory } from "./ProjectInventory";
import { Jobs } from "./Jobs";
import { OfflineAnalysis } from "./OfflineAnalysis";
import { RuntimeLocks } from "./RuntimeLocks";
import { DisplaySettings } from "./DisplaySettings";
import { DataDownloads } from "./DataDownloads";
import { RolePolicy } from "./RolePolicy";
import { BatchAccess } from "./BatchAccess";
import { SyslogSettings } from "./SyslogSettings";
import { ClabImages } from "./ClabImages";
import { Backups } from "./Backups";
import {TemplateAdmin} from "./LabFeatures";
import { LabResources } from "./LabResources";
import { ClabServers } from "./ClabServers";
import { LabCreate } from "./LabCreate";
import { RelatedLabs } from "./VirtualLabs";
import { labBackends, LabNavigation, type LabRoute } from "./LabNavigation";
import { LabProjectPlan } from "./LabProjectPlan";
import { LabEndpoints } from "./LabEndpoints";
import { APIReference } from "./APIReference";
import { AuditSettings } from "./AuditSettings";
import { AuditLog } from "./AuditLog";
import { ProjectChangeNotice } from "./ReferenceChanges";
import { IAMPanel, type IAMPage } from "./IAM";
import { apiContract, readAPIResponse, type APIError } from "./api-response";
type User = {
  username: string;
  system_admin: boolean;
  temporary_analysis: boolean;
  must_change_password: boolean;
  idle_expires_at: string;
  expires_at: string;
};
type Scope = {
  environment?: string | null;
  reference_only?: boolean;
  id: string;
  name: string;
  kind: string;
  parent: string | null;
  roles: string[];
  navigation_only: boolean;
};
const roleNames: Record<string, string> = {
  owner: "オーナー",
  administrator: "管理者",
  editor: "編集者",
  viewer: "閲覧者",
  browser: "参照者",
};
function App() {
  const [runtimeInfo, setRuntimeInfo] = useState({
    ui_contract: "",
    runtime_kind: "",
  });
  const [notification, setNotification] = useState<Activity>();
  const sessionGeneration = useRef(0);
  const pendingReauthentication = useRef(0);
  const [reauthenticating, setReauthenticating] = useState(false);
  const incompatible = useRef("");
  const [compatibilityError, setCompatibilityError] = useState<APIError | null>(null);
  const [user, setUser] = useState<User | null>(null),
    [csrf, setCsrf] = useState(""),
    [ready, setReady] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  const [name, setName] = useState(""),
    [password, setPassword] = useState(""),
    [next, setNext] = useState(""),
    [confirm, setConfirm] = useState("");
  const [locationSeed, setLocationSeed] = useState<{
    project: string;
    scope: string;
    job: string;
  } | null>(null);
  const [overlaySeed, setOverlaySeed] = useState<{
    project: string;
    scope: string;
    id: string;
    phase: string;
  } | null>(null);
  const [fromBackup, setFromBackup] = useState(false);
  const [page, setPage] = useState("overview"),
    [menu, setMenu] = useState(
      () => window.matchMedia("(min-width: 961px)").matches,
    ),
    [scopes, setScopes] = useState<Scope[]>([]),
    [project, setProject] = useState(""),
    [infra, setInfra] = useState(""),
    [fabric, setFabric] = useState(""),
    [version, setVersion] = useState("");
  const [labRoute, setLabRoute] = useState<LabRoute | null>(null);
  const [backendGroup, setBackendGroup] = useState<string | null>("containerlab");
  const [deviceAccess, setDeviceAccess] = useState("none");
  const [branding, setBranding] = useState(defaultBranding);
  const brand = branding.header_display_name;
  function updateBranding(value: typeof defaultBranding) {
    setBranding(value);
    applyFavicon(value.favicon_url);
    document.title = value.header_display_name;
  }
  useEffect(() => {
    let live = true;
    api("branding")
      .then((v) => {
        if (live) updateBranding(v);
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [user?.username, user?.must_change_password, page]);
  const [handoff, setHandoff] = useState<CollectionDraft>();
  const [handoffSerial, setHandoffSerial] = useState(0);
  // OfflineAnalysis consumes the draft only on its first mount.
  useEffect(() => {
    if (handoff) setHandoff(undefined);
  }, [handoff]);
  const [offlineMode, setOfflineMode] = useState("auto");
  const [temporaryHistory, setTemporaryHistory] = useState(false);
  const temporaryAnalysis =
    offlineMode === "temporary" || (offlineMode === "auto" && !project);
  const temporaryHeader =
    (["offline-health", "route-diff"].includes(page) && temporaryAnalysis) ||
    (page === "jobs" && temporaryHistory);
  const [iamSection, setIAMSection] = useState<IAMPage>("members");
  const [aiSettingsOpen, setAiSettingsOpen] = useState(false);
  const [expandedGroup, setExpandedGroup] = useState<string | null>(null);
  const contentRef = useRef<HTMLElement>(null);
  const [replanSeed, setReplanSeed] = useState<any>(null);
  useEffect(() => {
    const open = (event: Event) => {
      const seed = (event as CustomEvent).detail;
      const target = scopes.find(
        (s) => s.id === seed.scope && s.kind === "fabric",
      );
      const parent = scopes.find(
        (s) => s.id === target?.parent && s.parent === seed.project,
      );
      if (!target || !parent) {
        setError("再計画対象の Fabric を選択できません。権限と対象範囲を確認してください。");
        return;
      }
      setProject(seed.project);
      setInfra(parent.id);
      setFabric(seed.scope);
      const url = new URL(location.href);
      url.searchParams.delete("overlay_work");
      history.replaceState(null, "", url);
      setReplanSeed(seed);
      setPage("overlay-plan");
    };
    window.addEventListener("alred-overlay-replan", open);
    return () => window.removeEventListener("alred-overlay-replan", open);
  }, [scopes]);
  const [workId, setWorkId] = useState(overlayWorkId);
  useEffect(() => {
    const open = (event: Event) => {
      const id = (event as CustomEvent).detail;
      if (!/^[a-f0-9]{32}$/.test(id)) return;
      const url = new URL(location.href);
      url.searchParams.set("overlay_work", id);
      history.replaceState(null, "", url);
      setWorkId(id);
      setPage("overlay-work");
    };
    window.addEventListener("alred-overlay-work", open);
    return () => window.removeEventListener("alred-overlay-work", open);
  }, []);
  const [serverView,setServerView] = useState<{ id: string; page: "network" | "diagnosis" | "kind"; nodeImage?: string }>();
  const [imageServer,setImageServer] = useState("");
  const navigate = (target: string, section?: IAMPage) => {
    if (busy || user?.must_change_password) return;
    setImageServer("");
    setServerView(undefined);
    if (target === "ai-chat") {
      chat.page();
      if (window.matchMedia("(max-width: 960px)").matches) setMenu(false);
      return;
    }
    setLabRoute(null);
    chat.hide();
    setNotification(undefined);
    if (target !== "overlay-work") {
      const url = new URL(location.href);
      url.searchParams.delete("overlay_work");
      history.replaceState(null, "", url);
    }
    if (target === "overlay-plan") setReplanSeed(null);
    setFromBackup(target === "runtime-locks" && page === "backups");
    setPage(target);
    if (section) setIAMSection(section);
    setError("");
    setNotice("");
    clearSecrets();
    if (window.matchMedia("(max-width: 960px)").matches) {
      setMenu(false);
      requestAnimationFrame(() => contentRef.current?.focus());
    }
  };
  function selectLabProject(id: string) {
    setProject(id);
    setFabric("");
    setInfra("");
    setDeviceAccess("none");
    clearSecrets();
    try {
      if (user) localStorage.setItem("alred:last-project:" + user.username, id);
    } catch {}
  }
  function openLab(route: LabRoute) {
    if (busy || !user || user.must_change_password) return;
    navigate(route.page);
    if (route.project) selectLabProject(route.project);
    setLabRoute(route);
    setExpandedGroup("virtual-labs");
    const backend = labBackends.find(b => b.pages.some(([id]) => id === route.page));
    if (backend) setBackendGroup(backend.id);
    requestAnimationFrame(() => {
      contentRef.current?.focus({ preventScroll: true });
      window.scrollTo(0, 0);
    });
  }
  async function labChange(path: string, body: object, revision?: number) {
    setBusy(true);
    try {
      const reply = await api(path, body, csrf, revision);
      accept(reply, page);
      await refreshScopes();
      return reply.result;
    } finally {
      setBusy(false);
    }
  }
  const navItem = (id: string, label: string, section?: IAMPage) => (
    <NavItem
      key={section || id}
      itemId={section || id}
      to={`#${section ? `iam-${section}` : id}`}
      preventDefault
      isActive={chat.embeddedOpen ? id === "ai-chat" : page === id && (!section || iamSection === section)}
      aria-disabled={busy || user?.must_change_password || undefined}
      onClick={() => navigate(id, section)}
    >
      {label}
    </NavItem>
  );
  useEffect(() => {
    setReplanSeed((seed: any) => seed && (seed.project !== project || seed.scope !== fabric) ? null : seed);
    setOverlaySeed((seed) =>
      seed && (seed.project !== project || seed.scope !== fabric) ? null : seed,
    );
  }, [project, fabric]);
  const clearSecrets = () => {
    setPassword("");
    setNext("");
    setConfirm("");
  };
  const clearSession = () => {
    setNotification(undefined);
    sessionGeneration.current += 1;
    setLabRoute(null);
    setUser(null);
    setDeviceAccess("none");
    setCsrf("");
    setScopes([]);
    setProject("");
    setOverlaySeed(null);
    setInfra("");
    setFabric("");
    setVersion("");
    setRuntimeInfo({ ui_contract: "", runtime_kind: "" });
    setIAMSection("members");
    setExpandedGroup(null);
    clearSecrets();
  };
  async function api(
    path: string,
    body?: object,
    token = csrf,
    revision?: number,
  ) {
    if (incompatible.current) throw Error(incompatible.current);
    const binary = body instanceof File;
    const rotatesSession = Boolean(body && "current_password" in body);
    if (rotatesSession) {
      pendingReauthentication.current += 1;
      setReauthenticating(true);
      sessionGeneration.current += 1;
    }
    const generation = sessionGeneration.current;
    try {
      const response = await fetch("/api/v1/" + path, {
        credentials: "same-origin",
        headers: {
          "X-Alred-UI-Contract": apiContract,
          ...(body && "request_key" in body
            ? { "Idempotency-Key": String(body.request_key) }
            : {}),
          ...(revision !== undefined ? { "If-Match": `"${revision}"` } : {}),
          ...(body
            ? { "Content-Type": binary?"application/octet-stream":"application/json", "X-CSRF-Token": token }
            : {}),
        },
        ...(body
          ? {
              method: "POST",
              body: binary?body:JSON.stringify(body),
            }
          : {}),
      });
      const result = await readAPIResponse(response);
      if (body && path !== "auth/activity" && !path.startsWith("activity?") &&
        (response.status===202 || result?.turn_id || result?.state || result?.job_id || path.endsWith("/survey")))
        window.dispatchEvent(new Event("alred-activity"));
      return result;
    } catch (error) {
      const failure = error as APIError;
      if (
        failure.code === "WEBUI_UI_VERSION_MISMATCH" ||
        failure.code === "WEBUI_UI_CONTRACT_UNCONFIRMED"
      ) {
        incompatible.current = failure.message;
        setCompatibilityError(failure);
        clearSession();
      }
      if (
        failure.status === 401 &&
        failure.code !== "WEBUI_LOGIN_FAILED" &&
        (rotatesSession || pendingReauthentication.current === 0) &&
        generation === sessionGeneration.current
      )
        clearSession();
      throw failure;
    } finally {
      if (rotatesSession) {
        pendingReauthentication.current -= 1;
        if (!pendingReauthentication.current) setReauthenticating(false);
        // Requests started during rotation also belong to the previous session.
        sessionGeneration.current += 1;
      }
    }
  }
  async function operationRequest(path: string, body?: object) {
    const reply = await api(path, body);
    if (reply.user && reply.csrf_token) {
      sessionGeneration.current += 1;
      setUser(reply.user);
      setCsrf(reply.csrf_token);
    }
    return reply;
  }
  const appearance = useAppearance(
    user && !user.must_change_password ? user.username : null,
    (body, revision) => api("preferences", body, csrf, revision),
  );
  const accept = (
    data: { user: User; csrf_token: string },
    destination = "overview",
  ) => {
    if (incompatible.current) return;
    sessionGeneration.current += 1;
    setUser(data.user);
    setCsrf(data.csrf_token);
    setPage(
      data.user.must_change_password
        ? "account"
        : destination === "overview" && overlayWorkId()
          ? "overlay-work"
          : destination,
    );
    clearSecrets();
  };
  useEffect(() => {
    let live = true;
    api("auth/me")
      .then((d) => {
        if (live) accept(d);
      })
      .catch(() => {})
      .finally(() => {
        if (live) setReady(true);
      });
    return () => {
      live = false;
    };
  }, []);

  async function refreshScopes() {
    const result = await api("scopes");
    setScopes(result.items);
    const ids = new Set(result.items.map((s: Scope) => s.id));
    setProject((id) => (ids.has(id) ? id : ""));
    setInfra((id) => (ids.has(id) ? id : ""));
    setFabric((id) => (ids.has(id) ? id : ""));
  }
  useEffect(() => {
    if (!user || user.must_change_password) return;
    const refresh = () => {
      if (pendingReauthentication.current) return;
      const generation = sessionGeneration.current;
      refreshScopes().catch((e) => {
        if (generation === sessionGeneration.current) setError(e.message);
      });
    };
    window.addEventListener("focus", refresh);
    return () => window.removeEventListener("focus", refresh);
  }, [user?.username, user?.must_change_password]);
  useEffect(() => {
    if (!user || user.must_change_password) return;
    let live = true;
    Promise.all([api("scopes"), api("info")])
      .then(([s, i]) => {
        if (live) {
          setScopes(s.items);
          try {
            const prior = localStorage.getItem(
              "alred:last-project:" + user.username,
            );
            if (
              prior &&
              s.items.some((v: Scope) => v.id === prior && v.kind === "project")
            )
              setProject(prior);
          } catch {}

          setVersion(i.version);
          setRuntimeInfo({
            ui_contract: i.ui_contract,
            runtime_kind: i.runtime_kind,
          });
        }
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [user?.username, user?.must_change_password]);
  useEffect(() => {
    if (!user) return;
    const expiry = Math.min(
      Date.parse(user.idle_expires_at),
      Date.parse(user.expires_at),
    );
    const timer = window.setTimeout(
      () => {
        clearSession();
        setError("セッションが期限切れです。再度ログインしてください。");
      },
      Math.max(0, expiry - Date.now()),
    );
    return () => clearTimeout(timer);
  }, [user]);
  useEffect(() => {
    if (!user) return;
    let last = 0,
      pending = false,
      live = true;
    const activity = (event: Event) => {
      if (
        !event.isTrusted ||
        pending ||
        pendingReauthentication.current ||
        Date.now() - last < 30000
      )
        return;
      last = Date.now();
      pending = true;
      const activityGeneration = sessionGeneration.current;
      api("auth/activity", {})
        .then((d) => {
          if (live && activityGeneration === sessionGeneration.current)
            setUser(d.user);
        })
        .catch((e) => {
          if (live && activityGeneration === sessionGeneration.current)
            setError(e.message);
        })
        .finally(() => {
          pending = false;
        });
    };
    window.addEventListener("pointerdown", activity);
    window.addEventListener("keydown", activity);
    return () => {
      live = false;
      window.removeEventListener("pointerdown", activity);
      window.removeEventListener("keydown", activity);
    };
  }, [user?.username, csrf]);
  async function submit(event: React.FormEvent, action: () => Promise<void>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await action();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      clearSecrets();
      setBusy(false);
    }
  }
  const field = (
    id: string,
    label: string,
    value: string,
    set: (v: string) => void,
    auto: string,
  ) => (
    <FormGroup label={label} fieldId={id} isRequired>
      <TextInput
        aria-label={label}
        id={id}
        name={id}
        type="password"
        value={value}
        onChange={(_, v) => set(v)}
        autoComplete={auto}
        isRequired
        maxLength={128}
      />
    </FormGroup>
  );
  const selectScope = (
    label: string,
    value: string,
    set: (v: string) => void,
    items: Scope[],
  ) => (
    <label className="scope">
      {label}
      <FormSelect
        aria-label={label}
        isDisabled={busy}
        value={value}
        onChange={(_, value) => set(value)}
      >
        <FormSelectOption
          value=""
          label={
            project && label === "基盤"
              ? "すべての基盤"
              : project && label === "機器範囲"
                ? items.length > 0 && items.every((item) => item.kind === "dci")
                  ? "すべての DCI"
                  : "すべての Fabric"
                : items.length
                  ? "選択してください"
                  : "利用可能な範囲なし"
          }
        />
        {items.map((s) => (
          <FormSelectOption key={s.id} value={s.id} label={s.name} />
        ))}
      </FormSelect>
    </label>
  );
  useEffect(()=>setNotification(undefined),[project,infra,fabric]);
  const selected = scopes.find((s) => s.id === (fabric || infra || project));
  function activityScope(id: string) {
    if (id === project)
      return {
        label: "Project 全体",
        select: () => {
          setInfra("");
          setFabric("");
        },
      };
    const target = scopes.find((s) => s.id === id);
    if (!target) return;
    const leaf = target.kind === "fabric" || target.kind === "dci";
    const parent = leaf ? scopes.find((s) => s.id === target.parent) : target;
    if (parent?.kind !== "infrastructure" || parent.parent !== project) return;
    return {
      label: leaf ? parent.name + " ／ " + target.name : parent.name + " 全体",
      select: () => {
        setInfra(parent.id);
        setFabric(leaf ? target.id : "");
      },
    };
  }
  const aiAccess=useAiAccess(user && !user.must_change_password?user.username:"",project,fabric||infra||project,csrf,page,path=>api(path));
  const chat = useChatPanel(
    project,
    fabric || infra || project,
    api,
    user && !user.must_change_password ? user.username : "",
    JSON.stringify([page, sessionGeneration.current]),
    {
      collect: (draft) => {
        if (
          busy || user?.must_change_password || draft.project !== project ||
          draft.scope !== (fabric || infra || project)
        ) return;
        if (
          page === "offline-health" &&
          !window.confirm("現在の収集画面の入力を破棄して、依頼した対象に切り替えますか？ 実行中の Job は停止しません。")
        ) return;
        setOfflineMode("project");
        setHandoff(draft);
        setHandoffSerial((n) => n + 1);
        setExpandedGroup("analysis");
        navigate("offline-health");
      },
      saved: () => { setExpandedGroup("analysis"); navigate("saved-results"); },
      providers: user?.system_admin ? () => navigate("ai-providers") : undefined,
      grants: aiAccess?.owner ? () => navigate("ai-grants") : undefined,
    },
  );
  if (compatibilityError)
    return (
      <main className="login">
        <Card>
          <CardBody>
            <Title headingLevel="h1">
              {compatibilityError.code === "WEBUI_UI_CONTRACT_UNCONFIRMED"
                ? "WebUI の応答を確認できませんでした"
                : "WebUI の更新状態を確認してください"}
            </Title>
            <Alert variant="danger" title={compatibilityError.message} isInline />
            <p>
              画面の操作を停止しました。受付済みの処理はサーバーで続いている場合があります。変更は自動再送しません。
              DB の削除・初期化は不要です。
            </p>
            {compatibilityError.code === "WEBUI_UI_CONTRACT_UNCONFIRMED" && (
              <p>
                画面を再読み込みし、「実行履歴」と登録先の一覧を確認してください。
                実行中はサーバーの再起動や同じ操作の再送を避けてください。
              </p>
            )}
            <Button onClick={() => window.location.reload()}>
              画面を再読み込み
            </Button>
          </CardBody>
        </Card>
      </main>
    );
  if (!ready)
    return (
      <main className="login">
        <p>読み込み中…</p>
      </main>
    );
  return (
    <WaitingProvider identity={user && !user.must_change_password ? user.username : null}
      dark={appearance.dark}
      request={async (path, body, revision) => {
        const reply = await api(path, body, csrf, revision);
        if (reply.csrf_token && reply.user) {
          sessionGeneration.current += 1;
          setUser(reply.user);
          setCsrf(reply.csrf_token);
        }
        return reply;
      }}>
      <Masthead
        className={`app-masthead ${user && menu && !chat.hideMenu ? "navigation-open" : "navigation-collapsed"}`}
        display={{ default: "inline" }}
      >
        <MastheadMain className="app-brand">
          {user && (
            <Button
              variant="plain"
              aria-label="メニューを開閉"
              aria-expanded={menu && !chat.hideMenu}
              aria-controls="main-navigation"
              onClick={() => {
                if (chat.hideMenu) {
                  chat.page();
                  setMenu(true);
                } else setMenu(!menu);
              }}
            >
              <svg
                className="appearance-icon"
                viewBox="0 0 24 24"
                aria-hidden="true"
                focusable="false"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
              >
                <path d="M4 6h16M4 12h16M4 18h16" />
              </svg>
            </Button>
          )}
          <strong
            className="header-display-name"
            title={brand}
            style={{
              color:
                branding.header_text_color === "auto"
                  ? undefined
                  : branding.header_text_color,
              fontSize: `${branding.header_font_size}px`,
            }}
          >
            {brand}
          </strong>
        </MastheadMain>
        <MastheadContent className="app-header-content">
          {user && !user.must_change_password && (
            <section className="scopebar" aria-label="対象範囲と権限">
              {temporaryHeader ? (
                <>
                  <strong>一時解析・Project 未使用</strong>
                  <DeviceAccess
                    reauthenticating={reauthenticating}
                    key={`${user.username}-${project}`}
                    project={project}
                    scope={fabric || infra || project}
                    request={api}
                    manage={async (path, body) => {
                      const reply = await api(path, body);
                      accept(reply, page);
                      return reply.result;
                    }}
                    onChange={setDeviceAccess}
                  />
                  <p className="scope-role">
                    自分の権限：一時解析{" "}
                    {user.temporary_analysis ? "利用可" : "未許可"}
                  </p>
                </>
              ) : (
                <>
                  {selectScope(
                    "Project",
                    project,
                    (v) => {
                      if (page !== "lab-create" || !labRoute?.update) setLabRoute(null);
                      setProject(v);
                      try {
                        if (v)
                          localStorage.setItem(
                            "alred:last-project:" + user.username,
                            v,
                          );
                        else
                          localStorage.removeItem(
                            "alred:last-project:" + user.username,
                          );
                      } catch {}

                      setInfra("");
                      setFabric("");
                    },
                    scopes.filter((s) => s.kind === "project"),
                  )}
                  {selectScope(
                    "基盤",
                    infra,
                    (v) => {
                      setInfra(v);
                      setFabric("");
                    },
                    scopes.filter(
                      (s) =>
                        s.kind === "infrastructure" && s.parent === project,
                    ),
                  )}
                  {selectScope(
                    "機器範囲",
                    fabric,
                    setFabric,
                    scopes.filter(
                      (s) =>
                        (s.kind === "fabric" || s.kind === "dci") &&
                        s.parent === infra,
                    ),
                  )}
                  <DeviceAccess
                    reauthenticating={reauthenticating}
                    key={`${user.username}-${project}`}
                    project={project}
                    scope={fabric || infra || project}
                    request={api}
                    manage={async (path, body) => {
                      const reply = await api(path, body);
                      accept(reply, page);
                      return reply.result;
                    }}
                    onChange={setDeviceAccess}
                  />
                  <p className="scope-role">
                    {scopes.filter(s=>s.id===project && s.environment).map(s=><strong key={s.id}>環境　{s.environment}{s.reference_only?"（参照専用・接続不可）":""} ／ </strong>)}
                    自分の権限：
                    {selected
                      ? selected.roles.map((r) => roleNames[r]).join("・") ||
                        (selected.kind === "dci" ? "参照者" : "下位範囲のみ")
                      : "範囲未選択"}
                  </p>
                </>
              )}
            </section>
          )}

          <div className="header-actions">
            {user && !user.must_change_password && !reauthenticating && <ActivityCenter
              key={JSON.stringify([project,user.username,sessionGeneration.current])}
              resolveScope={activityScope}
              project={project} scope={fabric||infra||project} request={api} disabled={busy}
              open={async item=>{
                if(item.target==="ai"){
                  const draft=await api("ai/turns/"+item.id+"/resume");
                  if(draft.project!==project || (draft.scope!==(fabric||infra||project) && !(["free","help","improve"].includes(draft.purpose) && draft.scope===project)))
                    throw Error("調査時の範囲を選択してください。");
                  chat.resume({...draft,scope:fabric||infra||project});
                } else {
                  navigate(item.target==="approval"?"overlay-approve":"jobs");
                  setTemporaryHistory(item.temporary);
                  setNotification({...item});
                }
              }} />}
            {chat.toggle}
            <AppearanceMenu appearance={appearance} />
            {user && (
              <AccountMenu
                key={user.username}
                username={user.username}
                systemAdmin={user.system_admin}
                busy={busy}
                onPassword={() => {
                  setPage("account");
                  setError("");
                  setNotice("");
                  clearSecrets();
                }}
                onLogout={() => {
                  setBusy(true);
                  api("auth/logout", {})
                    .then(clearSession)
                    .catch((e) => setError(e.message))
                    .finally(() => setBusy(false));
                }}
              />
            )}
          </div>
        </MastheadContent>
      </Masthead>
      {!user ? (
        <main className="login">
          <Card isGlass={appearance.glass}>
            <CardBody>
              <Title headingLevel="h1">{brand} にログイン</Title>
              {error && <Alert variant="danger" title={error} isInline />}
              <Form
                onSubmit={(e) =>
                  submit(e, async () => {
                    const challenge = await api("auth/csrf");
                    accept(
                      await api(
                        "auth/login",
                        { username: name, password },
                        challenge.csrf_token,
                      ),
                    );
                  })
                }
              >
                <FormGroup label="ユーザー名" fieldId="username" isRequired>
                  <TextInput
                    id="username"
                    value={name}
                    onChange={(_, v) => setName(v)}
                    autoComplete="username"
                    isRequired
                    maxLength={64}
                  />
                </FormGroup>
                {field(
                  "login-password",
                  "パスワード",
                  password,
                  setPassword,
                  "current-password",
                )}
                <Button type="submit" isLoading={busy} isDisabled={busy}>
                  ログイン
                </Button>
              </Form>
            </CardBody>
          </Card>
        </main>
      ) : (
        <div className="layout">
          {menu && !chat.hideMenu && (
            <Nav id="main-navigation" aria-label="メインメニュー">
              <NavList>
                {navItem("overview", "概要")}
                {navItem("inventory", "機器一覧")}
                {navItem("jobs", "実行履歴")}
                {(chat.available || aiAccess?.history || aiAccess?.usage) && (
                  <NavExpandable title="AI アシスタント" groupId="ai" isExpanded={expandedGroup === "ai"}
                    isActive={chat.embeddedOpen} onExpand={(_, expanded) => setExpandedGroup(expanded ? "ai" : null)}>
                    {chat.available && navItem("ai-chat", "AI Chat")}
                    {(chat.available || aiAccess?.history) && navItem("ai-history", "会話履歴")}
                    {(chat.available || aiAccess?.usage) && navItem("ai-usage", "自分の利用状況")}
                  </NavExpandable>
                )}
                <NavExpandable
                  title="収集・診断・比較"
                  groupId="analysis"
                  id="analysis-navigation"
                  isExpanded={expandedGroup === "analysis"}
                  isActive={[
                    "offline-health",
                    "route-diff",
                    "log-diagnostics",
                    "overlay-diagnostics",
                    "saved-results",
                    "latest-results",
                  ].includes(page)}
                  buttonProps={{ disabled: busy || user.must_change_password }}
                  onExpand={(_, expanded) =>
                    setExpandedGroup(expanded ? "analysis" : null)
                  }
                >
                  {navItem("latest-results", "最新収集データ")}
                  {navItem("saved-results", "収集結果")}
                  {navItem("offline-health", "収集・正常性確認")}
                  {navItem("route-diff", "経路比較（Route Diff）")}
                  {navItem("log-diagnostics", "ログ確認・差分収集")}
                  {navItem("overlay-diagnostics", "Overlay 診断")}
                </NavExpandable>
                <NavExpandable
                  title="L2VNI/L3VNI 変更管理"
                  groupId="overlay"
                  isExpanded={expandedGroup === "overlay"}
                  isActive={[
                    "overlay-plan",
                    "overlay-approve",
                    "overlay-workflows",
                    "overlay-work",
                  ].includes(page)}
                  buttonProps={{ disabled: busy || user.must_change_password }}
                  onExpand={(_, expanded) =>
                    setExpandedGroup(expanded ? "overlay" : null)
                  }
                >
                  {navItem("overlay-plan", "計画作成")}
                  {navItem("overlay-approve", "計画・承認")}
                  {navItem("overlay-workflows", "作業・実績")}
                </NavExpandable>
                <NavExpandable
                  title="設定変更・保存"
                  groupId="changes"
                  id="changes-navigation"
                  isExpanded={expandedGroup === "changes"}
                  isActive={["direct-change", "direct-save"].includes(page)}
                  buttonProps={{ disabled: busy || user.must_change_password }}
                  onExpand={(_, expanded) =>
                    setExpandedGroup(expanded ? "changes" : null)
                  }
                >
                  {navItem("direct-change", "直接 Config 投入")}
                  {navItem("direct-save", "設定保存")}
                </NavExpandable>
                <NavExpandable
                  title="トポロジー"
                  groupId="topology"
                  id="topology-navigation"
                  isExpanded={expandedGroup === "topology"}
                  isActive={[
                    "topology",
                    "topology-documents",
                    "physical-locations",
                    "physical-cables",
                  ].includes(page)}
                  buttonProps={{ disabled: busy || user.must_change_password }}
                  onExpand={(_, expanded) =>
                    setExpandedGroup(expanded ? "topology" : null)
                  }
                >
                  {navItem("topology", "接続情報・構成図")}
                  {navItem("topology-documents", "VNI-MAP・構成資料")}
                  {navItem("physical-locations", "機器設置リスト")}
                  {navItem("physical-cables", "ケーブルリスト")}
                </NavExpandable>
                <NavExpandable
                  title="仮想ラボ"
                  groupId="virtual-labs"
                  isExpanded={expandedGroup === "virtual-labs"}
                  isActive={page === "lab-list" || page === "lab-create" || labBackends.some(b => b.pages.some(([id]) => page === id))}
                  buttonProps={{ disabled: busy || user.must_change_password }}
                  onExpand={(_, expanded) =>
                    setExpandedGroup(expanded ? "virtual-labs" : null)
                  }
                >
                  {navItem("lab-list", "ラボ一覧")}
                  {navItem("lab-create", "ラボを作成")}
                  {labBackends.map(b => (
                    <NavExpandable key={b.id} title={b.title} groupId={b.id}
                      isExpanded={backendGroup === b.id}
                      isActive={b.pages.some(([id]) => id === page)}
                      onExpand={(_, expanded) => setBackendGroup(expanded ? b.id : null)}>
                      {b.pages.map(([id, label]) => navItem(id, label))}
                    </NavExpandable>
                  ))}
                </NavExpandable>
                <NavExpandable
                  title="データ管理"
                  groupId="data"
                  id="data-navigation"
                  isExpanded={expandedGroup === "data"}
                  isActive={[
                    "downloads",
                    "imports",
                    "storage-management",
                  ].includes(page)}
                  buttonProps={{ disabled: busy || user.must_change_password }}
                  onExpand={(_, expanded) =>
                    setExpandedGroup(expanded ? "data" : null)
                  }
                >
                  {navItem("downloads", "ダウンロード")}
                  {navItem("imports", "インポート")}
                  {user.system_admin &&
                    navItem("storage-management", "保存データ管理")}
                </NavExpandable>
                <NavExpandable
                  title="IAM と管理"
                  groupId="iam"
                  id="iam-navigation"
                  isExpanded={expandedGroup === "iam"}
                  isActive={[
                    "iam",
                    "check-exceptions",
                    "audit",
                    "batch-access",
                    "role-policy",
                    "work-policy",
                    "allocation-settings",
                  ].includes(page)}
                  buttonProps={{ disabled: busy || user.must_change_password }}
                  onExpand={(_, expanded) =>
                    setExpandedGroup(expanded ? "iam" : null)
                  }
                >
                  {navItem("iam", "メンバーとロール", "members")}
                  {navItem("batch-access", "複数範囲のロール割当")}
                  {navItem("role-policy", "基本ロール")}
                  {navItem("work-policy", "作業ポリシー")}
                  {navItem("iam", "機器台帳", "inventory")}
                  {navItem("check-exceptions", "チェックルールの管理")}
                  {navItem("allocation-settings", "IP・VNI・VLAN 管理")}
                  {user.system_admin &&
                    navItem("iam", "Project 管理", "projects")}
                  {user.system_admin &&
                    navItem("iam", "全アカウント", "accounts")}
                  {aiAccess?.owner && navItem("ai-grants", "AI 個別委任")}
                  {(user.system_admin || aiAccess?.grants.mcp || aiAccess?.clients) && navItem("ai-clients","MCP 接続")}
                  {user.system_admin && navItem("ai-audit","AI 利用履歴")}
                  {user.system_admin && navItem("audit", "監査ログ")}
                </NavExpandable>
                {user.system_admin && (
                  <NavExpandable
                    title="alred 設定"
                    groupId="settings"
                    isExpanded={expandedGroup === "settings"}
                    isActive={[
                      "definitions",
                      "ssh-bastion",
                      "lab-config-templates",
                      "lab-resources",
                      "clab-servers",
                      "clab-images",
                      "ai-providers",
                      "ai-policy",
                      "backups",
                      "audit-settings",
                      "download-settings",
                      "syslog",
                      "runtime-locks",
                      "display-settings",
                    ].includes(page)}
                    onExpand={(_, expanded) =>
                      setExpandedGroup(expanded ? "settings" : null)
                    }
                    buttonProps={{
                      disabled: busy || user.must_change_password,
                    }}
                  >
                    {navItem("definitions", "定義ファイルの編集")}

                    {navItem("ssh-bastion", "SSH 接続先・踏み台")}
                    {navItem("lab-resources", "仮想ラボ設定")}
                    {navItem("lab-config-templates","機器 Config テンプレート")}
                    {navItem("clab-servers", "Containerlab 実行サーバー")}
                    {navItem("clab-images", "Container image 管理")}
                    <NavExpandable title="AI 設定" groupId="ai-settings" isExpanded={aiSettingsOpen}
                      isActive={["ai-providers", "ai-policy"].includes(page)}
                      onExpand={(_, expanded) => setAiSettingsOpen(expanded)}>
                      {navItem("ai-providers", "推論先とモデル")}
                      {navItem("ai-policy", "利用制限・開示")}
                    </NavExpandable>
                    {navItem("backups", "バックアップ・復元")}
                    {navItem("download-settings", "ダウンロード設定")}
                    {navItem("audit-settings", "監査ログの保存設定")}
                    {navItem("syslog", "syslog 送信先")}
                    {navItem("display-settings", "表示設定")}
                    {navItem("storage-management", "作業実績の保持")}
                    {navItem("runtime-locks", "実行・ロック管理")}
                  </NavExpandable>
                )}
              </NavList>
            </Nav>
          )}
          <ChatContext.Provider value={chat.rows}>
          <LabNavigation.Provider value={{
            project, projects: scopes.filter(s => s.kind === "project"),
            admin: user.system_admin, username: user.username, request: api,
            change: labChange, open: openLab,
            openServerSetting: user.system_admin && !busy && !user.must_change_password
              ? (id, target, nodeImage) => {
                  navigate(target === "images" ? "clab-images" : "clab-servers");
                  setExpandedGroup("settings");
                  if (target === "images") setImageServer(id);
                  else setServerView({id, page: target, nodeImage});
                }
              : undefined,
          }}>
          <main className="content" hidden={chat.embeddedOpen} ref={contentRef} tabIndex={-1}>
            {page.startsWith("ai-") && !user.must_change_password && <AiManagement
              key={JSON.stringify([page,user.username,project,infra,fabric])}
              page={page} admin={user.system_admin} access={aiAccess} project={project} scope={fabric||infra||project}
              scopeName={selected?.name || ""} resume={chat.resume} navigate={navigate}
              request={async(path,body,revision)=>{
                const generation=sessionGeneration.current;
                const rotate=body && "current_password" in body;
                const reply=await api(path,body,csrf,revision);
                if(sessionGeneration.current!==generation+(rotate?2:0)) throw Error("ログイン状態が変わりました。再表示してください。");
                if(reply.user && reply.csrf_token){setUser(reply.user);setCsrf(reply.csrf_token)}
                return reply;
              }} />}
            {page === "work-policy" && !user.must_change_password && (
              <WorkPolicy scope={infra || project} request={operationRequest} />
            )}
            {page === "allocation-settings" && !user.must_change_password && (
              <ResourceAllocation
                key={project + infra + fabric}
                project={project}
                scope={fabric || infra || project}
                request={operationRequest}
                mode="admin"
              />
            )}
            {page === "display-settings" &&
              user.system_admin &&
              !user.must_change_password && (
                <DisplaySettings
                  request={async (path, body, revision) => {
                    const result = await api(path, body, csrf, revision);
                    if (body) {
                      accept(result);
                      updateBranding(result.result);
                      setPage("display-settings");
                      setExpandedGroup("settings");
                    }
                    return result;
                  }}
                />
              )}
            {["definitions", "ssh-bastion"].includes(page) &&
              user.system_admin &&
              !user.must_change_password && (
                <DefinitionEditor
                  key={`${page}:${project}`}
                  projectId={page === "ssh-bastion" ? "" : project}
                  onlyKind={page === "ssh-bastion" ? "ssh_bastion" : undefined}
                  request={async (path, body, revision) => {
                    const destination = page;
                    // Ignore background responses using the pre-rotation session.
                    // A failure of this save still belongs to the new generation.
                    if (body && "current_password" in body)
                      sessionGeneration.current += 1;
                    const result = await api(path, body, csrf, revision);
                    if (body && "current_password" in body) {
                      accept(result, destination);
                      if (path.endsWith("/publish")) await refreshScopes();
                      setExpandedGroup("settings");
                    }
                    return result;
                  }}
                />
              )}
            {page === "download-settings" &&
              user.system_admin &&
              !user.must_change_password && (
                <DownloadSettings
                  request={async (path, body) => {
                    const result = await api(path, body);
                    if (body) {
                      accept(result);
                      setPage("download-settings");
                      setExpandedGroup("settings");
                    }
                    return result;
                  }}
                />
              )}
            {error && <Alert variant="danger" title={error} isInline />}
            {page === "lab-create" && !user.must_change_password && (
              <LabCreate key={JSON.stringify([user.username,labRoute?.source,labRoute?.update])} update={labRoute?.update}
                scope={fabric || infra || project} initial={labRoute?.source} />
            )}
            {page === "lab-endpoints" && !user.must_change_password && (
              <LabEndpoints
                key={project}
                project={project}
                request={operationRequest}
                change={async (path, body, revision) => {
                  sessionGeneration.current += 1;
                  const reply = await api(path, body, csrf, revision);
                  accept(reply, "lab-endpoints");
                  setExpandedGroup("virtual-labs");
                  await refreshScopes();
                  return reply.result;
                }}
              />
            )}
            {["lab-list","lab-project","lab-composition"].includes(page) && !user.must_change_password && (
              <LabProjectPlan
                key={JSON.stringify([user.username,project,page,labRoute?.imported,labRoute?.editPlan,labRoute?.regenerate,labRoute?.resetConditions,labRoute?.restore])}
                editPlan={labRoute?.page===page && labRoute.project===project ? labRoute.editPlan : undefined}
                restore={labRoute?.page===page && labRoute.project===project && labRoute.restore}
                resetConditions={labRoute?.page===page && labRoute.project===project && labRoute.resetConditions}
                regenerate={labRoute?.page===page && labRoute.project===project && labRoute.regenerate}
                imported={labRoute?.page===page && labRoute.project===project ? labRoute.imported : undefined}
                resumeDraft={labRoute?.page===page && labRoute.project===project && labRoute.resumeDraft}
                list={page==="lab-list"}
                additions={page==="lab-composition"}
                inspect={(draft)=>{
                  if (draft.project!==project||!draft.labBinding||busy)return;
                  setInfra("");setFabric("");setOfflineMode("project");
                  setHandoff(draft);setHandoffSerial(n=>n+1);
                  setExpandedGroup("analysis");navigate("offline-health");
                }}
                select={selectLabProject}
                inputs={()=>openLab({page:"lab-project"})}
                createLab={()=>openLab({page:"lab-create"})}
                project={project}
                request={operationRequest}
                change={labChange}
                openProjects={() => {
                  setPage("iam");
                  setIAMSection("projects");
                  setExpandedGroup("iam");
                }}
                openImports={()=>openLab({page:"lab-create",source:"external"})}
              />
            )}
            {notice && <Alert variant="success" title={notice} isInline />}
            {page === "iam" && !user.must_change_password && (
              <IAMPanel
                section={iamSection}
                projectId={project}
                inventoryScopeId={fabric || infra || project}
                systemAdmin={user.system_admin}
                definitionRequest={async (path, body, revision) => {
                  if (path.includes("/check-exceptions/")) return operationRequest(path, body);
                  const result = await api(path, body, csrf, revision);
                  if (body && "current_password" in body) {
                    accept(result, "iam");
                    setExpandedGroup("iam");
                  }
                  return result;
                }}
                scopeId={
                  selected?.navigation_only ||
                  selected?.kind === "dci" ||
                  selected?.kind === "rs"
                    ? ""
                    : fabric || infra || project
                }
                busy={busy}
                get={(path) => api(path)}
                change={async (path, body, revision) => {
                  setBusy(true);
                  try {
                    const reply = await api(path, body, csrf, revision);
                    accept(reply);
                    setPage("iam");
                    await refreshScopes();
                    return reply.result;
                  } finally {
                    setBusy(false);
                  }
                }}
                accounts={
                  <Accounts
                    externalBusy={busy}
                    glass={appearance.glass}
                    load={(query, offset) =>
                      api(
                        "admin/accounts?" +
                          new URLSearchParams({
                            q: query,
                            offset: String(offset),
                            limit: "25",
                          }),
                      )
                    }
                    ownName={user.username}
                    manage={async (id, body) => {
                      setBusy(true);
                      try {
                        const reply = await api(
                          `admin/accounts/${encodeURIComponent(id)}/actions`,
                          body,
                        );
                        accept(reply);
                        setPage("iam");
                        return reply.account;
                      } finally {
                        setBusy(false);
                      }
                    }}
                    loadIPs={(offset) =>
                      api(`admin/ip-locks?offset=${offset}&limit=25`)
                    }
                    releaseIP={async (body) => {
                      setBusy(true);
                      try {
                        const reply = await api("admin/ip-locks/release", body);
                        accept(reply);
                        setPage("iam");
                      } finally {
                        setBusy(false);
                      }
                    }}
                    create={async (body) => {
                      setBusy(true);
                      try {
                        const reply = await api("admin/accounts", body);
                        accept(reply);
                        setPage("iam");
                        return reply.account;
                      } finally {
                        setBusy(false);
                      }
                    }}
                  />
                }
              />
            )}
            {page === "role-policy" && !user.must_change_password && (
              <RolePolicy
                key={project}
                projectId={project}
                busy={busy}
                get={(path) => api(path)}
                change={async (path, body, revision) => {
                  setBusy(true);
                  try {
                    const reply = await api(path, body, csrf, revision);
                    accept(reply);
                    setPage("role-policy");
                    await refreshScopes();
                    return reply.result;
                  } finally {
                    setBusy(false);
                  }
                }}
              />
            )}
            {page === "batch-access" && !user.must_change_password && (
              <BatchAccess
                systemAdmin={user.system_admin}
                busy={busy}
                get={(path) => api(path)}
                change={async (path, body, revision) => {
                  setBusy(true);
                  try {
                    const reply = await api(path, body, csrf, revision);
                    accept(reply);
                    setPage("batch-access");
                    await refreshScopes();
                    return reply.result;
                  } finally {
                    setBusy(false);
                  }
                }}
              />
            )}
            {page === "syslog" &&
              user.system_admin &&
              !user.must_change_password && (
                <SyslogSettings
                  busy={busy}
                  get={(path) => api(path)}
                  change={async (path, body, revision) => {
                    setBusy(true);
                    try {
                      const reply = await api(path, body, csrf, revision);
                      accept(reply);
                      setPage("syslog");
                      return reply.result;
                    } finally {
                      setBusy(false);
                    }
                  }}
                />
              )}
            {page === "backups" &&
              user.system_admin &&
              !user.must_change_password && (
                <Backups
                  onLocks={() => navigate("runtime-locks")}
                  request={(path, body) => api(path, body)}
                  manage={async (path, body: any) => {
                    const reply = await api(path, body, csrf, body.revision);
                    accept(reply, "backups");
                    setExpandedGroup("settings");
                    return reply.result;
                  }}
                />
              )}
            {page === "clab-images" &&
              user.system_admin &&
              !user.must_change_password && (
                <ClabImages
                  initialServer={imageServer}
                  goServers={()=>navigate("clab-servers")}
                  request={(path, body) => api(path, body)}
                  manage={async (path, body) => {
                    const reply = await api(path, body, csrf, (path==="admin/clab-setup-jobs" || path==="admin/clab-images/defaults")?(body as {revision:number}).revision:undefined);
                    accept(reply, "clab-images");
                    setExpandedGroup("settings");
                    return reply.result;
                  }}
                />
              )}
            {page==="lab-config-templates" && user.system_admin && !user.must_change_password &&
              <TemplateAdmin request={async (path,body,revision)=>{
                const result=await api(path,body,csrf,revision);
                if(revision===undefined)return result;
                accept(result);
                setPage("lab-config-templates");
                setExpandedGroup("settings");
                return result.result;
              }}/>}
            {page === "lab-resources" &&
              user.system_admin &&
              !user.must_change_password && (
                <LabResources
                  request={async (path, body, revision) => {
                    const result = await api(path, body, csrf, revision);
                    if (revision !== undefined) {
                      accept(result);
                      setPage("lab-resources");
                      setExpandedGroup("settings");
                      return result.result;
                    }
                    return result;
                  }}
                />
              )}
            {page === "clab-servers" &&
              user.system_admin &&
              !user.must_change_password && (
                <ClabServers
                  key={serverView?.page + "/" + serverView?.id}
                  initialView={serverView}
                  busy={busy}
                  activeProject={project}
                  open={(page, server) => {
                    if (page === "clab-images") {
                      navigate(page);
                      setImageServer(server||"");
                      setExpandedGroup("settings");
                    } else openLab({ page });
                  }}
                  get={operationRequest}
                  change={async (path, body, revision, diagnosis) => {
                    setBusy(true);
                    sessionGeneration.current += 1;
                    try {
                      const reply = await api(path, body, csrf, revision);
                      accept(reply, "clab-servers");
                      setExpandedGroup("settings");
                      if (diagnosis) {
                        const server = reply.result;
                        try {
                          const job = await api("admin/clab-setup-jobs",
                            { ...diagnosis, id: server.id, revision: server.revision },
                            reply.csrf_token, server.revision);
                          accept(job, "clab-servers");
                          return {server, job: job.result.id};
                        } catch (e) {
                          return {server, failure: (e as Error).message};
                        }
                      }
                      return reply.result;
                    } finally {
                      setBusy(false);
                    }
                  }}
                />
              )}
            {page === "audit-settings" &&
              user.system_admin &&
              !user.must_change_password && (
                <AuditSettings
                  busy={busy}
                  get={(path, body) => api(path, body)}
                  change={async (path, body, revision) => {
                    setBusy(true);
                    try {
                      const reply = await api(path, body, csrf, revision);
                      accept(reply);
                      setPage("audit-settings");
                      return reply.result;
                    } finally {
                      setBusy(false);
                    }
                  }}
                />
              )}
            {page === "audit" &&
              user.system_admin &&
              !user.must_change_password && (
                <AuditLog
                  busy={busy}
                  request={async (path, body) => {
                    setBusy(true);
                    try {
                      return await api(path, body);
                    } finally {
                      setBusy(false);
                    }
                  }}
                />
              )}
            {page === "inventory" && project && !user.must_change_password && <RelatedLabs key={project} project={project}/>}
            {page === "inventory" && !user.must_change_password && (
              <ProjectInventory
                key={JSON.stringify([user.username, project, infra, fabric])}
                projectId={project}
                scopeId={fabric || infra || project}
                busy={busy}
                get={(path) => api(path)}
                change={async () => {
                  throw Error("この画面では台帳を変更できません。");
                }}
                manage={false}
                exportRequest={(path, body) => api(path, body)}
                onExport={() => {
                  navigate("downloads");
                  setExpandedGroup("data");
                }}
              />
            )}
            {page === "check-exceptions" && !user.must_change_password && (
              <RuleManagement
                key={project}
                project={project}
                request={(path) => api(path)}
                change={operationRequest}
                create={() => navigate("saved-results")}
              />
            )}
            {["saved-results", "latest-results"].includes(page) &&
              !user.must_change_password && (
                <SavedResults
                  key={project + infra + fabric + page}
                  project={project}
                  scope={fabric || infra || project}
                  latest={page === "latest-results"}
                  openRules={() => {
                    setExpandedGroup("iam");
                    navigate("check-exceptions");
                  }}
                  request={(path) => api(path)}
                  change={operationRequest}
                />
              )}
            {page === "imports" && !user.must_change_password && (
              <EvidenceImport
                key={project}
                project={project}
                request={api}
                manage={async (path, body) => {
                  const reply = await api(path, body);
                  accept(reply, page);
                  return reply.result;
                }}
              />
            )}
            {["overlay-workflows", "overlay-approve"].includes(page) &&
              !user.must_change_password && (
                <OverlayWorkflows
                  focus={notification}
                  mode={page === "overlay-approve" ? "approve" : "work"}
                  key={project + infra + fabric}
                  project={project}
                  scope={fabric || infra || project}
                  request={operationRequest}
                />
              )}
            {page === "overlay-work" &&
              workId &&
              !user.must_change_password && (
                <OverlayWorkspace
                  key={workId}
                  ident={workId}
                  onSelectScope={(p, f) => {
                    const target = scopes.find(
                      (s) => s.id === f && s.kind === "fabric",
                    );
                    const parent = scopes.find(
                      (s) => s.id === target?.parent && s.parent === p,
                    );
                    if (!target || !parent) return;
                    setProject(p);
                    setInfra(parent.id);
                    setFabric(f);
                  }}
                  request={operationRequest}
                  administrator={user.system_admin}
                  access={deviceAccess}
                  project={project}
                  scope={fabric || infra || project}
                />
              )}
            {page === "overlay-plan" && !user.must_change_password && (
              <>
              <OverlayPlans
                initialReplan={replanSeed?.project === project && replanSeed?.scope === fabric ? replanSeed : undefined}
                administrator={user.system_admin}
                access={deviceAccess}
                key={project + infra + fabric + (replanSeed?.id || "")}
                project={project}
                scope={fabric || infra || project}
                request={operationRequest}
                initialReference={
                  overlaySeed?.project === project &&
                  overlaySeed?.scope === fabric
                    ? overlaySeed
                    : undefined
                }
              />
              </>
            )}
            {["direct-change", "direct-save"].includes(page) &&
              !user.must_change_password && (
                <DirectChanges
                  key={project + infra + fabric + page}
                  project={project}
                  scope={fabric || infra || project}
                  request={api}
                  access={deviceAccess}
                  saveOnly={page === "direct-save"}
                  locationJob={
                    page === "direct-change" &&
                    locationSeed?.project === project &&
                    locationSeed?.scope === fabric
                      ? locationSeed.job
                      : undefined
                  }
                />
              )}
            {[
              "topology",
              "topology-documents",
              "physical-locations",
              "physical-cables",
            ].includes(page) &&
              !user.must_change_password && (
                <TopologyPage
                  key={project + infra + fabric + page}
                  documents={page === "topology-documents"}
                  physical={page === "physical-locations"}
                  cables={page === "physical-cables"}
                  onOverlayReference={
                    scopes.some(
                      (s) =>
                        s.id === fabric &&
                        s.kind === "fabric" &&
                        (user.system_admin ||
                          s.roles.some((role) =>
                            ["owner", "editor"].includes(role),
                          )),
                    )
                      ? (reference) => {
                          setOverlaySeed({
                            project,
                            scope: fabric,
                            ...reference,
                          });
                          navigate("overlay-plan");
                        }
                      : undefined
                  }
                  onLocationApply={
                    fabric
                      ? (job) => {
                          setLocationSeed({ project, scope: fabric, job });
                          navigate("direct-change");
                        }
                      : undefined
                  }
                  project={project}
                  scope={fabric || infra || project}
                  request={operationRequest}
                />
              )}
            {page === "overlay-diagnostics" && !user.must_change_password && (
              <OverlayDiagnostics
                key={project + infra + fabric}
                project={project}
                scope={fabric || infra || project}
                request={(path, body) => api(path, body)}
              />
            )}
            {page === "log-diagnostics" && !user.must_change_password && (
              <LogDiagnostics
                key={project + infra + fabric}
                project={project}
                scope={fabric || infra || project}
                request={(path, body) => api(path, body)}
              />
            )}
            {page==="offline-health" && project && !temporaryAnalysis && !user.must_change_password &&
              <Button variant="link" onClick={()=>{navigate("lab-list");setExpandedGroup("virtual-labs")}}>仮想ラボ一覧・点検結果の照合へ</Button>}
            {["offline-health", "route-diff"].includes(page) &&
              !user.must_change_password && (
                <OfflineAnalysis
                  key={page + handoffSerial}
                  handoff={handoff}
                  administrator={user.system_admin}
                  deviceAccess={deviceAccess}
                  temporary={temporaryAnalysis}
                  temporaryAllowed={user.temporary_analysis}
                  onModeChange={setOfflineMode}
                  projectId={project}
                  scopeId={fabric || infra || project}
                  kind={
                    page === "route-diff" ? "route-diff" : "health-snapshot"
                  }
                  request={async (path, body) => {
                    const result = await api(path, body);
                    if (result.user && result.csrf_token) {
                      sessionGeneration.current += 1;
                      setUser(result.user);
                      setCsrf(result.csrf_token);
                    }
                    return result;
                  }}
                  onHistory={() => {
                    setTemporaryHistory(temporaryAnalysis);
                    navigate("jobs");
                  }}
                />
              )}
            {page === "jobs" && !user.must_change_password && (
              <Jobs
                focus={notification}
                temporaryOnly={temporaryHistory}
                onTemporaryOnlyChange={setTemporaryHistory}
                projectId={project}
                request={operationRequest}
              />
            )}
            {page === "runtime-locks" &&
              user.system_admin &&
              !user.must_change_password && (
                <>
                  {fromBackup && (
                    <Button variant="link" onClick={() => navigate("backups")}>
                      バックアップの再見積もりに戻る
                    </Button>
                  )}
                  <RuntimeLocks
                    get={(path) => api(path)}
                    change={async (body) => {
                      setBusy(true);
                      try {
                        sessionGeneration.current += 1;
                        const reply = await api(
                          "items" in body
                            ? "admin/runtime-locks/recover-batch"
                            : "admin/runtime-locks/recover",
                          body,
                        );
                        accept(reply, "runtime-locks");
                        return reply.result;
                      } finally {
                        setBusy(false);
                      }
                    }}
                  />
                  <JobArtifacts
                    request={(path) => api(path)}
                    change={async (body) => {
                      setBusy(true);
                      try {
                        // Ignore background responses from the session being rotated.
                        sessionGeneration.current += 1;
                        const reply = await api(
                          "admin/job-artifacts/purge",
                          body,
                        );
                        accept(reply, "runtime-locks");
                        return reply.result;
                      } finally {
                        setBusy(false);
                      }
                    }}
                  />
                </>
              )}
            {page === "storage-management" &&
              user.system_admin &&
              !user.must_change_password && (
                <StorageManagement
                  request={(path) => api(path)}
                  change={async (path, body) => {
                    setBusy(true);
                    try {
                      sessionGeneration.current += 1;
                      const reply = await api(path, body);
                      accept(reply, "storage-management");
                      return reply.result;
                    } finally {
                      setBusy(false);
                    }
                  }}
                />
              )}
            {page === "downloads" && !user.must_change_password && (
              <DataDownloads
                key={project + infra + fabric}
                projectId={project}
                scopeId={fabric || infra || project}
                busy={busy}
                request={async (path, body) => {
                  setBusy(true);
                  try {
                    return await api(path, body);
                  } finally {
                    setBusy(false);
                  }
                }}
              />
            )}
            {page === "overview" && (
              <Card isGlass={appearance.glass}>
                <CardBody>
                  <Title headingLevel="h1">概要</Title>
                  {project&&!user.must_change_password&&<LatestInspection key={JSON.stringify([project,infra,fabric])} project={project} scope={fabric||infra||project} request={operationRequest}/>}
                  {project && !user.must_change_password && <RelatedLabs key={project} project={project}/>}
                  <ProjectChangeNotice
                    projectId={project}
                    get={(path) => api(path)}
                    open={() => {
                      navigate("iam", "inventory");
                      setExpandedGroup("iam");
                    }}
                  />
                  <p>
                    {scopes.length
                      ? "上部で Project・基盤・機器範囲を選択してください。"
                      : "利用可能な Project がありません。"}
                  </p>
                  <p>
                    IAM と管理から Project
                    登録・機器台帳の取込と公開・権限設定ができます。機器収集は「収集・正常性確認」から実行できます。変更操作は今後追加します。
                  </p>
                </CardBody>
              </Card>
            )}
            {page === "account" && (
              <Card isGlass={appearance.glass}>
                <CardBody>
                  <Title headingLevel="h1">自分のアカウント</Title>
                  {user.must_change_password && (
                    <Alert
                      variant="warning"
                      title="利用を開始する前に初期パスワードを変更してください。"
                      isInline
                    />
                  )}
                  <p>
                    {user.username} · パスワードは 15〜128
                    文字で、英大文字・英小文字・数字・記号を含めてください。現在および直前
                    5 世代の値は再利用できません。
                  </p>
                  <Form
                    className="password-form"
                    onSubmit={(e) =>
                      submit(e, async () => {
                        accept(
                          await api("auth/password", {
                            current_password: password,
                            new_password: next,
                            confirm_password: confirm,
                          }),
                        );
                        setPage("account");
                        setNotice(
                          "パスワードを変更しました。他のセッションは終了しました。",
                        );
                      })
                    }
                  >
                    {field(
                      "current-password",
                      "現在のパスワード",
                      password,
                      setPassword,
                      "current-password",
                    )}
                    {field(
                      "new-password",
                      "新しいパスワード",
                      next,
                      setNext,
                      "new-password",
                    )}
                    {field(
                      "confirm-password",
                      "新しいパスワード（確認）",
                      confirm,
                      setConfirm,
                      "new-password",
                    )}
                    <Button type="submit" isDisabled={busy} isLoading={busy}>
                      パスワードを変更
                    </Button>
                  </Form>
                </CardBody>
              </Card>
            )}
            {page === "info" && (
              <Card isGlass={appearance.glass}>
                <CardBody>
                  <Title headingLevel="h1">alred 情報</Title>
                  <p>
                    Automated Laboratory Resource &amp; Environment Deployment
                  </p>
                  <p>version: {version}</p>
                  <p style={{ overflowWrap: "anywhere" }}>
                    WebUI 実装識別子: {runtimeInfo.ui_contract}
                  </p>
                  <p>
                    実行形態:{" "}
                    {runtimeInfo.runtime_kind === "binary"
                      ? "単独バイナリ"
                      : "ソース実行"}
                  </p>
                  <p>
                    ライセンス: Apache-2.0{" "}
                    <a href="/assets/LICENSE.txt" target="_blank" rel="noreferrer">
                      本文と WebUI の第三者表示
                    </a>
                  </p>
                  <p>
                    認証は 1 時間の未操作、またはログインから 24
                    時間で期限切れになります。
                  </p>
                  <APIReference get={api} />
                </CardBody>
              </Card>
            )}
          </main>
          </LabNavigation.Provider>
          </ChatContext.Provider>
          {chat.view}
        </div>
      )}
      <footer>
        alred — Automated Laboratory Resource &amp; Environment Deployment
        {version && ` · version ${version}`}
        {user && !user.must_change_password && (
          <Button
            variant="link"
            isDisabled={busy}
            onClick={() => {
              setPage("info");
              setError("");
              setNotice("");
              clearSecrets();
            }}
          >
            alred 情報
          </Button>
        )}
        {user && !user.must_change_password && <ManualHelp api={api} footer />}
      </footer>
    <WaitingSettings />
    </WaitingProvider>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
