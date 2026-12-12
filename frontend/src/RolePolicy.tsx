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
const labels: Record<string, string> = {
  collect: "収集・診断",
  collect_multi_fabric: "複数 Fabric への収集",
  inventory_write: "台帳編集",
  plan: "変更計画",
  approve: "作業承認",
  accept_capability_warning: "未検証の機種・OS の確認と受入（同一計画のみ）",
  accept_health_fail: "正常性 WARN／FAIL の確認と受入",
  allocation_manage: "VLAN・VNI・IP 割当プール設定",
  iam_manage: "IAM 設定",
  work_policy_manage: "作業ポリシー設定",
  configure: "設定変更・保存",
  secret_read: "機密原文の閲覧・個別取得",
  secret_export: "機密一括取得",
  evidence_import: "Evidence のインポート（秘密値除去版）",
  evidence_import_sensitive: "Evidence のインポート（機密原文）",
};
const roles: Record<string, string> = {
  owner: "オーナー",
  administrator: "管理者",
  editor: "編集者",
  viewer: "閲覧者",
  browser: "参照者",
};
export function RolePolicy({
  projectId,
  get,
  change,
  busy,
}: {
  projectId: string;
  get: (p: string) => Promise<any>;
  change: (p: string, b: object, r?: number) => Promise<any>;
  busy: boolean;
}) {
  const [view, setView] = useState<any>(null),
    [policy, setPolicy] = useState<Record<string, string[]>>({}),
    [reason, setReason] = useState(""),
    [password, setPassword] = useState(""),
    [confirm, setConfirm] = useState(false),
    [error, setError] = useState(""),
    [notice, setNotice] = useState(""),
    [tick, setTick] = useState(0);
  useEffect(() => {
    let live = true;
    setView(null);
    setConfirm(false);
    setPassword("");
    setError("");
    if (projectId)
      get(`iam/scopes/${projectId}/policy`)
        .then((v) => {
          if (live) {
            setView(v);
            setPolicy(v.roles);
          }
        })
        .catch((e) => {
          if (live) setError(e.message);
        });
    return () => {
      live = false;
    };
  }, [projectId, tick]);
  return (
    <Card>
      <CardBody>
        <Title headingLevel="h1">基本ロールの操作許可</Title>
        <p>
          Project
          オーナーが操作上限を設定します。保存済み情報の通常閲覧は全ロールに許可します。機能の実装状況とは別の権限上限であり、許可しても機器操作は開始しません。
        </p>
        <p>
          保存済み情報の閲覧は全ロールで許可（固定）です。参照者も IAM
          で割り当てられた範囲の情報を閲覧できます。機密原文の閲覧・取得は下の個別設定に従います。
        </p>
        {!projectId && <p>Project を選択してください。</p>}
        {error && <Alert isInline variant="danger" title={error} />}{" "}
        {notice && <Alert isInline variant="success" title={notice} />}
        <Alert
          isInline
          variant="info"
          title="複数 Fabric への収集は全ロールで初期 OFF です。旧 Project 収集ポリシーの許可は引き継ぎません。必要なロールへ明示的に許可してください。CLI 単独の設定は変更されません。"
        />
        <fieldset disabled={busy} className="account-action-boundary">
          <Button variant="secondary" onClick={() => setTick((v) => v + 1)}>
            ロール設定を再取得
          </Button>
          {view && (
            <Form
              onSubmit={async (e) => {
                e.preventDefault();
                setError("");
                if (!confirm) {
                  setConfirm(true);
                  return;
                }
                try {
                  await change(
                    `iam/scopes/${projectId}/policy`,
                    {
                      revision: view.revision,
                      roles: policy,
                      current_password: password,
                      reason,
                    },
                    view.revision,
                  );
                  setNotice("基本ロールの操作許可を保存しました。");
                  setTick((v) => v + 1);
                } catch (e) {
                  setError((e as Error).message);
                } finally {
                  setPassword("");
                  setConfirm(false);
                }
              }}
            >
              <div className="account-table-scroll">
                <table className="account-table policy-table">
                  <thead>
                    <tr>
                      <th>操作</th>
                      {Object.values(roles).map((label) => (
                        <th key={label}>{label}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    <tr>
                      <th scope="row">保存済み情報の閲覧</th>
                      {Object.entries(roles).map(([role, roleLabel]) => (
                        <td key={role}>
                          <Checkbox
                            id={`policy-${role}-saved-read`}
                            aria-label={`${roleLabel} 保存済み情報の閲覧`}
                            isChecked
                            isDisabled
                          />
                          <span>許可（固定）</span>
                        </td>
                      ))}
                    </tr>
                    {Object.entries(labels).map(([permission, label]) => (
                      <tr key={permission}>
                        <th>{label}</th>
                        {Object.entries(roles).map(([role, roleLabel]) => (
                          <td key={role}>
                            {view.limits[role].includes(permission) ? (
                              <Checkbox
                                id={`policy-${role}-${permission}`}
                                aria-label={`${roleLabel} ${label}`}
                                isChecked={policy[role]?.includes(permission)}
                                isDisabled={
                                  confirm ||
                                  (permission === "collect_multi_fabric" &&
                                    !policy[role]?.includes("collect"))
                                }
                                onChange={(_, checked) =>
                                  setPolicy((p) => ({
                                    ...p,
                                    [role]: checked
                                      ? [...p[role], permission]
                                      : p[role].filter(
                                          (v) =>
                                            v !== permission &&
                                            !(
                                              permission === "collect" &&
                                              v === "collect_multi_fabric"
                                            ),
                                        ),
                                  }))
                                }
                              />
                            ) : (
                              "禁止（固定）"
                            )}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {confirm && (
                <>
                  <Alert
                    isInline
                    variant="warning"
                    title="この Project の直接・継承割当すべてに反映します。複数ロールの許可は和集合です。"
                  />
                  <FormGroup label="変更理由">
                    <TextInput
                      aria-label="変更理由"
                      value={reason}
                      onChange={(_, v) => setReason(v)}
                      isRequired
                      maxLength={500}
                    />
                  </FormGroup>
                  <FormGroup label="自分の現在のパスワード">
                    <TextInput
                      aria-label="自分の現在のパスワード"
                      type="password"
                      value={password}
                      onChange={(_, v) => setPassword(v)}
                      autoComplete="current-password"
                      isRequired
                    />
                  </FormGroup>
                </>
              )}
              <div className="account-toolbar">
                <Button type="submit">
                  {confirm ? "再認証してロール設定を保存" : "変更内容を確認"}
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
