import React, { useEffect, useState } from "react";
import { CliCode } from "./OfflineAnalysis";
import { LabTemplates } from "./LabTemplates";
import { ClabProbe, ClabEnvironment } from "./ClabProbe";
import {
  Alert,
  Button,
  Checkbox,
  Form,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";

type Config = {
  name: string;
  transport: string;
  ssh_profile: string | null;
  runtime_root: string;
  docker_endpoint: string;
  allowed_projects: string[];
  enabled: boolean;
};
type Server = Config & { id: string; revision: number };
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
}: {
  busy: boolean;
  get: (path: string, body?: object) => Promise<any>;
  change: (path: string, body: object, revision: number) => Promise<any>;
}) {
  const [data, setData] = useState<any>(null),
    [draft, setDraft] = useState<Server>(initial);
  const [password, setPassword] = useState(""),
    [reason, setReason] = useState("");
  const [error, setError] = useState(""),
    [message, setMessage] = useState("");
  const [probeServer, setProbeServer] = useState("");
  const [templateServer, setTemplateServer] = useState("");
  function reload() {
    get("admin/clab-servers")
      .then(setData)
      .catch((e) => setError(e.message));
  }
  useEffect(() => {
    let active = true;
    get("admin/clab-servers")
      .then((v) => {
        if (active) setData(v);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, []);
  function edit(server: Server) {
    setDraft({ ...server, allowed_projects: [...server.allowed_projects] });
    setPassword("");
    setReason("");
    setMessage("");
    setError("");
  }
  async function save() {
    setError("");
    setMessage("");
    const { id, revision, ...config } = draft;
    try {
      const result = await change(
        "admin/clab-servers",
        { id, revision, config, current_password: password, reason },
        revision,
      );
      setDraft(result);
      setData(await get("admin/clab-servers"));
      setReason("");
      setMessage(
        "実行サーバーを保存しました。登録だけでは接続・起動しません。",
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPassword("");
    }
  }
  const text = (
    key: "id" | "name" | "runtime_root" | "docker_endpoint",
    label: string,
  ) => (
    <FormGroup label={label} fieldId={`clab-server-${key}`} key={key}>
      <TextInput
        id={`clab-server-${key}`}
        value={draft[key]}
        isDisabled={busy || (key === "id" && draft.revision > 0)}
        onChange={(_, value) => setDraft({ ...draft, [key]: value })}
      />
    </FormGroup>
  );
  return (
    <section>
      <Title headingLevel="h1">Containerlab 実行サーバー</Title>
      <p>
        ローカルまたは SSH 接続の実行サーバーを登録し、利用可能な Project
        を管理します。変更後は環境確認が失効します。
      </p>
      <Alert
        isInline
        variant="info"
        title="ローカル・SSH の環境確認に対応しています。生成結果から転送と実行用フォルダーの準備を行えます。起動は外部 CLI の明示操作です。登録や環境情報の取得だけでは起動可能と判定しません。"
      />
      {error && <Alert isInline variant="danger" title={error} />}
      {message && <Alert isInline variant="success" title={message} />}
      {data && (
        <>
          <div style={{ overflowX: "auto" }}>
            <table
              className="pf-v6-c-table pf-m-compact"
              aria-label="Containerlab 実行サーバー一覧"
            >
              <thead>
                <tr>
                  {[
                    "ID / 名前",
                    "接続方式",
                    "利用可能 Project",
                    "状態",
                    "環境確認",
                    "操作",
                  ].map((h) => (
                    <th key={h}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {data.items.map((item: any) => (
                  <tr key={item.server.id}>
                    <td>
                      {item.server.id} / {item.server.name}
                    </td>
                    <td>
                      {item.server.transport === "local"
                        ? "ローカル"
                        : `SSH: ${item.server.ssh_profile}`}
                    </td>
                    <td>
                      {item.server.allowed_projects
                        .map((p: string) =>
                          p === "*"
                            ? "すべて"
                            : data.projects.find((v: any) => v.id === p)
                                ?.name || p,
                        )
                        .join(", ")}
                    </td>
                    <td>
                      {item.server.enabled ? "有効" : "無効"} / revision{" "}
                      {item.server.revision}
                    </td>
                    <td>
                      {item.environment_confirmed
                        ? "環境取得済み（起動未確認）"
                        : "未確認"}
                    </td>
                    <td>
                      <Button
                        variant="link"
                        isDisabled={busy}
                        onClick={() => edit(item.server)}
                        aria-label={`${item.server.name} を編集`}
                      >
                        編集
                      </Button>
                      <Button
                        variant="link"
                        isDisabled={busy}
                        onClick={() => setProbeServer(item.server.id)}
                        aria-label={`${item.server.name} の環境情報`}
                      >
                        環境情報
                      </Button>
                      <Button
                        variant="link"
                        isDisabled={busy}
                        onClick={() => setTemplateServer(item.server.id)}
                        aria-label={`${item.server.name} の変換テンプレート`}
                      >
                        変換テンプレート
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {templateServer && (
            <LabTemplates
              key={templateServer}
              server={templateServer}
              get={get}
              change={change}
            />
          )}
          {!data.items.length && <p>実行サーバーは未登録です。</p>}
          {data.items
            .filter((item: any) => item.server.id === probeServer)
            .map((item: any) => (
              <React.Fragment key={item.server.id + ":" + item.server.revision}>
                <ClabProbe
                  server={item.server}
                  projects={data.projects}
                  busy={busy}
                  get={get}
                  change={change}
                  refreshed={reload}
                />
                <ClabEnvironment item={item} />
              </React.Fragment>
            ))}
          <Button
            variant="secondary"
            isDisabled={busy}
            onClick={() => edit({ ...initial(), id: "", name: "" })}
          >
            新しい実行サーバー
          </Button>
          <Title headingLevel="h2">
            {draft.revision ? "実行サーバーを編集" : "実行サーバーを登録"}
          </Title>
          <Form onSubmit={(e) => e.preventDefault()}>
            {text("id", "server ID")}
            {text("name", "表示名")}
            <FormGroup label="接続方式" fieldId="clab-server-transport">
              <FormSelect
                id="clab-server-transport"
                value={draft.transport}
                isDisabled={busy}
                onChange={(_, value) =>
                  setDraft({
                    ...draft,
                    transport: value,
                    ssh_profile: value === "local" ? null : "",
                  })
                }
              >
                <FormSelectOption value="local" label="ローカルサーバー" />
                <FormSelectOption value="ssh" label="SSH 接続の外部サーバー" />
              </FormSelect>
            </FormGroup>
            {draft.transport === "ssh" && (
              <FormGroup
                label="共通 SSH profile ID"
                fieldId="clab-server-profile"
              >
                <TextInput
                  id="clab-server-profile"
                  value={draft.ssh_profile || ""}
                  isDisabled={busy}
                  onChange={(_, value) =>
                    setDraft({ ...draft, ssh_profile: value })
                  }
                />
                <p>
                  「SSH 接続先・踏み台」で server 用途を許可した profile
                  を指定します。認証情報はここには保存しません。環境確認時に
                  Project・経路・ホスト鍵を照合します。
                </p>
              </FormGroup>
            )}
            {text("runtime_root", "実行サーバー上の管理 root（絶対 path）")}
            {text("docker_endpoint", "Docker Unix socket")}
            <FormGroup label="利用可能 Project">
              <Checkbox
                id="clab-server-all-projects"
                label="すべての Project（今後作成する Project を含む）"
                isDisabled={busy}
                isChecked={draft.allowed_projects.includes("*")}
                onChange={(_, checked) =>
                  setDraft({ ...draft, allowed_projects: checked ? ["*"] : [] })
                }
              />
              {!draft.allowed_projects.includes("*") &&
                data.projects.map((p: any) => (
                  <Checkbox
                    key={p.id}
                    id={`clab-server-project-${p.id}`}
                    label={p.name}
                    isDisabled={busy}
                    isChecked={draft.allowed_projects.includes(p.id)}
                    onChange={(_, checked) =>
                      setDraft({
                        ...draft,
                        allowed_projects: checked
                          ? [...draft.allowed_projects, p.id]
                          : draft.allowed_projects.filter((id) => id !== p.id),
                      })
                    }
                  />
                ))}
            </FormGroup>
            <Checkbox
              id="clab-server-enabled"
              label="利用を許可する"
              isDisabled={busy}
              isChecked={draft.enabled}
              onChange={(_, checked) =>
                setDraft({ ...draft, enabled: checked })
              }
            />
            <FormGroup
              label="管理者の現在のパスワード"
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
            <FormGroup label="変更理由" fieldId="clab-server-reason">
              <TextInput
                id="clab-server-reason"
                value={reason}
                isDisabled={busy}
                onChange={(_, value) => setReason(value)}
              />
            </FormGroup>
            <Button
              isLoading={busy}
              isDisabled={
                busy ||
                !draft.id ||
                !draft.name ||
                !draft.allowed_projects.length ||
                !password ||
                !reason.trim()
              }
              onClick={save}
            >
              登録・更新
            </Button>
          </Form>
          {data?.store_path && (
            <section>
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
            </section>
          )}
        </>
      )}
    </section>
  );
}
