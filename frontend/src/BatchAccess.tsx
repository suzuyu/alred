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
import { UserPicker } from "./UserPicker";
type Scope = {
  id: string;
  name: string;
  path: string;
  kind: string;
  project_id: string;
  revision: number;
  allowed_roles: string[];
};
const roles: Record<string, string> = {
  owner: "オーナー",
  editor: "編集者",
  viewer: "閲覧者",
  browser: "参照者",
};
export function BatchAccess({
  get,
  change,
  systemAdmin,
  busy,
}: {
  get: (path: string) => Promise<any>;
  change: (path: string, body: object, revision?: number) => Promise<any>;
  systemAdmin: boolean;
  busy: boolean;
}) {
  const [scopes, setScopes] = useState<Scope[]>([]),
    [selected, setSelected] = useState<string[]>([]),
    [role, setRole] = useState("browser"),
    [name, setName] = useState("");
  const [create, setCreate] = useState(false),
    [temporary, setTemporary] = useState(""),
    [verify, setVerify] = useState(""),
    [password, setPassword] = useState(""),
    [reason, setReason] = useState("");
  const [confirm, setConfirm] = useState(false),
    [error, setError] = useState(""),
    [notice, setNotice] = useState(""),
    [loading, setLoading] = useState(true);
  const reload = async () => {
    setLoading(true);
    setSelected([]);
    setConfirm(false);
    setPassword("");
    try {
      setScopes((await get("iam/assignable-scopes")).items);
    } catch (e) {
      setScopes([]);
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  };
  useEffect(() => {
    let live = true;
    get("iam/assignable-scopes")
      .then((r) => {
        if (live) setScopes(r.items);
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
  const picked = scopes.filter((s) => selected.includes(s.id));
  const field = (
    label: string,
    value: string,
    setter: (v: string) => void,
    secret = false,
  ) => (
    <FormGroup label={label} isRequired>
      <TextInput
        aria-label={label}
        value={value}
        type={secret ? "password" : "text"}
        autoComplete={secret ? "new-password" : "off"}
        onChange={(_, v) => setter(v)}
        isRequired
        maxLength={secret ? 128 : 500}
      />
    </FormGroup>
  );
  return (
    <Card>
      <CardBody>
        <Title headingLevel="h1">複数範囲のロール割当</Title>
        <p>
          管理可能な範囲だけを表示します。選択範囲の直接付与を指定ロールへ置き換えます。継承した権限は維持します。
        </p>
        {error && <Alert isInline variant="danger" title={error} />}{" "}
        {notice && <Alert isInline variant="success" title={notice} />}
        <fieldset
          disabled={busy || loading}
          className="account-action-boundary"
        >
          <Button variant="secondary" onClick={reload}>
            範囲と権限を再取得
          </Button>
          {!scopes.length && !loading && <p>管理可能な範囲がありません。</p>}
          {!!scopes.length && (
            <Form
              className="account-create"
              onSubmit={async (e) => {
                e.preventDefault();
                setError("");
                setNotice("");
                if (!picked.length) {
                  setError("対象範囲を選択してください。");
                  return;
                }
                if (!confirm) {
                  setConfirm(true);
                  return;
                }
                try {
                  const revisions = Object.fromEntries(
                    picked.map((s) => [s.project_id, s.revision]),
                  );
                  await change("iam/members/batch", {
                    username: name,
                    assignments: picked.map((s) => ({
                      scope_id: s.id,
                      roles: [role],
                    })),
                    revisions,
                    current_password: password,
                    reason,
                    ...(create
                      ? {
                          temporary_password: temporary,
                          confirm_password: verify,
                        }
                      : {}),
                  });
                  setNotice(
                    `${name} の ${picked.length} 範囲への割当を保存しました。`,
                  );
                  setTemporary("");
                  setVerify("");
                  await reload();
                } catch (e) {
                  setError(
                    (e as Error).message +
                      " 範囲と権限を再取得して結果を確認してください。自動再送はしません。",
                  );
                  setConfirm(false);
                } finally {
                  setPassword("");
                }
              }}
            >
              {confirm ? (
                <>
                  <Title headingLevel="h2">一括変更の確認</Title>
                  <p>
                    ユーザー: {name} /{" "}
                    {create
                      ? "新規作成・初回パスワード変更必須"
                      : "既存ユーザー"}
                  </p>
                  <p>直接付与: {roles[role]}</p>
                  <ul>
                    {picked.map((s) => (
                      <li key={s.id}>{s.path}</li>
                    ))}
                  </ul>
                  <Alert
                    isInline
                    variant="warning"
                    title="親範囲への付与は将来の子にも継承します。全件が保存されるか、全件が取り消されます。"
                  />
                  {field("変更理由", reason, setReason)}
                  {field("自分の現在のパスワード", password, setPassword, true)}
                </>
              ) : (
                <>
                  {systemAdmin && (
                    <Checkbox
                      id="batch-create-user"
                      label="新規利用者を作成して同時に割り当てる"
                      isChecked={create}
                      onChange={(_, v) => {
                        setCreate(v);
                        setName("");
                        setTemporary("");
                        setVerify("");
                      }}
                    />
                  )}
                  {create ? (
                    <>
                      {field("新規ユーザー名", name, setName)}
                      {field("仮パスワード", temporary, setTemporary, true)}
                      {field("仮パスワードの確認", verify, setVerify, true)}
                    </>
                  ) : picked.length ? (
                    <UserPicker
                      scopeId={picked[0].id}
                      value={name}
                      onChange={setName}
                      get={get}
                    />
                  ) : (
                    <p>対象範囲を選択するとユーザーを検索できます。</p>
                  )}
                  <FormGroup label="対象範囲">
                    <Button
                      variant="link"
                      onClick={() => setSelected(scopes.map((s) => s.id))}
                      isDisabled={scopes.length > 100}
                    >
                      すべて選択（現在の候補）
                    </Button>
                    <Button variant="link" onClick={() => setSelected([])}>
                      選択解除
                    </Button>
                    {scopes.map((s) => (
                      <Checkbox
                        key={s.id}
                        id={`batch-${s.id}`}
                        label={s.path}
                        isChecked={selected.includes(s.id)}
                        onChange={(_, v) =>
                          setSelected((ids) =>
                            v
                              ? [...ids, s.id]
                              : ids.filter((id) => id !== s.id),
                          )
                        }
                      />
                    ))}
                  </FormGroup>
                  <FormGroup label="直接付与するロール">
                    <select
                      aria-label="直接付与するロール"
                      value={role}
                      onChange={(e) => setRole(e.target.value)}
                    >
                      {Object.entries(roles).map(([key, label]) => (
                        <option
                          key={key}
                          value={key}
                          disabled={picked.some(
                            (s) => !s.allowed_roles.includes(key),
                          )}
                        >
                          {label}
                        </option>
                      ))}
                    </select>
                  </FormGroup>
                </>
              )}
              <div className="account-toolbar">
                <Button
                  type="submit"
                  isDisabled={
                    !name ||
                    !picked.length ||
                    picked.length > 100 ||
                    picked.some((s) => !s.allowed_roles.includes(role))
                  }
                >
                  {confirm ? "再認証して一括保存" : "割当内容を確認"}
                </Button>
                {confirm && (
                  <Button
                    variant="secondary"
                    onClick={() => {
                      setConfirm(false);
                      setPassword("");
                    }}
                  >
                    入力に戻る
                  </Button>
                )}
              </div>
            </Form>
          )}
        </fieldset>
      </CardBody>
    </Card>
  );
}
