import React, { useState } from "react";
import { Alert, Button, FormGroup, TextInput } from "@patternfly/react-core";

export function ManagedPreflightRecovery({ ident, request, onChanged }: {
  ident: string;
  request: (path: string, body?: object) => Promise<any>;
  onChanged: () => void;
}) {
  const [reason, setReason] = useState(""), [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  return <details><summary>接続前の失敗を確認</summary>
    <section aria-label="接続前の失敗の確認">
      <p>管理者が、保存先検査による停止を確認します。worker の終了と投入記録がないことをサーバーで検証できた場合だけ、結果不明から接続前失敗に訂正します。設定投入・ロック解除は行いません。</p>
      {error && <Alert isInline variant="danger" title={error} />}
      <FormGroup label="確認理由" fieldId={`preflight-reason-${ident}`}>
        <TextInput id={`preflight-reason-${ident}`} value={reason} onChange={(_, v) => setReason(v)} />
      </FormGroup>
      <FormGroup label="管理者の現在のパスワード" fieldId={`preflight-password-${ident}`}>
        <TextInput type="password" autoComplete="current-password" id={`preflight-password-${ident}`} value={password} onChange={(_, v) => setPassword(v)} />
      </FormGroup>
      <Button isDisabled={busy || !reason.trim() || !password} onClick={async () => {
        setBusy(true); setError("");
        try {
          await request(`jobs/${ident}/managed-preflight-recovery`, { current_password: password, reason });
          onChanged();
        } catch (e) { setError((e as Error).message); }
        finally { setPassword(""); setBusy(false); }
      }}>接続前の失敗を検証して確定</Button>
    </section>
  </details>;
}
