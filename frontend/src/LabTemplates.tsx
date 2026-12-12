import { CliCode } from "./OfflineAnalysis";
import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  Form,
  FormGroup,
  TextArea,
  TextInput,
  Title,
} from "@patternfly/react-core";
const initial =
  "api_version: alred/v1\nkind: LabTransformParameters\nmetadata:\n  name: lab-default\nspec:\n  management:\n    ipv4_subnet: 192.0.2.0/24\n";
export function LabTemplates({
  server,
  get,
  change,
}: {
  server: string;
  get: (path: string, body?: object) => Promise<any>;
  change: (path: string, body: object, revision: number) => Promise<any>;
}) {
  const [data, setData] = useState<any>(null);
  const [id, setId] = useState("");
  const [document, setDocument] = useState(initial);
  const [enabled, setEnabled] = useState(true);
  const [isDefault, setDefault] = useState(false);
  const [password, setPassword] = useState("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  async function load() {
    setData(
      await get(`admin/lab-templates?server_id=${encodeURIComponent(server)}`),
    );
  }
  useEffect(() => {
    let active = true;
    get(`admin/lab-templates?server_id=${encodeURIComponent(server)}`)
      .then((v) => {
        if (active) setData(v);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [server]);
  function edit(item: any, clone = false) {
    setId(clone ? item.id + "-copy" : item.id);
    setDocument(item.document);
    setEnabled(item.enabled);
    setDefault(!clone && data.default_id === item.id);
    setPassword("");
    setReason("");
    setMessage("");
  }
  async function save() {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const result = await change(
        "admin/lab-templates",
        {
          server_id: server,
          template_id: id,
          revision: data.revision,
          document,
          enabled,
          default: isDefault,
          current_password: password,
          reason,
        },
        data.revision,
      );
      setData(result);
      setMessage(
        "テンプレートを保存しました。生成済み Lab は変更していません。",
      );
    } catch (e: any) {
      setError(e.message);
    } finally {
      setPassword("");
      setBusy(false);
    }
  }
  return (
    <section>
      <Title headingLevel="h2">変換テンプレート — {server}</Title>
      <p>
        サーバーごとに複数保存できます。既定の変更だけで Lab
        へ適用しません。Image は別の実行定義で管理します。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {message && <Alert isInline variant="success" title={message} />}
      <Button
        variant="link"
        isDisabled={busy}
        onClick={() => void load().catch((e) => setError(e.message))}
      >
        テンプレート一覧を再読込
      </Button>
      {data && (
        <>
          <div style={{ overflowX: "auto" }}>
            <table
              className="pf-v6-c-table pf-m-compact"
              aria-label="変換テンプレート一覧"
            >
              <thead>
                <tr>
                  {["ID", "revision", "状態", "既定", "操作"].map((v) => (
                    <th key={v}>{v}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {data.items.map((v: any) => (
                  <tr key={v.id}>
                    <td>{v.id}</td>
                    <td>{v.revision}</td>
                    <td>{v.enabled ? "有効" : "無効"}</td>
                    <td>{v.id === data.default_id ? "既定" : "—"}</td>
                    <td>
                      <Button
                        variant="link"
                        isDisabled={busy}
                        onClick={() => edit(v)}
                        aria-label={`${v.id} を編集`}
                      >
                        編集
                      </Button>
                      <Button
                        variant="link"
                        isDisabled={busy}
                        onClick={() => edit(v, true)}
                        aria-label={`${v.id} を複製`}
                      >
                        複製
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Form>
            <FormGroup label="Template ID" fieldId="template-id">
              <TextInput
                id="template-id"
                value={id}
                onChange={(_, v) => setId(v)}
              />
            </FormGroup>
            <FormGroup
              label="変換テンプレート YAML"
              fieldId="template-document"
            >
              <TextArea
                id="template-document"
                value={document}
                rows={12}
                onChange={(_, v) => setDocument(v)}
              />
            </FormGroup>
            <Checkbox
              id="template-enabled"
              label="テンプレートを有効にする"
              isChecked={enabled}
              onChange={(_, v) => {
                setEnabled(v);
                if (!v) setDefault(false);
              }}
            />
            <Checkbox
              id="template-default"
              label="このサーバーの既定テンプレートにする"
              isChecked={isDefault}
              isDisabled={!enabled}
              onChange={(_, v) => setDefault(v)}
            />
            <FormGroup
              label="テンプレート保存の再認証パスワード"
              fieldId="template-password"
            >
              <TextInput
                id="template-password"
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(_, v) => setPassword(v)}
              />
            </FormGroup>
            <FormGroup label="テンプレート変更理由" fieldId="template-reason">
              <TextInput
                id="template-reason"
                value={reason}
                onChange={(_, v) => setReason(v)}
              />
            </FormGroup>
            <Button
              isDisabled={busy || !id || !password || !reason.trim()}
              onClick={() => void save()}
            >
              テンプレートを保存
            </Button>
          </Form>
          <Button
            variant="link"
            onClick={() => {
              const url = URL.createObjectURL(
                new Blob([document], { type: "application/yaml" }),
              );
              const anchor = window.document.createElement("a");
              anchor.href = url;
              anchor.download = "lab-template.yaml";
              anchor.click();
              window.setTimeout(() => URL.revokeObjectURL(url), 1000);
            }}
          >
            テンプレート YAML を取得
          </Button>
          <p>
            同等の CLI：取得した lab-template.yaml を CLI の実行 directory
            へ配置してください。
          </p>
          {id && (
            <CliCode
              label="テンプレート保存の CLI"
              code={[
                "alred",
                "clab-server",
                "template",
                "--store",
                data.store_path,
                "--server-id",
                server,
                "--id",
                id,
                "--yaml",
                "lab-template.yaml",
                "--revision",
                String(data.revision),
                ...(enabled ? [] : ["--disabled"]),
                ...(isDefault ? ["--default"] : []),
              ]
                .map((v) => "'" + String(v).replaceAll("'", "'\\''") + "'")
                .join(" ")}
            />
          )}
        </>
      )}
    </section>
  );
}
