import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
} from "@patternfly/react-core";
import { ServerHostTrust } from "./SSHBastionTrust";
import { SSHCredentialInput } from "./SSHCredentialInput";

type Project = { id: string; name: string; ssh_identity?: string };
type Profile = {
  credential_ref?: string;
  username?: string;
  host: string;
  port: number;
  server_via?: string;
  allowed_projects: string[];
  purposes: string[];
  enabled: boolean;
  allowed_auth_methods: string[];
  default_auth_method: string;
  host_key_ref: string;
};
type Route = {
  hops: string[];
  enabled?: boolean;
  allowed_origins: string[];
  allowed_projects: string[];
};
const permits = (ids: string[], id: string) =>
  ids.includes("*") || ids.includes(id);
const validId = (id: string) => /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$/.test(id);
export type ProbeRoute = {
  dedicatedKey: boolean;
  id: string;
  profile_id: string;
  methods: string[];
  default_method: string;
  projects: string[];
};
export function ClabSSH({
  operator,
  operatorKey,
  switching,
  diagnosisProject,
  serverId,
  selected,
  projects,
  allowed,
  request,
  choose,
  onReady,
  onRoutes,
}: {
  operator?: string;
  switching: boolean;
  diagnosisProject?: string;
  operatorKey?: { profile: string; ref: string };
  serverId: string;
  selected: string;
  projects: Project[];
  allowed: string[];
  request: (path: string, body?: object) => Promise<any>;
  choose: (id: string) => void;
  onReady: (value: string) => void;
  onRoutes: (routes: ProbeRoute[]) => void;
}) {
  const mounted = React.useRef(false);
  const [trusted, setTrusted] = useState("");
  const [source, setSource] = useState<any>();
  const [mode, setMode] = useState(selected ? "existing" : "new");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [host, setHost] = useState(""),
    [port, setPort] = useState("22");
  const [via, setVia] = useState("");
  const [auth, setAuth] = useState("runtime-password");
  const [user, setUser] = useState(""),
    [ref, setRef] = useState("");
  const [profile, setProfile] = useState(""),
    [route, setRoute] = useState(""),
    [trust, setTrust] = useState("");
  const [cli, setCli] = useState(false);
  const [preview, setPreview] = useState<any>();
  const [password, setPassword] = useState(""),
    [reason, setReason] = useState("");
  const [scope, setScope] = useState("");
  const [saved, setSaved] = useState("");
  const read = () => readServerDefinitions(request);
  useEffect(() => {
    mounted.current = true;
    let alive = true;
    read()
      .then((v) => {
        if (alive) setSource(v);
      })
      .catch((e) => {
        if (alive) setError(e.message);
      });
    return () => {
      mounted.current = false;
      alive = false;
      onReady("");
      onRoutes([]);
    };
  }, []);
  const profiles: Record<string, Profile> = source?.document.ssh_profiles || {};
  const routes: Record<string, Route> = source?.document.ssh_routes || {};
  const available = projects.filter((p) => permits(allowed, p.id));
  const scopes = allowed.includes("*")
    ? ["*"]
    : available.map((p) => p.ssh_identity || p.id);
  const candidates = Object.keys(profiles).filter(
    (id) => profiles[id].enabled && profiles[id].purposes.includes("server"),
  );
  const gateways = Object.keys(routes).filter((id) => {
    const r = routes[id],
      p = profiles[r.hops[0]];
    return (
      r.enabled !== false &&
      permits(r.allowed_origins, "web") &&
      p.enabled &&
      p.purposes.includes("bastion") &&
      p.allowed_auth_methods.includes("stored-key")
    );
  });
  function gatewayOK(id: string, scope: string) {
    const r = routes[id];
    return (
      gateways.includes(id) &&
      permits(r.allowed_projects, scope) &&
      permits(profiles[r.hops[0]].allowed_projects, scope)
    );
  }
  function usable(id: string, scope: string) {
    const p = profiles[id];
    return (
      candidates.includes(id) &&
      permits(p.allowed_projects, scope) &&
      (!p.server_via || gatewayOK(p.server_via, scope)) &&
      Object.values(routes).some(
        (r) =>
          r.hops[0] === id &&
          r.enabled !== false &&
          permits(r.allowed_origins, "web") &&
          permits(r.allowed_projects, scope),
      )
    );
  }
  const item = Object.hasOwn(profiles, selected)
    ? profiles[selected]
    : undefined;
  const permitted = available.filter((p) =>
    usable(selected, p.ssh_identity || p.id),
  );
  const wrongUser = switching && !!item?.username && item.username !== operator;
  const ready =
    !wrongUser &&
    mode === "existing" &&
    !!item &&
    !busy &&
    (permitted.length > 0 || (allowed.includes("*") && usable(selected, "*")));
  useEffect(() => {
    onReady(ready ? source.revision : "");
  }, [ready, source?.revision, selected]);
  const trustKey = JSON.stringify([selected, source?.revision]);
  useEffect(() => {
    if (!ready || !item || trusted !== trustKey) {
      onRoutes([]);
      return;
    }
    onRoutes(
      Object.entries(routes).flatMap(([id, route]) => {
        if (
          route.hops[0] !== selected ||
          route.enabled === false ||
          !permits(route.allowed_origins, "web")
        )
          return [];
        const projects = permitted
          .filter((p) =>
            permits(route.allowed_projects, p.ssh_identity || p.id),
          )
          .map((p) => p.id);
        return projects.length
          ? [
              {
                id,
                projects,
                profile_id: selected,
                dedicatedKey:
                  !!operatorKey &&
                  item.credential_ref === operatorKey.ref &&
                  item.username === operator &&
                  item.allowed_auth_methods.length === 1 &&
                  item.default_auth_method === "stored-key",
                methods: item.allowed_auth_methods,
                default_method:
                  item.default_auth_method || item.allowed_auth_methods[0],
              },
            ]
          : [];
      }),
    );
  }, [
    ready,
    trusted,
    trustKey,
    JSON.stringify(permitted),
    operatorKey,
    operator,
  ]);
  const profileId = profile.trim() || (serverId ? serverId + "-ssh" : "");
  const routeId =
    route.trim() || (serverId ? serverId + (via ? "-via" : "-direct") : "");
  const hostKey = trust.trim() || profileId + ".known_hosts";
  const keyAuth = auth === "stored-key";
  const generated = !!operatorKey && keyAuth && ref === operatorKey.ref;
  function validationProblem() {
    if (keyAuth && operatorKey && ref.trim() === operatorKey.ref) {
      const original = profiles[operatorKey.profile];
      if (
        !original ||
        host.trim() !== original.host ||
        Number(port) !== original.port ||
        via !== (original.server_via || "") ||
        hostKey !== original.host_key_ref ||
        user.trim() !== operator
      )
        return "生成した専用鍵は確認した接続先・運用ユーザーで使用してください。";
    }
    if (!serverId) return "先に server ID を入力してください。";
    if (!scopes.length) return "利用可能な Project を選んでください。";
    if (!validId(profileId) || !validId(routeId) || routeId === "direct")
      return "接続先 ID と経路 ID を確認してください。";
    if (Object.hasOwn(profiles, profileId) || Object.hasOwn(routes, routeId))
      return "同じ ID が登録済みです。既存の接続先を選ぶか、詳細設定で ID を変更してください。";
    if (!host.trim())
      return "実行サーバーのホスト名または IP アドレスを入力してください。";
    if (!/^\d+$/.test(port) || Number(port) < 1 || Number(port) > 65535)
      return "SSH ポートは 1～65535 です。";
    if (via && !scopes.every((s) => gatewayOK(via, s)))
      return "踏み台の許可 Project と利用範囲を確認してください。";
    if (via && cli && !permits(routes[via].allowed_origins, "cli"))
      return "この踏み台は CLI を許可していません。";
    if (keyAuth && (!user.trim() || !ref.trim()))
      return "SSH ユーザー名と登録済みの秘密鍵参照が必要です。";
    return "";
  }
  const problem = validationProblem();
  const candidate = {
    ...source?.document,
    ssh_profiles: {
      ...profiles,
      [profileId]: {
        host: host.trim(),
        port: Number(port),
        allowed_auth_methods: [auth],
        default_auth_method: auth,
        host_key_ref: hostKey,
        purposes: ["server"],
        allowed_projects: scopes,
        enabled: true,
        revision: 1,
        ...(keyAuth
          ? { username: user.trim(), credential_ref: ref.trim() }
          : {}),
        ...(via ? { server_via: via } : {}),
      },
    },
    ssh_routes: {
      ...routes,
      [routeId]: {
        hops: [profileId],
        allowed_origins: cli ? ["web", "cli"] : ["web"],
        allowed_projects: scopes,
        allowed_destinations: [],
        enabled: true,
        revision: 1,
        max_connections: 10,
      },
    },
  };
  const body = { revision: source?.revision, document: candidate };
  const signature = JSON.stringify(body);
  const checked = preview?.signature === signature && !problem;
  useEffect(() => {
    setPreview(undefined);
    setPassword("");
  }, [signature, mode]);
  async function perform(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
      setPassword("");
    }
  }
  function reload() {
    void perform(async () => {
      setSource(undefined);
      setSource(await read());
      setSaved("");
    });
  }
  const base = "admin/definitions/" + source?.id;
  function select(id: string) {
    setTrusted("");
    choose(id);
    setScope(diagnosisProject || "");
    setSaved("");
    setError("");
  }
  const field = (
    name: string,
    label: string,
    value: string,
    change: (v: string) => void,
    placeholder = "",
    secret = false,
  ) => (
    <FormGroup label={label} fieldId={"clab-ssh-" + name}>
      <TextInput
        id={"clab-ssh-" + name}
        value={value}
        onChange={(_, v) => change(v)}
        placeholder={placeholder}
        type={secret ? "password" : "text"}
        autoComplete={secret ? "current-password" : "off"}
      />
    </FormGroup>
  );
  return (
    <fieldset
      id="clab-ssh-settings"
      tabIndex={-1}
      className="clab-workspace"
      disabled={busy}
      style={{ minWidth: 0, overflowWrap: "anywhere" }}
    >
      <legend>SSH 接続先</legend>
      {error && <Alert isInline variant="danger" title={error} />}
      {!source && !error && <p>SSH 接続先を読み込んでいます…</p>}
      {(!operator || !saved || error || !ready || trusted !== trustKey) && (
        <Button variant="link" onClick={reload}>
          接続先を再読み込み
        </Button>
      )}
      {source && (
        <>
          {operator && mode === "existing" && !switching && (
            <div className="clab-workspace">
              <strong>運用ユーザー {operator} の SSH 接続</strong>
              <p>
                {operatorKey?.profile === selected
                  ? "公開鍵は登録済みです。「同じサーバーで鍵認証を設定」で宛先と専用鍵を引き継ぎます。"
                  : "運用ユーザー用の登録済み接続先を選ぶか、「同じサーバーで鍵認証を設定」で接続先を作成してください。初回と同じ接続先のままでは更新できません。"}
              </p>
              <Button
                variant={
                  operatorKey?.profile === selected ? "primary" : "secondary"
                }
                isDisabled={!item || !ready}
                onClick={() => {
                  if (!item || !ready) return;
                  setHost(item.host);
                  setPort(String(item.port));
                  setVia(item.server_via || "");
                  setTrust(item.host_key_ref);
                  setUser(operator);
                  setAuth("stored-key");
                  setRef(
                    operatorKey?.profile === selected ? operatorKey.ref : "",
                  );
                  setProfile(serverId + "-ops");
                  setRoute(
                    serverId + "-ops-" + (item.server_via ? "via" : "direct"),
                  );
                  setCli(false);
                  setMode("new");
                  select("");
                }}
              >
                同じサーバーで鍵認証を設定
              </Button>
            </div>
          )}
          {!(operator && saved) && (
            <FormGroup label="SSH 接続先の指定" fieldId="clab-ssh-mode">
              <FormSelect
                id="clab-ssh-mode"
                value={mode}
                onChange={(_, v) => {
                  setMode(v);
                  select("");
                }}
              >
                <FormSelectOption value="new" label="新しい接続先を登録" />
                <FormSelectOption
                  value="existing"
                  label={`登録済みの接続先を使用（${candidates.length} 件）`}
                />
              </FormSelect>
            </FormGroup>
          )}
          {mode === "new" ? (
            <>
              {operator ? (
                <p>
                  まず {operator} 用の SSH
                  接続先を保存します。次に、実行サーバーの接続を切り替えて再診断します。
                </p>
              ) : (
                <p>
                  SSH
                  接続先を保存し、ホスト鍵が未登録なら登録します。その後、実行サーバーの登録に進みます。
                </p>
              )}
              {generated ? (
                <p>
                  <strong>
                    {user}@{host}:{port}
                  </strong>{" "}
                  {via ? "踏み台経由 ／ " + via : "直接接続"}　SSH
                  鍵認証（登録した専用鍵）　既知ホスト鍵ファイル {hostKey}
                </p>
              ) : (
                <>
                  {field(
                    "host",
                    "ホスト名／IP",
                    host,
                    setHost,
                    "例 192.0.2.10",
                  )}
                  {field("port", "SSH ポート", port, setPort)}
                  <FormGroup label="接続経路" fieldId="clab-ssh-via">
                    <FormSelect
                      id="clab-ssh-via"
                      value={via}
                      onChange={(_, v) => setVia(v)}
                    >
                      <FormSelectOption value="" label="直接接続" />
                      {via && !gateways.includes(via) && (
                        <FormSelectOption
                          value={via}
                          label={via + "（利用不可）"}
                          isDisabled
                        />
                      )}
                      {!gateways.length && (
                        <FormSelectOption
                          value="none"
                          label="踏み台経由（利用できる経路なし）"
                          isDisabled
                        />
                      )}
                      {gateways.map((id) => (
                        <FormSelectOption
                          key={id}
                          value={id}
                          label={`踏み台経由 ／ ${id}（${profiles[routes[id].hops[0]].host}）`}
                        />
                      ))}
                    </FormSelect>
                  </FormGroup>
                  <p>
                    この接続先は実行サーバー専用です。ラボ機器への中継は許可しません。
                    踏み台経由には「SSH
                    接続先・踏み台」で登録した鍵でログインでき、接続先の IP
                    とポートを許可した経路が必要です。
                  </p>
                  <FormGroup label="SSH 認証方式" fieldId="clab-ssh-method">
                    <FormSelect
                      id="clab-ssh-method"
                      value={auth}
                      onChange={(_, v) => setAuth(v)}
                    >
                      <FormSelectOption
                        value="runtime-password"
                        label="パスワード認証（診断時に入力）"
                      />
                      <FormSelectOption value="stored-key" label="SSH 鍵認証" />
                    </FormSelect>
                  </FormGroup>
                  {keyAuth && (
                    <>
                      {field("user", "SSH ユーザー名", user, setUser)}
                      {field("ref", "登録済みの秘密鍵参照", ref, setRef)}
                      <details className="clab-advanced">
                        <summary>新しい秘密鍵を登録</summary>
                        <SSHCredentialInput
                          sourceId={source.id}
                          profileId={profileId}
                          request={request}
                          onRegistered={setRef}
                        />
                      </details>
                    </>
                  )}
                </>
              )}
              <details className="clab-advanced">
                <summary>SSH 詳細設定</summary>
                {field("id", "接続先 ID", profile, setProfile, profileId)}
                {field("route", "経路 ID", route, setRoute, routeId)}
                {generated ? (
                  <p>
                    登録済みの秘密鍵参照　<code>{ref}</code>
                  </p>
                ) : (
                  field(
                    "trust",
                    "既知ホスト鍵ファイル",
                    trust,
                    setTrust,
                    hostKey,
                  )
                )}
                <Checkbox
                  id="clab-ssh-cli"
                  label="CLI からの利用も許可する"
                  isChecked={cli}
                  onChange={(_, v) => setCli(v)}
                />
              </details>
              {problem && <p>{problem}</p>}
              <Button
                variant={operator && !checked ? "primary" : "secondary"}
                isDisabled={!!problem || busy}
                onClick={() =>
                  perform(async () => {
                    const result = await request(base + "/preview", body);
                    setPreview({ signature, ...result });
                  })
                }
              >
                SSH 接続先の差分を確認
              </Button>
              {checked && (
                <>
                  <p>
                    接続先 {profileId} ／ 経路 {routeId} を共通 SSH
                    定義に追加します。定義変更後は他の SSH
                    実行サーバーも再確認が必要です。まだ接続しません。
                  </p>
                  <p>
                    利用可能な Project{" "}
                    {allowed.includes("*")
                      ? "すべて（今後作成する Project を含む）"
                      : available.map((p) => p.name).join("、")}
                    　利用元　{cli ? "Web と CLI" : "Web のみ"}
                  </p>
                  <details className="clab-advanced" open={!operator}>
                    <summary>SSH 接続先の差分（YAML）</summary>
                    <pre
                      className="definition-code"
                      style={{
                        whiteSpace: "pre-wrap",
                        overflowWrap: "anywhere",
                      }}
                    >
                      {preview.diff}
                    </pre>
                  </details>
                  {field("reason", "SSH 接続先の登録理由", reason, setReason)}
                  {field(
                    "password",
                    "Alred 管理者のパスワード（SSH 接続先の登録）",
                    password,
                    setPassword,
                    "",
                    true,
                  )}
                  <p>
                    現在 Alred
                    にログインしている管理者のパスワードを入力します。SSH
                    接続先には送信しません。
                  </p>
                  <Button
                    isDisabled={busy || !password || !reason.trim()}
                    onClick={() =>
                      perform(async () => {
                        await request(base + "/save", {
                          ...body,
                          confirmation: preview.confirmation,
                          current_password: password,
                          reason,
                        });
                        setPreview(undefined);
                        setReason("");
                        setSource(undefined);
                        setMode("existing");
                        if (!mounted.current) return;
                        choose(profileId);
                        setSaved(profileId);
                        setScope(diagnosisProject || "");
                        setSource(await read());
                        if (operator && mounted.current)
                          requestAnimationFrame(() =>
                            document
                              .getElementById("clab-registration")
                              ?.focus(),
                          );
                      })
                    }
                  >
                    確認した SSH 接続先を保存
                  </Button>
                </>
              )}
            </>
          ) : (
            <>
              {saved && (
                <Alert
                  isInline
                  variant="success"
                  title={
                    operator
                      ? "SSH 接続先 " +
                        saved +
                        " を保存しました。次は「" +
                        operator +
                        " に切り替えて再診断」です。"
                      : "SSH 接続先を保存しました。ホスト鍵の登録状況を確認し、下の実行サーバー登録に進んでください。"
                  }
                />
              )}
              {operator && saved ? (
                <Button variant="link" onClick={() => setSaved("")}>
                  別の接続先を選ぶ
                </Button>
              ) : (
                <FormGroup
                  label="登録済みの SSH 接続先"
                  fieldId="clab-server-profile"
                >
                  <FormSelect
                    id="clab-server-profile"
                    value={selected}
                    onChange={(_, id) => select(id)}
                  >
                    <FormSelectOption
                      value=""
                      label="接続先を選択してください"
                    />
                    {selected && !candidates.includes(selected) && (
                      <FormSelectOption
                        value={selected}
                        label={selected + "（利用不可）"}
                        isDisabled
                      />
                    )}
                    {candidates.map((id) => (
                      <FormSelectOption
                        key={id}
                        value={id}
                        label={`${profiles[id].host}:${profiles[id].port} ／ ${id}`}
                      />
                    ))}
                  </FormSelect>
                </FormGroup>
              )}
              {!candidates.length && (
                <p>
                  有効なサーバー用接続先がありません。「新しい接続先を登録」を選んでください。
                </p>
              )}
              {item && (
                <>
                  {!(operator && saved) && (
                    <p>
                      {item.server_via
                        ? "踏み台経由 ／ " + item.server_via
                        : "直接接続"}{" "}
                      {item.allowed_auth_methods
                        .map((a) =>
                          a === "stored-key" ? "SSH 鍵認証" : "パスワード認証",
                        )
                        .join(" ／ ")}
                      　既知ホスト鍵ファイル {item.host_key_ref}
                    </p>
                  )}
                  {wrongUser && (
                    <Alert
                      isInline
                      variant="warning"
                      title={operator + " 用の SSH 接続先を選んでください。"}
                    />
                  )}
                  {!wrongUser && !ready && !busy && (
                    <p>
                      利用可能な Project と SSH 接続先・経路の Web
                      利用許可を確認してください。
                    </p>
                  )}
                  {ready && permitted.length < available.length && (
                    <p>SSH の許可範囲内の Project のみ利用できます。</p>
                  )}
                  {item.server_via && (!operator || trusted !== trustKey) && (
                    <FormGroup
                      label="ホスト鍵確認に利用する Project"
                      fieldId="clab-ssh-project"
                    >
                      <FormSelect
                        id="clab-ssh-project"
                        value={scope}
                        onChange={(_, id) => setScope(id)}
                      >
                        <FormSelectOption
                          value=""
                          label="Project を選択してください"
                        />
                        {permitted.map((p) => (
                          <FormSelectOption
                            key={p.id}
                            value={p.id}
                            label={p.name}
                          />
                        ))}
                      </FormSelect>
                    </FormGroup>
                  )}
                  <ServerHostTrust
                    key={JSON.stringify([selected, source.revision])}
                    profile={selected}
                    viaProject={
                      permitted.some((p) => p.id === scope) ? scope : undefined
                    }
                    request={request}
                    expectedRevision={source.revision}
                    onReady={
                      operator
                        ? (ok) => setTrusted(ok ? trustKey : "")
                        : undefined
                    }
                    onRegistrationStatus={
                      operator
                        ? undefined
                        : (ok) => setTrusted(ok ? trustKey : "")
                    }
                    onSaved={() => setSaved("")}
                  />
                </>
              )}
            </>
          )}
        </>
      )}
    </fieldset>
  );
}

export async function readServerDefinitions(
  request: (path: string) => Promise<any>,
) {
  const sources = await request("admin/definitions");
  const item = sources.items.find((s: any) => s.kind === "ssh_bastion");
  if (!item) throw Error("SSH 定義を取得できません。");
  const value = await request("admin/definitions/" + item.id);
  if (!value.document || value.error)
    throw Error(value.error || "SSH 定義を確認してください。");
  return value;
}
export async function supportsDirectSetup(
  request: (path: string) => Promise<any>,
  id: string,
  hasPolicy: boolean,
) {
  const { document } = await readServerDefinitions(request);
  const profile: Profile | undefined = document.ssh_profiles?.[id];
  const routes: Route[] = Object.values(document.ssh_routes || {});
  return (
    !!profile?.enabled &&
    !profile.server_via &&
    profile.purposes.length === 1 &&
    profile.purposes.includes("server") &&
    (hasPolicy || profile.allowed_auth_methods.includes("stored-key")) &&
    routes.filter(
      (r) =>
        r.hops.length === 1 &&
        r.hops[0] === id &&
        r.enabled !== false &&
        permits(r.allowed_origins, "web"),
    ).length === 1
  );
}
