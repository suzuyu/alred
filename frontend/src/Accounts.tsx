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

import { AccountActions, actions, type AccountAction } from "./AccountActions";
import { IPLocks, type IPList, type IPRelease } from "./IPLocks";
export type Account = {
  revision: number;
  dormant_grace_until: string | null;
  id: string;
  username: string;
  system_admin: boolean;
  temporary_analysis: boolean;
  statuses: string[];
  last_login_at: string | null;
  created_at: string;
  lock_until: string | null;
};
type AccountList = {
  items: Account[];
  total: number;
  offset: number;
  limit: number;
  server_time: string;
};
export type NewAccount = {
  username: string;
  temporary_password: string;
  confirm_password: string;
  current_password: string;
  reason: string;
  account_only: boolean;
};
const statusNames: Record<string, string> = {
  active: "有効",
  disabled: "無効",
  dormant: "ロックアウト（90 日未ログイン）",
  locked: "ロックアウト（認証失敗）",
  password_change_required: "仮パスワード変更待ち",
};
function date(value: string | null) {
  if (!value) return "未ログイン";
  return new Intl.DateTimeFormat("ja-JP", {
    dateStyle: undefined,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    timeZoneName: "longOffset",
  }).format(new Date(value));
}
const empty: NewAccount = {
  username: "",
  temporary_password: "",
  confirm_password: "",
  current_password: "",
  reason: "",
  account_only: false,
};
export function Accounts({
  load,
  create,
  manage,
  ownName,
  externalBusy,
  loadIPs,
  releaseIP,
  glass,
}: {
  load: (query: string, offset: number) => Promise<AccountList>;
  create: (body: NewAccount) => Promise<Account>;
  manage: (id: string, body: AccountAction) => Promise<Account>;
  ownName: string;
  externalBusy: boolean;
  loadIPs: (offset: number) => Promise<IPList>;
  releaseIP: (body: IPRelease) => Promise<void>;
  glass: boolean;
}) {
  const [data, setData] = useState<AccountList | null>(null);
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [step, setStep] = useState<"list" | "input" | "confirm" | "manage">(
    "list",
  );
  const [target, setTarget] = useState<Account | null>(null);
  const [form, setForm] = useState<NewAccount>({ ...empty });
  useEffect(() => {
    let live = true;
    setLoading(true);
    setData(null);
    load(query, offset)
      .then((result) => {
        if (live) setData(result);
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
  }, [query, offset, revision]);
  const clearPasswords = () =>
    setForm((f) => ({
      ...f,
      temporary_password: "",
      confirm_password: "",
      current_password: "",
    }));
  const input = (
    key:
      | "username"
      | "temporary_password"
      | "confirm_password"
      | "current_password"
      | "reason",
    label: string,
    password = false,
  ) => (
    <FormGroup label={label} fieldId={`account-${key}`} isRequired>
      <TextInput
        id={`account-${key}`}
        aria-label={label}
        value={form[key]}
        type={password ? "password" : "text"}
        autoComplete={
          password
            ? key === "current_password"
              ? "current-password"
              : "new-password"
            : "off"
        }
        maxLength={key === "reason" ? 500 : key === "username" ? 64 : 128}
        isRequired
        isDisabled={busy}
        onChange={(_, value) => setForm((f) => ({ ...f, [key]: value }))}
      />
    </FormGroup>
  );
  const refresh = () => {
    setError("");
    setRevision((r) => r + 1);
  };
  return (
    <Card isGlass={glass}>
      <CardBody>
        <fieldset className="account-action-boundary" disabled={externalBusy}>
          <Title headingLevel="h1">IAM と管理</Title>
          <Title headingLevel="h2" size="lg">
            IAM — 全アカウント
          </Title>
          <p>
            システム管理者向けの一覧です。ヘッダーの
            Project・基盤・機器範囲に関係なく、全アカウントを表示します。
          </p>
          {error && <Alert variant="danger" title={error} isInline />}
          {notice && <Alert variant="success" title={notice} isInline />}
          {step === "list" ? (
            <>
              <div className="account-toolbar">
                <Form
                  className="account-search"
                  onSubmit={(e) => {
                    e.preventDefault();
                    setError("");
                    setQuery(search);
                    setOffset(0);
                    setRevision((r) => r + 1);
                  }}
                >
                  <TextInput
                    aria-label="ユーザー名で検索"
                    value={search}
                    maxLength={64}
                    onChange={(_, v) => setSearch(v)}
                    placeholder="ユーザー名の部分一致"
                  />
                  <Button type="submit" variant="secondary">
                    検索
                  </Button>
                </Form>
                <Button
                  variant="secondary"
                  onClick={refresh}
                  isDisabled={loading}
                >
                  一覧を更新
                </Button>
                <Button
                  onClick={() => {
                    setForm({ ...empty });
                    setError("");
                    setNotice("");
                    setStep("input");
                  }}
                >
                  利用者を追加
                </Button>
              </div>
              {loading ? (
                <p role="status">読み込み中…</p>
              ) : (
                data && (
                  <>
                    <p>
                      {data.total} 件。日時の表示:{" "}
                      {Intl.DateTimeFormat().resolvedOptions().timeZone}（UTC
                      offset 付き）
                    </p>
                    <div
                      className="account-table-scroll"
                      tabIndex={0}
                      role="region"
                      aria-label="全アカウント一覧"
                    >
                      <table className="account-table">
                        <thead>
                          <tr>
                            <th>ユーザー名</th>
                            <th>管理区分</th>
                            <th>状態</th>
                            <th>最終ログイン日時</th>
                            <th>認証失敗の制限期限</th>
                            <th>休眠解除の猶予期限</th>
                            <th>操作</th>
                          </tr>
                        </thead>
                        <tbody>
                          {data.items.map((a) => (
                            <tr key={a.id}>
                              <th scope="row">{a.username}</th>
                              <td>
                                {a.system_admin
                                  ? "システム管理者"
                                  : "一般ユーザー"}
                              </td>
                              <td>
                                {a.statuses.map((s) => (
                                  <div key={s}>{statusNames[s] || s}</div>
                                ))}
                              </td>
                              <td>{date(a.last_login_at)}</td>
                              <td>{a.lock_until ? date(a.lock_until) : "—"}</td>
                              <td>
                                {a.dormant_grace_until
                                  ? date(a.dormant_grace_until)
                                  : "—"}
                              </td>
                              <td>
                                <Button
                                  variant="secondary"
                                  onClick={() => {
                                    setTarget(a);
                                    setError("");
                                    setNotice("");
                                    setStep("manage");
                                  }}
                                >
                                  管理
                                </Button>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                    {!data.items.length && (
                      <p>該当するアカウントはありません。</p>
                    )}
                    <div className="account-toolbar">
                      <Button
                        variant="secondary"
                        isDisabled={offset === 0}
                        onClick={() => setOffset(Math.max(0, offset - 25))}
                      >
                        前へ
                      </Button>
                      <span>
                        {data.total ? Math.min(offset + 1, data.total) : 0}–
                        {Math.min(offset + data.items.length, data.total)} /{" "}
                        {data.total}
                      </span>
                      <Button
                        variant="secondary"
                        isDisabled={offset + 25 >= data.total}
                        onClick={() => setOffset(offset + 25)}
                      >
                        次へ
                      </Button>
                    </div>
                    <p>
                      ロール割当は「メンバーとロール」タブで変更できます。システム管理者の追加・変更は後続の実装で提供します。
                    </p>
                  </>
                )
              )}
              <IPLocks load={loadIPs} release={releaseIP} />
            </>
          ) : step === "manage" && target ? (
            <AccountActions
              key={target.id}
              account={target}
              ownName={ownName}
              manage={manage}
              done={(completedAction) => {
                if (completedAction)
                  setNotice(
                    `${target.username}: ${actions[completedAction].name}が完了しました。`,
                  );
                setTarget(null);
                setStep("list");
                refresh();
              }}
            />
          ) : (
            <Form
              className="account-create"
              onSubmit={async (e) => {
                e.preventDefault();
                setError("");
                if (step === "input") {
                  if (!form.account_only || !form.reason.trim()) {
                    setError(
                      "作成理由と、アカウントのみ作成することへの同意が必要です。",
                    );
                    return;
                  }
                  if (form.temporary_password !== form.confirm_password) {
                    setError("仮パスワードが一致しません。");
                    return;
                  }
                  setStep("confirm");
                  return;
                }
                setBusy(true);
                try {
                  const account = await create(form);
                  setNotice(
                    `${account.username} を作成しました。初回ログイン時にパスワード変更が必要です。`,
                  );
                  setForm({ ...empty });
                  setStep("list");
                  setSearch(account.username);
                  setQuery(account.username);
                  setOffset(0);
                  setRevision((r) => r + 1);
                } catch (e) {
                  setError(
                    `${(e as Error).message} 通信断で結果が不明な場合は、一覧を更新して作成状況を確認してください。`,
                  );
                  clearPasswords();
                  setStep("input");
                } finally {
                  setBusy(false);
                }
              }}
            >
              <Title headingLevel="h3" size="lg">
                {step === "input" ? "利用者を追加" : "作成内容の確認"}
              </Title>
              {step === "input" ? (
                <>
                  {input("username", "新しいユーザー名")}
                  <p>
                    ユーザー名は英字開始の英数字・._- の 1〜64
                    文字。英字は小文字で登録します。仮パスワードは 15〜128
                    文字で、英大文字・英小文字・数字・記号を含めてください。
                  </p>
                  {input("temporary_password", "仮パスワード", true)}
                  {input("confirm_password", "仮パスワード（確認）", true)}
                  {input("reason", "作成理由")}
                  <Checkbox
                    id="account-only"
                    label="アカウントのみ作成（Project 権限なし）"
                    isChecked={form.account_only}
                    onChange={(_, checked) =>
                      setForm((f) => ({ ...f, account_only: checked }))
                    }
                  />
                  <p>
                    一般ユーザーとして作成します。初回ログインで本人によるパスワード変更が必要です。ロール割当は後続の機能です。
                  </p>
                </>
              ) : (
                <>
                  <dl>
                    <dt>ユーザー名</dt>
                    <dd>{form.username.toLowerCase()}</dd>
                    <dt>作成理由</dt>
                    <dd>{form.reason}</dd>
                    <dt>作成後の状態</dt>
                    <dd>
                      一般ユーザー・仮パスワード変更待ち・Project 権限なし
                    </dd>
                  </dl>
                  {input("current_password", "管理者の現在のパスワード", true)}
                  <p>
                    管理者本人の再認証後に作成します。仮パスワードはこの画面に再表示しません。
                  </p>
                </>
              )}
              <div className="account-toolbar">
                <Button
                  type="submit"
                  isLoading={busy}
                  isDisabled={busy || !form.account_only}
                >
                  {step === "input" ? "確認へ" : "再認証して作成"}
                </Button>
                <Button
                  variant="link"
                  isDisabled={busy}
                  onClick={() => {
                    setForm({ ...empty });
                    setError("");
                    setStep("list");
                    refresh();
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
