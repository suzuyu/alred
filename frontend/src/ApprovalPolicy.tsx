import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  Form,
  FormGroup,
  TextInput,
  Title,
} from "@patternfly/react-core";

export function ApprovalPolicy({
  scopeId,
  get,
  change,
  busy,
}: {
  scopeId: string;
  get: (path: string) => Promise<any>;
  change: (path: string, body: object, revision?: number) => Promise<any>;
  busy: boolean;
}) {
  const [view, setView] = useState<any>(null),
    [selected, setSelected] = useState(false);
  const [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  const [password, setPassword] = useState(""),
    [reason, setReason] = useState("");
  const [confirm, setConfirm] = useState(false),
    [tick, setTick] = useState(0);
  const path = `iam/scopes/${encodeURIComponent(scopeId)}/approval-policy`;
  useEffect(() => {
    let active = true;
    setView(null);
    setError("");
    setConfirm(false);
    setPassword("");
    if (scopeId)
      void get(path)
        .then((v) => {
          if (active) {
            setView(v);
            setSelected(
              v.sources.find((s: any) => s.scope_id === scopeId)
                ?.require_separate_approver || false,
            );
          }
        })
        .catch((e) => {
          if (active) setError(e.message);
        });
    return () => {
      active = false;
    };
  }, [scopeId, tick]);
  if (!scopeId) return null;
  return (
    <section aria-label="承認制限" className="account-action-boundary">
      <Title headingLevel="h2">Overlay の承認制限</Title>
      <p>
        計画作成者と承認者を分ける任意の設定です。承認操作には基本ロールの「Overlay
        計画の承認」許可が必要です。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {notice && <Alert isInline variant="success" title={notice} />}
      {view && (
        <>
          <p>
            実効設定：
            {view.require_separate_approver
              ? "別担当者の承認が必要"
              : "自己承認を許可"}
          </p>
          <ul>
            {view.sources.map((s: any) => (
              <li key={s.scope_id}>
                {s.name}：
                {s.require_separate_approver
                  ? "別担当者の承認が必要"
                  : "追加の制限なし"}
                {s.scope_id !== scopeId && "（継承元）"}
              </li>
            ))}
          </ul>
          <p>
            親範囲で必須の場合は、この範囲でチェックを外しても緩和されません。
          </p>
          {view.editable ? (
            <Form
              onSubmit={async (e) => {
                e.preventDefault();
                setError("");
                setNotice("");
                if (!confirm) {
                  setConfirm(true);
                  return;
                }
                try {
                  await change(path, {
                    policy_revision: view.revision,
                    require_separate_approver: selected,
                    current_password: password,
                    reason,
                  });
                  setNotice("承認制限を保存しました。");
                  setTick((t) => t + 1);
                } catch (e) {
                  setError((e as Error).message);
                } finally {
                  setPassword("");
                  setConfirm(false);
                }
              }}
            >
              <Checkbox
                id="approval-policy-separation"
                label="この範囲で別担当者の承認を必須にする"
                isChecked={selected}
                isDisabled={busy || confirm}
                onChange={(_, v) => setSelected(v)}
              />
              {confirm && (
                <>
                  <FormGroup label="承認制限の変更理由">
                    <TextInput
                      aria-label="承認制限の変更理由"
                      value={reason}
                      onChange={(_, v) => setReason(v)}
                      isRequired
                      maxLength={500}
                    />
                  </FormGroup>
                  <FormGroup label="承認制限変更の本人確認">
                    <TextInput
                      aria-label="承認制限変更の本人確認"
                      type="password"
                      value={password}
                      onChange={(_, v) => setPassword(v)}
                      isRequired
                      autoComplete="current-password"
                    />
                  </FormGroup>
                </>
              )}
              <Button type="submit" isDisabled={busy}>
                {confirm ? "再認証して承認制限を保存" : "承認制限の変更を確認"}
              </Button>
              {confirm && (
                <Button
                  variant="link"
                  isDisabled={busy}
                  onClick={() => {
                    setConfirm(false);
                    setPassword("");
                  }}
                >
                  戻る
                </Button>
              )}
            </Form>
          ) : (
            <p>設定は Project または基盤のオーナーが管理します。</p>
          )}
        </>
      )}
    </section>
  );
}
