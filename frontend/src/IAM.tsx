import { ApprovalPolicy } from "./ApprovalPolicy";
import { UserPicker } from "./UserPicker";
import { ProjectInventory } from "./ProjectInventory";
import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Checkbox,
  Form,
  FormGroup,
  TextInput,
  Title,
} from "@patternfly/react-core";
const roles: Record<string, string> = {
  owner: "オーナー",
  administrator: "管理者",
  editor: "編集者",
  viewer: "閲覧者",
  browser: "参照者",
};
type Member = {
  user_id: string;
  username: string;
  direct: string[];
  inherited: { role: string; scope_id: string; scope_name: string }[];
  effective: string[];
  editable: boolean;
};
type View = {
  scope: { id: string; name: string; kind: string };
  revision: number;
  can_manage: boolean;
  allowed_roles: string[];
  members: Member[];
};
export type IAMPage = "members" | "inventory" | "projects" | "accounts";
type Props = {
  systemAdmin: boolean;
  definitionRequest?: (path: string, body?: object, revision?: number) => Promise<any>;
  projectId: string;
  inventoryScopeId: string;
  scopeId: string;
  busy: boolean;
  accounts: React.ReactNode;
  get: (path: string) => Promise<any>;
  change: (path: string, body: object, revision?: number) => Promise<any>;
};
function input(
  id: string,
  label: string,
  value: string,
  set: (s: string) => void,
  password = false,
) {
  return (
    <FormGroup label={label} fieldId={id} isRequired>
      <TextInput
        id={id}
        aria-label={label}
        value={value}
        type={password ? "password" : "text"}
        maxLength={password ? 128 : 512}
        autoComplete={password ? "current-password" : "off"}
        isRequired
        onChange={(_, v) => set(v)}
      />
    </FormGroup>
  );
}
function Reauth({
  reason,
  setReason,
  password,
  setPassword,
}: {
  reason: string;
  setReason: (s: string) => void;
  password: string;
  setPassword: (s: string) => void;
}) {
  return (
    <>
      {input("iam-reason", "変更理由", reason, setReason)}
      {input(
        "iam-password",
        "自分の現在のパスワード",
        password,
        setPassword,
        true,
      )}
    </>
  );
}
function Projects({
  get,
  change,
  busy,
}: Pick<Props, "get" | "change" | "busy">) {
  const [items, setItems] = useState<any[]>([]),
    [workspace, setWorkspace] = useState(""),
    [createBase, setCreateBase] = useState(""),
    [revision, setRevision] = useState(0),
    [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  const [editing, setEditing] = useState(false),
    [mode, setMode] = useState<"register" | "create">("register"),
    [preview, setPreview] = useState<{
      root: string;
      directory: string;
    } | null>(null),
    [checking, setChecking] = useState(false);
  const [directory, setDirectory] = useState(""),
    [name, setName] = useState(""),
    [environment, setEnvironment] = useState(""),
    [owner, setOwner] = useState(""),
    [reason, setReason] = useState(""),
    [password, setPassword] = useState("");
  useEffect(() => {
    let live = true;
    get("admin/projects")
      .then((d) => {
        if (live) {
          setItems(d.items);
          setWorkspace(d.workspace);
          setCreateBase(d.create_base);
        }
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [revision]);
  const cancel = () => {
    setEditing(false);
    setPreview(null);
    setPassword("");
    setReason("");
  };
  const begin = (next: "register" | "create") => {
    cancel();
    setEditing(true);
    setMode(next);
    setDirectory("");
    setName("");
    setEnvironment("");
    setOwner("");
    setError("");
    setNotice("");
  };
  const relative = mode === "create" ? `projects/${directory}` : directory;
  const pathStyle = { overflowWrap: "anywhere" as const };
  return (
    <Card>
      <CardBody>
        <Title headingLevel="h1">Project 管理</Title>
        <p>
          Project
          の保存先とアクセス権を準備します。登録後は左メニューの「機器台帳」から
          hosts の取込・Fabric の生成へ進めます。
        </p>
        {workspace && (
          <p>
            サーバーの workspace: <code style={pathStyle}>{workspace}</code>
          </p>
        )}
        {createBase && (
          <p>
            新規作成先: <code style={pathStyle}>{createBase}</code> 配下
          </p>
        )}
        <p>
          パスは WebUI サーバー上のものです。利用者 PC
          のパスではありません。workspace は起動時の
          --workspace、省略時は起動ディレクトリです。
        </p>
        {error && <Alert variant="danger" title={error} isInline />}
        {notice && <Alert variant="success" title={notice} isInline />}
        <fieldset
          disabled={busy || checking}
          className="account-action-boundary"
        >
          {!editing ? (
            <>
              <div className="account-toolbar">
                <Button isDisabled={!workspace} onClick={() => begin("create")}>
                  新規 Project 領域を作成
                </Button>
                <Button
                  isDisabled={!workspace}
                  variant="secondary"
                  onClick={() => begin("register")}
                >
                  既存ディレクトリを登録
                </Button>
                <Button
                  variant="secondary"
                  onClick={() => {
                    setError("");
                    setRevision((r) => r + 1);
                  }}
                >
                  Project 一覧を更新
                </Button>
              </div>
              <div
                className="account-table-scroll"
                role="region"
                aria-label="Project 一覧"
                tabIndex={0}
              >
                <table className="account-table iam-table">
                  <thead>
                    <tr>
                      <th>Project</th>
                      <th>環境</th>
                      <th>登録 directory</th>
                      <th>状態</th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((p) => (
                      <tr key={p.id}>
                        <th scope="row">{p.name}</th>
                        <td>{p.environment}</td>
                        <td style={pathStyle}>{p.root}</td>
                        <td>管理範囲登録済み・台帳未公開</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {!items.length && <p>登録済みの Project はありません。</p>}
            </>
          ) : (
            <Form
              className="account-create"
              onSubmit={async (e) => {
                e.preventDefault();
                setError("");
                if (!preview) {
                  setChecking(true);
                  try {
                    const query = new URLSearchParams({
                      directory: relative,
                      mode,
                    });
                    const result = await get(
                      `admin/projects/directory?${query}`,
                    );
                    setPreview(result);
                  } catch (e) {
                    setError((e as Error).message);
                  } finally {
                    setChecking(false);
                  }
                  return;
                }
                try {
                  const r = await change("admin/projects", {
                    directory: preview.directory,
                    mode,
                    expected_root: preview.root,
                    name,
                    environment,
                    owner_username: owner.trim().toLowerCase(),
                    reason,
                    current_password: password,
                  });
                  cancel();
                  setNotice(
                    `${r.name} を${mode === "create" ? "作成・登録" : "登録"}しました。割当された利用者はヘッダーで範囲を選択できます。`,
                  );
                  setRevision((r) => r + 1);
                } catch (e) {
                  setError(
                    (e as Error).message +
                      " 一覧で結果を確認してください。自動再送はしません。新規 directory だけ残った場合は既存登録で復旧できます。",
                  );
                  setPassword("");
                  setPreview(null);
                }
              }}
            >
              <Title headingLevel="h2">
                {preview
                  ? "Project 登録内容の確認"
                  : mode === "create"
                    ? "新規 Project 領域を作成"
                    : "既存ディレクトリを登録"}
              </Title>
              {preview ? (
                <>
                  <p>
                    Project: {name} / 環境: {environment}
                  </p>
                  <p>
                    操作:{" "}
                    {mode === "create"
                      ? "空ディレクトリを新規作成して登録"
                      : "既存ディレクトリを登録（内容は変更しません）"}
                  </p>
                  <p>
                    サーバーで確認した登録先:{" "}
                    <code style={pathStyle}>{preview.root}</code>
                  </p>
                  <Alert
                    variant="warning"
                    title={`${owner.trim().toLowerCase()} に Project 全体のオーナーを付与します。将来の基盤・Fabric・共通領域にも継承します。`}
                    isInline
                  />
                  <Reauth {...{ reason, setReason, password, setPassword }} />
                </>
              ) : (
                <>
                  {input(
                    "project-directory",
                    mode === "create"
                      ? "新規ディレクトリ名"
                      : "workspace 配下の既存 directory",
                    directory,
                    setDirectory,
                  )}
                  {mode === "create" ? (
                    <p>
                      例:
                      lab-a。英数字で始まる英数字・ハイフン・アンダースコアの
                      1〜64 文字。projects 配下に空ディレクトリを作成します。
                    </p>
                  ) : (
                    <p>
                      例: projects/lab-a。サーバー上に存在する workspace
                      相対パスを入力してください。絶対パスや symlink
                      は指定できません。
                    </p>
                  )}
                  <p>
                    入力中の相対パス:{" "}
                    <code style={pathStyle}>{relative || "未入力"}</code>
                    （保存前にサーバーで確認します）
                  </p>
                  {input("project-name", "Project 表示名", name, setName)}
                  {input(
                    "project-environment",
                    "環境",
                    environment,
                    setEnvironment,
                  )}
                  {input(
                    "project-owner",
                    "最初のオーナーのユーザー名",
                    owner,
                    setOwner,
                  )}
                  <p>
                    オーナーは初回パスワード変更を完了した既存ユーザーを指定します。自分を指定する場合も明示が必要です。
                  </p>
                </>
              )}
              <div className="account-toolbar">
                <Button type="submit">
                  {checking
                    ? "登録先を確認中…"
                    : preview
                      ? mode === "create"
                        ? "再認証して Project を作成・登録"
                        : "再認証して Project を登録"
                      : "登録内容を確認"}
                </Button>
                {preview && (
                  <Button
                    variant="secondary"
                    onClick={() => {
                      setPreview(null);
                      setPassword("");
                      setError("");
                    }}
                  >
                    入力に戻る
                  </Button>
                )}
                <Button variant="link" onClick={cancel}>
                  キャンセル
                </Button>
              </div>
            </Form>
          )}
        </fieldset>
      </CardBody>
    </Card>
  );
}
function Members({
  scopeId,
  get,
  change,
  busy,
}: Pick<Props, "scopeId" | "get" | "change" | "busy">) {
  const [view, setView] = useState<View | null>(null),
    [tick, setTick] = useState(0),
    [error, setError] = useState(""),
    [notice, setNotice] = useState(""),
    [loading, setLoading] = useState(true);
  const [mode, setMode] = useState<"list" | "member" | "child">("list"),
    [confirm, setConfirm] = useState(false),
    [target, setTarget] = useState(""),
    [next, setNext] = useState<string[]>(["browser"]),
    [name, setName] = useState(""),
    [reason, setReason] = useState(""),
    [password, setPassword] = useState("");
  useEffect(() => {
    let live = true;
    setView(null);
    setLoading(true);
    if (!scopeId) {
      setLoading(false);
      return;
    }
    get(`iam/scopes/${encodeURIComponent(scopeId)}`)
      .then((d) => {
        if (live) setView(d);
      })
      .catch((e) => {
        if (live) setError(e.message);
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [scopeId, tick]);
  const reset = () => {
    setMode("list");
    setConfirm(false);
    setPassword("");
    setReason("");
  };
  const existing = view?.members.find(
    (m) => m.username === target.trim().toLowerCase(),
  );
  const inherited = existing?.inherited || [];
  const names = (rs: string[]) => rs.map((r) => roles[r]).join("・") || "なし";
  const refresh = () => {
    reset();
    setError("");
    setTick((v) => v + 1);
  };
  return (
    <Card>
      <CardBody>
        <Title headingLevel="h1">IAM — メンバーとロール</Title>
        {!scopeId && (
          <p>ヘッダーで Project・基盤・Fabric を選択してください。</p>
        )}
        {error && <Alert variant="danger" title={error} isInline />}
        {notice && <Alert variant="success" title={notice} isInline />}
        {loading && <p role="status">読み込み中…</p>}
        <fieldset disabled={busy} className="account-action-boundary">
          {scopeId && (
            <Button variant="secondary" onClick={refresh}>
              権限を再取得
            </Button>
          )}
          {view && (
            <>
              <p>
                対象: {view.scope.name} / 確認した revision: {view.revision}
              </p>
              {!view.can_manage && (
                <p>
                  自分の割当だけを表示しています。変更にはこの範囲のオーナー権限が必要です。
                </p>
              )}
              {mode === "list" ? (
                <>
                  {view.can_manage && (
                    <div className="account-toolbar">
                      <Button
                        onClick={() => {
                          setTarget("");
                          setNext(["browser"]);
                          setMode("member");
                          setError("");
                          setNotice("");
                        }}
                      >
                        アクセスを許可
                      </Button>
                      {["project", "infrastructure"].includes(
                        view.scope.kind,
                      ) && (
                        <Button
                          variant="secondary"
                          onClick={() => {
                            setMode("child");
                            setName("");
                            setError("");
                            setNotice("");
                          }}
                        >
                          {view.scope.kind === "project"
                            ? "基盤を追加"
                            : "Fabric を追加"}
                        </Button>
                      )}
                    </div>
                  )}
                  <div
                    className="account-table-scroll"
                    role="region"
                    aria-label="選択範囲のメンバー一覧"
                    tabIndex={0}
                  >
                    <table className="account-table iam-table">
                      <thead>
                        <tr>
                          <th>ユーザー名</th>
                          <th>直接付与</th>
                          <th>継承元とロール</th>
                          <th>実効ロール</th>
                          <th>操作</th>
                        </tr>
                      </thead>
                      <tbody>
                        {view.members.map((m) => (
                          <tr key={m.user_id}>
                            <th scope="row">{m.username}</th>
                            <td>{names(m.direct)}</td>
                            <td>
                              {m.inherited.length
                                ? m.inherited.map((g, i) => (
                                    <div key={i}>
                                      {g.scope_name}: {roles[g.role]}（継承）
                                    </div>
                                  ))
                                : "なし"}
                            </td>
                            <td>{names(m.effective)}</td>
                            <td>
                              {m.editable ? (
                                <Button
                                  variant="secondary"
                                  onClick={() => {
                                    setTarget(m.username);
                                    setNext(m.direct);
                                    setMode("member");
                                    setError("");
                                    setNotice("");
                                  }}
                                >
                                  編集
                                </Button>
                              ) : (
                                "参照のみ"
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <p>
                    継承は付与元で変更します。下位へ弱いロールを追加しても、上位の権限は消えません。
                  </p>
                </>
              ) : (
                <Form
                  className="account-create"
                  onSubmit={async (e) => {
                    e.preventDefault();
                    setError("");
                    if (!confirm) {
                      setConfirm(true);
                      return;
                    }
                    try {
                      await change(
                        `iam/scopes/${encodeURIComponent(scopeId)}/${mode === "member" ? "members" : "children"}`,
                        {
                          ...(mode === "member"
                            ? {
                                username: target.trim().toLowerCase(),
                                roles: next,
                              }
                            : {
                                name,
                                kind:
                                  view.scope.kind === "project"
                                    ? "infrastructure"
                                    : "fabric",
                              }),
                          revision: view.revision,
                          current_password: password,
                          reason,
                        },
                        view.revision,
                      );
                      reset();
                      setNotice(
                        "変更を保存しました。現在の権限を再取得しました。",
                      );
                      setTick((t) => t + 1);
                    } catch (e) {
                      setError(
                        (e as Error).message +
                          " 結果が不明な場合は権限を再取得してください。自動再送はしません。",
                      );
                      setPassword("");
                      setConfirm(false);
                    }
                  }}
                >
                  <Title headingLevel="h2">
                    {confirm
                      ? "変更内容の確認"
                      : mode === "member"
                        ? "ロール割当を編集"
                        : "管理範囲を追加"}
                  </Title>
                  {confirm ? (
                    <>
                      <p>対象範囲: {view.scope.name}</p>
                      {mode === "member" ? (
                        <>
                          <p>対象ユーザー: {target.trim().toLowerCase()}</p>
                          <p>
                            直接付与: {names(existing?.direct || [])} →{" "}
                            {names(next)}
                          </p>
                          <p>
                            継承: {names(inherited.map((g) => g.role))}（維持）
                          </p>
                          <p>
                            変更後の実効ロール:{" "}
                            {names([
                              ...new Set([
                                ...next,
                                ...inherited.map((g) => g.role),
                              ]),
                            ])}
                          </p>
                          <Alert
                            variant="warning"
                            title="直接付与の変更は配下にも継承します。他の範囲の付与やアカウントの有効・無効は変更しません。"
                            isInline
                          />
                        </>
                      ) : (
                        <>
                          <p>
                            新しい{" "}
                            {view.scope.kind === "project" ? "基盤" : "Fabric"}:{" "}
                            {name}
                          </p>
                          <p>
                            親の権限を継承します。directory・台帳は別途公開が必要です。
                          </p>
                        </>
                      )}
                      <Reauth
                        {...{ reason, setReason, password, setPassword }}
                      />
                    </>
                  ) : mode === "member" ? (
                    <>
                      <UserPicker
                        scopeId={scopeId}
                        value={target}
                        onChange={setTarget}
                        get={get}
                      />
                      <FormGroup label="この範囲への直接付与">
                        {Object.entries(roles).map(([r, label]) => (
                          <Checkbox
                            key={r}
                            id={`iam-role-${r}`}
                            label={label}
                            isChecked={next.includes(r)}
                            isDisabled={!view.allowed_roles.includes(r)}
                            onChange={(_, checked) =>
                              setNext((rs) =>
                                checked
                                  ? [...rs, r]
                                  : rs.filter((v) => v !== r),
                              )
                            }
                          />
                        ))}
                      </FormGroup>
                      <p>
                        すべて外すと直接付与を解除します。新規ユーザーはシステム管理者が「全アカウント」から作成します。
                      </p>
                      <p>
                        参照者: 保存済みデータのみ。閲覧者: 許可済み show
                        の収集まで。編集者:
                        変更・保存まで。操作機能の実装状況とは別の権限上限です。
                      </p>
                    </>
                  ) : (
                    input(
                      "scope-name",
                      view.scope.kind === "project" ? "基盤名" : "Fabric 名",
                      name,
                      setName,
                    )
                  )}
                  <div className="account-toolbar">
                    <Button type="submit">
                      {confirm ? "再認証して保存" : "変更内容を確認"}
                    </Button>
                    <Button variant="link" onClick={reset}>
                      キャンセル
                    </Button>
                  </div>
                </Form>
              )}
            </>
          )}
        </fieldset>
      </CardBody>
    </Card>
  );
}
export function IAMPanel(props: Props & { section: IAMPage }) {
  switch (props.section) {
    case "inventory":
      return (
        <ProjectInventory
          key={props.projectId + props.inventoryScopeId}
          {...props}
          scopeId={props.inventoryScopeId}
        />
      );
    case "projects":
      return props.systemAdmin ? <Projects {...props} /> : null;
    case "accounts":
      return props.systemAdmin ? props.accounts : null;
    default:
      return (
        <>
          <Members key={props.scopeId} {...props} />
          <ApprovalPolicy key={"approval-" + props.scopeId} {...props} />
        </>
      );
  }
}
