import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Checkbox,
  Form,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";
const initial = {
  name: "",
  host: "",
  port: 6514,
  transport: "tls",
  facility: 0,
  server_name: "",
  ca: "",
  client_cert: "",
  client_key: "",
  max_bytes: 8192,
};
export function SyslogSettings({
  get,
  change,
  busy,
}: {
  get: (p: string) => Promise<any>;
  change: (p: string, b: object, r?: number) => Promise<any>;
  busy: boolean;
}) {
  const [items, setItems] = useState<any[]>([]),
    [config, setConfig] = useState({ ...initial }),
    [action, setAction] = useState<any>(null),
    [creating, setCreating] = useState(false),
    [reason, setReason] = useState(""),
    [password, setPassword] = useState(""),
    [plain, setPlain] = useState(false),
    [discard, setDiscard] = useState(false),
    [error, setError] = useState(""),
    [notice, setNotice] = useState(""),
    [loading, setLoading] = useState(true);
  const reload = async () => {
    setLoading(true);
    try {
      setItems((await get("admin/syslog")).items);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  };
  useEffect(() => {
    let live = true;
    get("admin/syslog")
      .then((r) => {
        if (live) setItems(r.items);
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
  }, []);
  const input = (
    label: string,
    value: string | number,
    onChange: (s: string) => void,
    secret = false,
    disabled = false,
  ) => (
    <FormGroup label={label}>
      <TextInput
        aria-label={label}
        isDisabled={disabled}
        value={String(value)}
        type={secret ? "password" : "text"}
        autoComplete={secret ? "current-password" : "off"}
        onChange={(_, v) => onChange(v)}
        maxLength={500}
      />
    </FormGroup>
  );
  return (
    <Card>
      <CardBody>
        <Title headingLevel="h1">syslog 送信先</Title>
        <p>
          全 Project
          共通です。宛先は無効で登録し、確認後に有効化します。送信済みは通信の完了を表し、受信側での保存確認ではありません。UDP
          の到達は確認できません。
        </p>
        {error && <Alert isInline variant="danger" title={error} />}{" "}
        {notice && <Alert isInline variant="success" title={notice} />}
        <fieldset
          disabled={busy || loading}
          className="account-action-boundary"
        >
          <div className="account-toolbar">
            <Button variant="secondary" onClick={reload}>
              送信状況を更新
            </Button>
            <Button
              onClick={() => {
                setCreating(true);
                setAction(null);
                setConfig({ ...initial });
                setPassword("");
                setReason("");
                setPlain(false);
                setError("");
                setNotice("");
              }}
            >
              宛先を追加
            </Button>
          </div>
          <div className="account-table-scroll">
            <table className="account-table syslog-table">
              <thead>
                <tr>
                  <th>宛先</th>
                  <th>通信</th>
                  <th>状態</th>
                  <th>待ち／送信済み</th>
                  <th>欠落／期限切れ</th>
                  <th>最終成功／エラー</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {items.map((d) => (
                  <tr key={d.id}>
                    <td>
                      {d.config.name}
                      <br />
                      {d.config.host}:{d.config.port}
                    </td>
                    <td>{d.config.transport.toUpperCase()}</td>
                    <td>{d.enabled ? "有効" : "無効"}</td>
                    <td>
                      {d.pending} / {d.sent}
                    </td>
                    <td>
                      {d.dropped} / {d.expired}
                    </td>
                    <td>
                      {d.last_success
                        ? new Date(d.last_success * 1000).toISOString()
                        : "未送信"}
                      <br />
                      {d.last_error || "なし"}
                    </td>
                    <td>
                      {["update", "toggle", "test", "delete"].map((op) => (
                        <Button
                          key={op}
                          variant="link"
                          onClick={() => {
                            setCreating(op === "update");
                            if (op === "update") setConfig({ ...d.config });
                            setAction({
                              operation: op,
                              id: d.id,
                              revision: d.revision,
                              enabled: !d.enabled,
                              name: d.config.name,
                              pending: d.pending,
                            });
                            setDiscard(false);
                            setReason("");
                            setPassword("");
                            setError("");
                          }}
                        >
                          {op === "update"
                            ? "編集"
                            : op === "toggle"
                              ? d.enabled
                                ? "無効化"
                                : "有効化"
                              : op === "test"
                                ? "テスト送信"
                                : "削除"}
                        </Button>
                      ))}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {(creating || action) && (
            <Form
              className="account-create"
              onSubmit={async (e) => {
                e.preventDefault();
                setError("");
                try {
                  const body = creating
                    ? {
                        operation:
                          action?.operation === "update" ? "update" : "create",
                        id:
                          action?.operation === "update"
                            ? action.id
                            : undefined,
                        expected_pending:
                          action?.operation === "update"
                            ? action.pending
                            : undefined,
                        revision:
                          action?.operation === "update" ? action.revision : 1,
                        config,
                        allow_plaintext: plain,
                      }
                    : {
                        operation: action.operation,
                        id: action.id,
                        revision: action.revision,
                        enabled: action.enabled,
                        discard_pending: discard,
                      };
                  const result = await change(
                    "admin/syslog",
                    { ...body, current_password: password, reason },
                    body.revision,
                  );
                  setNotice(
                    action?.operation === "test"
                      ? `テストを受け付けました。event ID: ${result.event_id}。送信状況と受信側の記録を確認してください。`
                      : "syslog 設定を保存しました。",
                  );
                  setCreating(false);
                  setAction(null);
                  await reload();
                } catch (e) {
                  setError(
                    (e as Error).message +
                      " 状況を更新して結果を確認してください。自動再送はしません。",
                  );
                } finally {
                  setPassword("");
                }
              }}
            >
              <Title headingLevel="h2" size="lg">
                {creating
                  ? action?.operation === "update"
                    ? `${action.name} の設定編集`
                    : "新しい宛先"
                  : `${action.name} の変更確認`}
              </Title>
              {action?.operation === "update" && (
                <p>
                  既存の送信待ち {action.pending}{" "}
                  件にも新しい設定を適用します。host・port・通信方式・TLS
                  検証先の変更は新規宛先として登録してください。
                </p>
              )}
              {creating ? (
                <>
                  {input("宛先名", config.name, (v) =>
                    setConfig({ ...config, name: v }),
                  )}
                  {input(
                    "syslog ホスト",
                    config.host,
                    (v) => setConfig({ ...config, host: v }),
                    false,
                    action?.operation === "update",
                  )}
                  <FormGroup label="通信方式">
                    <FormSelect
                      isDisabled={action?.operation === "update"}
                      aria-label="通信方式"
                      value={config.transport}
                      onChange={(_, value) =>
                        setConfig({
                          ...config,
                          transport: value,
                          port:
                            value === "tls" ? 6514 : value === "udp" ? 514 : 0,
                        })
                      }
                    >
                      <FormSelectOption value="tls" label="TLS（推奨）" />
                      <FormSelectOption value="tcp" label="TCP（平文）" />
                      <FormSelectOption value="udp" label="UDP（平文）" />
                    </FormSelect>
                  </FormGroup>
                  {input(
                    "syslog ポート",
                    config.port,
                    (v) => setConfig({ ...config, port: Number(v) }),
                    false,
                    action?.operation === "update",
                  )}
                  {input("facility local 番号（0〜7）", config.facility, (v) =>
                    setConfig({ ...config, facility: Number(v) }),
                  )}
                  {input(
                    "最大 message byte 数（1024〜8192）",
                    config.max_bytes,
                    (v) => setConfig({ ...config, max_bytes: Number(v) }),
                  )}
                  {config.transport === "tls" ? (
                    <>
                      {input(
                        "TLS 検証先 DNS 名（任意）",
                        config.server_name,
                        (v) => setConfig({ ...config, server_name: v }),
                        false,
                        action?.operation === "update",
                      )}
                      <p>
                        証明書は OS 管理者が管理ディレクトリの
                        syslog-certificates
                        に配置したファイル名を指定します。空欄の CA は OS trust
                        store を使用します。
                      </p>
                      {(
                        [
                          ["ca", "CA 証明書名"],
                          ["client_cert", "client 証明書名"],
                          ["client_key", "client 秘密鍵ファイル名"],
                        ] as const
                      ).map(([key, label]) => (
                        <React.Fragment key={key}>
                          {input(label, config[key], (v) =>
                            setConfig({ ...config, [key]: v }),
                          )}
                        </React.Fragment>
                      ))}
                    </>
                  ) : (
                    <Checkbox
                      id="syslog-plaintext"
                      label="利用者・操作情報を平文で送信することを確認しました"
                      isChecked={plain}
                      onChange={(_, v) => setPlain(v)}
                    />
                  )}
                </>
              ) : (
                <>
                  <p>
                    操作: {action.operation} / 送信待ち: {action.pending} 件
                  </p>
                  {action.operation === "delete" && (
                    <Checkbox
                      id="syslog-discard"
                      label="送信待ちを破棄して宛先を削除する"
                      isChecked={discard}
                      onChange={(_, v) => setDiscard(v)}
                    />
                  )}
                </>
              )}
              {input("変更理由", reason, setReason)}
              {input("自分の現在のパスワード", password, setPassword, true)}
              <div className="account-toolbar">
                <Button
                  type="submit"
                  isDisabled={
                    !reason.trim() ||
                    !password ||
                    (creating && (!config.name || !config.host))
                  }
                >
                  再認証して実行
                </Button>
                <Button
                  variant="secondary"
                  onClick={() => {
                    setAction(null);
                    setCreating(false);
                    setPassword("");
                  }}
                >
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
