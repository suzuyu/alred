import React, { useState } from "react";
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
import type { Account } from "./Accounts";
export type AccountAction = {
  action: string;
  revision: number;
  reason: string;
  current_password: string;
  temporary_password?: string;
  confirm_password?: string;
};
export const actions: Record<string, { name: string; impact: string }> = {
  "allow-temporary-analysis": {
    name: "一時解析を許可",
    impact:
      "Project に所属せず、本人がアップロードしたログの解析と結果取得を許可します。機器アクセスや Project の情報閲覧は許可しません。",
  },
  "deny-temporary-analysis": {
    name: "一時解析の許可を解除",
    impact:
      "新規解析・一時結果の閲覧と取得を停止します。実行中の解析は権限確認時に停止し、原本・結果は保持期限後に整理します。",
  },
  disable: {
    name: "無効化",
    impact:
      "全 Project でログインと API 利用を停止し、このユーザーの全セッションを終了します。ロール割当は保持します。",
  },
  enable: {
    name: "再有効化",
    impact:
      "無効化だけを解除します。休眠・認証失敗・接続元 IP の制限は維持します。",
  },
  "unlock-login": {
    name: "認証失敗ロックを解除",
    impact:
      "このアカウントの認証失敗制限と集計だけを解除します。休眠・無効化・接続元 IP の制限は維持します。",
  },
  "unlock-dormant": {
    name: "90 日休眠ロックを解除",
    impact:
      "24 時間以内に通常ログインを完了してください。仮パスワードの場合は本人による変更まで必要です。最終ログイン日時は変更せず、他の制限も維持します。",
  },
  "reset-password": {
    name: "仮パスワードを再設定",
    impact:
      "全セッションを終了し、次回ログインで本人によるパスワード変更を要求します。無効化・休眠・認証失敗・IP 制限は解除しません。",
  },
};
export function AccountActions({
  account,
  ownName,
  manage,
  done,
}: {
  account: Account;
  ownName: string;
  manage: (id: string, body: AccountAction) => Promise<Account>;
  done: (completedAction?: string) => void;
}) {
  const options = Object.keys(actions).filter((a) => {
    if (a === "allow-temporary-analysis")
      return !account.system_admin && !account.temporary_analysis;
    if (a === "deny-temporary-analysis")
      return !account.system_admin && account.temporary_analysis;
    if (a === "disable")
      return (
        account.username !== ownName && !account.statuses.includes("disabled")
      );
    if (a === "enable") return account.statuses.includes("disabled");
    if (a === "unlock-login") return account.statuses.includes("locked");
    if (a === "unlock-dormant") return account.statuses.includes("dormant");
    return account.username !== ownName;
  });
  const [action, setAction] = useState(
    options.find((a) => !a.endsWith("temporary-analysis")) || options[0] || "",
  );
  const [reason, setReason] = useState("");
  const [current, setCurrent] = useState("");
  const [temporary, setTemporary] = useState("");
  const [confirm, setConfirm] = useState("");
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [stale, setStale] = useState(false);
  const clear = () => {
    setCurrent("");
    setTemporary("");
    setConfirm("");
    setChecked(false);
  };
  const password = (
    id: string,
    label: string,
    value: string,
    set: (value: string) => void,
  ) => (
    <FormGroup label={label} fieldId={id} isRequired>
      <TextInput
        id={id}
        aria-label={label}
        type="password"
        value={value}
        maxLength={128}
        autoComplete={
          id === "manage-current" ? "current-password" : "new-password"
        }
        isRequired
        isDisabled={busy}
        onChange={(_, v) => set(v)}
      />
    </FormGroup>
  );
  return (
    <Form
      className="account-create"
      onSubmit={async (e) => {
        e.preventDefault();
        setError("");
        if (!checked || !reason.trim()) {
          setError("対象と影響を確認し、理由を入力してください。");
          return;
        }
        if (action === "reset-password" && temporary !== confirm) {
          setError("仮パスワードが一致しません。");
          return;
        }
        setBusy(true);
        try {
          await manage(account.id, {
            action,
            revision: account.revision,
            current_password: current,
            reason,
            ...(action === "reset-password"
              ? { temporary_password: temporary, confirm_password: confirm }
              : {}),
          });
          clear();
          done(action);
        } catch (e) {
          const failure = e as Error & { code?: string };
          setError(
            failure.message +
              " 一覧を更新して状態を確認してください。自動再送はしません。",
          );
          setStale(failure.code === "WEBUI_CONFLICT");
          clear();
        } finally {
          setBusy(false);
        }
      }}
    >
      <Title headingLevel="h3" size="lg">
        アカウントの管理: {account.username}
      </Title>
      <p>
        対象は {account.username} です。アカウントの変更は全 Project
        に影響します。一時解析の許可は Project の権限とは独立しています。
      </p>
      <p>一時解析：{account.temporary_analysis ? "利用可" : "未許可"}</p>
      {error && <Alert variant="danger" title={error} isInline />}
      <FormGroup label="操作" fieldId="account-action">
        <FormSelect
          id="account-action"
          aria-label="操作"
          value={action}
          isDisabled={busy || stale}
          onChange={(_, v) => {
            setAction(v);
            clear();
          }}
        >
          {options.map((a) => (
            <FormSelectOption key={a} value={a} label={actions[a].name} />
          ))}
        </FormSelect>
      </FormGroup>
      {action ? (
        <Alert variant="warning" title={actions[action].impact} isInline />
      ) : (
        <p>
          実行可能な管理操作はありません。自身のパスワード変更は右上のユーザー名メニューを使用してください。
        </p>
      )}
      {action === "reset-password" && (
        <>
          <p>
            15〜128 文字、英大文字・英小文字・数字・記号。現在および直前 5
            世代の値は再利用できません。
          </p>
          {password(
            "manage-temporary",
            "新しい仮パスワード",
            temporary,
            setTemporary,
          )}
          {password(
            "manage-confirm",
            "新しい仮パスワード（確認）",
            confirm,
            setConfirm,
          )}
        </>
      )}
      {action && (
        <>
          <FormGroup label="変更理由" fieldId="manage-reason" isRequired>
            <TextInput
              id="manage-reason"
              aria-label="変更理由"
              value={reason}
              maxLength={500}
              isRequired
              isDisabled={busy}
              onChange={(_, v) => setReason(v)}
            />
          </FormGroup>
          {password(
            "manage-current",
            "管理者の現在のパスワード",
            current,
            setCurrent,
          )}
          <Checkbox
            id="manage-confirm-impact"
            label="対象と影響を確認しました"
            isChecked={checked}
            isDisabled={busy || stale}
            onChange={(_, v) => setChecked(v)}
          />
        </>
      )}
      <div className="account-toolbar">
        {action && (
          <Button
            type="submit"
            variant={action === "disable" ? "danger" : "primary"}
            isLoading={busy}
            isDisabled={!checked || busy || stale}
          >
            再認証して実行
          </Button>
        )}
        <Button
          variant="link"
          isDisabled={busy}
          onClick={() => {
            clear();
            done();
          }}
        >
          一覧へ戻る
        </Button>
      </div>
    </Form>
  );
}
