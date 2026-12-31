import React, { useState } from "react";
import { Button } from "@patternfly/react-core";

const labels: Record<string, string> = {
  user: "運用ユーザーとホームを作成（既存なら省略）",
  key: "Alred で専用鍵を用意し、公開鍵を登録",
  docker: "Docker 操作のため docker グループに追加（root 相当）",
  clab_admins: "ラボの起動・撤去のため clab_admins グループに追加（root 相当）",
};
export type Policy = { username: string; actions: string[] };
function Choices({
  options,
  hints,
  completed = [],
  selected,
  update,
}: {
  options: string[];
  hints?: Record<string, string>;
  completed?: string[];
  selected: string[];
  update: (v: string[]) => void;
}) {
  return (
    <div style={{ display: "grid", gap: "0.5rem" }}>
      {options.map((id) => (
        <label key={id}>
          <input
            type="checkbox"
            disabled={completed.includes(id)}
            checked={!completed.includes(id) && selected.includes(id)}
            onChange={(e) =>
              update(
                e.target.checked
                  ? [...selected, id]
                  : selected.filter((x) => x !== id),
              )
            }
          />{" "}
          {labels[id]}
          {completed.includes(id) && <strong>　設定済み ✓</strong>}
          {hints?.[id] && <strong>　{hints[id]}</strong>}
        </label>
      ))}
    </div>
  );
}
export function OperatorPolicy({
  policy,
  change,
}: {
  policy?: Policy;
  change: (policy?: Policy) => void;
}) {
  return (
    <fieldset className="clab-setup">
      <legend>初回設定の許可（SSH）</legend>
      <label>
        <input
          type="checkbox"
          id="clab-policy-enabled"
          checked={!!policy}
          onChange={(e) =>
            change(
              e.target.checked ? { username: "clab", actions: [] } : undefined,
            )
          }
        />{" "}
        運用ユーザーの自動設定を許可する
      </label>
      {!policy ? (
        <p>既定は手動設定です。登録後に「設定変更」から変更できます。</p>
      ) : (
        <>
          <p>
            サーバー管理者の承認がある項目だけを許可します。登録時には実行しません。SSH
            接続先を変更すると許可を解除します。
          </p>
          <label>
            自動設定を許可するユーザー名　
            <input
              id="clab-policy-user"
              value={policy.username}
              maxLength={32}
              onChange={(e) => change({ ...policy, username: e.target.value })}
            />
          </label>
          <p>
            ホームは <code>/home/{policy.username}</code>{" "}
            です。既存ユーザーを使う場合は用途と UID を確認してください。
          </p>
          <Choices
            options={Object.keys(labels)}
            selected={policy.actions}
            update={(actions) => change({ ...policy, actions })}
          />
          {!policy.actions.length && (
            <p>許可する項目を 1 つ以上選ぶか、自動設定をオフにしてください。</p>
          )}
          {!validUser(policy.username) && (
            <p>
              英小文字か _
              で始まる一般ユーザー名を入力してください。使用できる文字は英小文字、数字、_、-
              です。
            </p>
          )}
        </>
      )}
    </fieldset>
  );
}
export const validUser = (s: string) =>
  /^[a-z_][a-z0-9_-]{0,31}$/.test(s) && !["root", "nobody"].includes(s);
// Only trust observations for the intended account. The SSH login may be a different user.
export function confirmedActions(data: any, username: string) {
  if (data.account?.name !== username) return [];
  const done = new Set<string>(data.provisioning?.applied ?? []);
  for (const id of data.provisioning?.skipped ?? []) done.add(id);
  if (
    data.account.status === "対象ユーザーで再接続" &&
    data.account.uid != null
  ) {
    done.add("user");
    for (const id of ["docker", "clab_admins"])
      if (data.operator_groups?.[id] === "所属済み") done.add(id);
  }
  return [...done];
}

export const operatorReviewLabel = (user: string) =>
  user + " の設定内容を確認して次へ";

export function OperatorSelection({
  policy,
  diagnosis,
  completed,
  selected,
  update,
  password,
  sudo,
  setSudo,
  disabled,
}: {
  policy: Policy;
  completed: string[];
  diagnosis?: {
    account?: { status: string; uid: number | null };
    operator_groups?: Record<string, string>;
  };
  selected: string[];
  update: (v: string[]) => void;
  password: boolean;
  sudo: boolean;
  setSudo: (v: boolean) => void;
  disabled: boolean;
}) {
  const facts = diagnosis?.operator_groups;
  const missing = ["ユーザーなし", "新規作成予定"].includes(
    diagnosis?.account?.status ?? "",
  );
  const absent = selected.filter((id) => facts?.[id] === "グループなし");
  return (
    <fieldset
      id="clab-operator-actions"
      tabIndex={-1}
      className="clab-setup"
      disabled={disabled}
    >
      <legend>
        今回の自動設定　{policy.username}（{selected.length} 件選択中）
      </legend>
      <p>
        登録時に許可した項目をあらかじめ選択しています。不要な項目は外し、「
        {operatorReviewLabel(policy.username)}
        」を押してください。事前確認では変更しません。
      </p>
      <Choices
        options={policy.actions}
        completed={completed}
        selected={selected}
        update={update}
        hints={
          facts && {
            ...facts,
            user: missing
              ? "未作成"
              : diagnosis?.account?.status === "対象ユーザーで再接続"
                ? "作成済み（UID " + diagnosis.account.uid + "）"
                : "要確認",
          }
        }
      />
      {absent.length > 0 && (
        <p role="alert">
          {absent.join("、")}{" "}
          グループがありません。このままでは事前確認で全項目が停止します。
          {absent.includes("docker") &&
            "管理者に Docker の導入状況を確認してください。"}
          {absent.includes("clab_admins") &&
            "管理者に Containerlab の標準導入とグループの作成状況を確認してください。"}
          準備後に「サーバーを診断」を押すか、今回は該当項目を外してください。
        </p>
      )}
      {missing && selected.length > 0 && !selected.includes("user") && (
        <p role="alert">
          運用ユーザーが未作成です。ユーザー作成も選ぶか、管理者が準備してから再診断してください。
        </p>
      )}
      <p>
        「サーバーを診断」で確認できたユーザー作成とグループ所属は自動で省きます。公開鍵の登録状況は通常の診断では確認できません。既存の鍵を使う場合は公開鍵登録を外してください。
        作業ディレクトリは {policy.username} で再診断してから作成します。
      </p>
      {selected.includes("clab_admins") && (
        <p>
          非 root での起動には、グループへの所属に加えて root 所有の SUID 付き
          Containerlab が必要です。ここでは実行ファイルの権限を変更しません。
        </p>
      )}
      {password && (
        <label>
          <input
            type="checkbox"
            checked={sudo}
            onChange={(e) => setSudo(e.target.checked)}
          />{" "}
          確認と実行で今回の SSH パスワードを sudo にも使用する（保存しません）
        </label>
      )}
      <p>
        通常はパスワード入力不要の sudo または root
        が必要です。許可がない場合は手動設定の手順を利用できます。
      </p>
    </fieldset>
  );
}
export function OperatorReview({
  data,
  disabled,
  apply,
  back,
  switchSSH,
  passwordAuth,
  sudo,
  reason,
}: {
  data: any;
  disabled: boolean;
  apply: (sshSecret: string, adminPassword: string) => void;
  back: () => void;
  switchSSH: () => void;
  passwordAuth: boolean;
  sudo: boolean;
  reason: string;
}) {
  const [accepted, accept] = useState(false);
  const [sshSecret, setSSH] = useState("");
  const [adminPassword, setAdmin] = useState("");
  const p = data.provisioning;
  const name = data.account.name;
  const done = p.applied.length > 0;
  const missing =
    passwordAuth && !sshSecret
      ? "SSH パスワードを入力してください。"
      : !adminPassword
        ? "Alred 管理者のパスワードを入力してください。"
        : !accepted
          ? "変更内容と権限への影響を確認し、チェックを入れてください。"
          : disabled
            ? "接続条件を確認できません。設定を見直してください。"
            : "";
  return (
    <section
      className="clab-workspace clab-review"
      aria-label="運用ユーザーの設定"
    >
      <h3>
        {data.server_id} ／ {name}　
        {done
          ? "設定を適用しました"
          : p.confirmation
            ? "変更予定 " + p.pending.length + " 件"
            : p.authority === "未確認"
              ? "設定に必要な権限を確認できません"
              : "変更は不要です"}
      </h3>
      <p>
        SSH ログイン　{data.login.user} → 運用ユーザー　{name}（
        {data.account.uid == null ? "新規" : "UID " + data.account.uid}）
      </p>
      {p.pending.length > 0 && (
        <ul>
          {p.pending.map((id: string) => (
            <li key={id}>
              <strong>
                {p.applied.includes(id) ? "適用済み" : "未適用"}　
              </strong>
              {labels[id]}
            </li>
          ))}
        </ul>
      )}
      {p.skipped.length > 0 && (
        <details>
          <summary>設定済みのため省略　{p.skipped.length} 件</summary>
          <ul>
            {p.skipped.map((id: string) => (
              <li key={id}>{labels[id]}</li>
            ))}
          </ul>
        </details>
      )}
      {p.fingerprint && (
        <p>
          専用鍵の指紋　<code>{p.fingerprint}</code>
        </p>
      )}
      {p.credential_ref && (
        <p>
          秘密鍵参照　<code>{p.credential_ref}</code>
        </p>
      )}
      {p.confirmation ? (
        <>
          <p>
            実行権限　{p.authority}　／　理由　{reason}
            {sudo &&
              passwordAuth &&
              "　／　SSH パスワードを sudo にも使用します。"}
          </p>
          <p>途中で停止した場合、完了した変更は残ります。</p>
          <h4>再認証して変更を適用</h4>
          <p>
            事前確認は 10 分間、1
            回限り有効です。期限が切れたら「設定を見直す」から再確認してください。
          </p>
          <div className="composition-fields">
            <label>
              {data.login.user} の{" "}
              {passwordAuth
                ? "SSH パスワード"
                : "SSH 鍵のパスフレーズ（必要な場合）"}
              <input
                type="password"
                autoComplete="off"
                required={passwordAuth}
                value={sshSecret}
                onChange={(e) => setSSH(e.target.value)}
              />
            </label>
            <label>
              Alred 管理者のパスワード
              <input
                type="password"
                autoComplete="off"
                required
                value={adminPassword}
                onChange={(e) => setAdmin(e.target.value)}
              />
            </label>
          </div>
          <label>
            <input
              type="checkbox"
              checked={accepted}
              onChange={(e) => accept(e.target.checked)}
            />{" "}
            対象ユーザーと今回の変更内容・権限の影響を確認しました
          </label>
          <p role="status">{missing || name + " に適用できます。"}</p>
          <div className="lab-actions">
            <Button
              isDisabled={!!missing}
              onClick={() => apply(sshSecret, adminPassword)}
            >
              {name} に設定を適用
            </Button>
            <Button variant="secondary" onClick={back}>
              設定を見直す
            </Button>
          </div>
        </>
      ) : p.authority === "未確認" ? (
        <p role="alert">
          sudo
          の許可を確認できません。サーバー管理者に依頼するか、手動設定の手順を確認してください。設定は変更していません。
        </p>
      ) : (
        <>
          <p>
            次は {name} で接続して権限と作業先を確認します。
            {p.credential_ref &&
              "「同じサーバーで鍵認証を設定」を選ぶと秘密鍵参照を引き継ぎます。"}
          </p>
          <div className="lab-actions">
            <Button onClick={switchSSH}>
              {name} での SSH 接続に切り替える
            </Button>
            <Button variant="secondary" onClick={back}>
              診断に戻る
            </Button>
          </div>
        </>
      )}
    </section>
  );
}
