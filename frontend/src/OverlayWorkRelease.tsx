import React, { useState } from "react";
import { Alert, Button, TextInput } from "@patternfly/react-core";

export function OverlayWorkRelease({ ident, request, onChanged }: {
  ident: string;
  request: (path: string, body?: object) => Promise<any>;
  onChanged: () => void;
}) {
  const [reason, setReason] = useState(""), [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  return <details>
    <summary>未投入の作業を中止・排他返却</summary>
    <p>計画や収集結果は保持します。関連ジョブが実行中・結果不明、または投入工程の記録がある場合は中止できません。VNI／VLAN／IP の割当予約は解除しません。</p>
    {error && <Alert isInline variant="danger" title={error} />}
    <TextInput aria-label="作業中止の理由" value={reason} onChange={(_, v) => setReason(v)} isDisabled={busy} />
    <TextInput aria-label="作業中止の本人確認パスワード" type="password" autoComplete="current-password" value={password} onChange={(_, v) => setPassword(v)} isDisabled={busy} />
    <Button variant="danger" isDisabled={busy || !reason.trim() || !password} onClick={async () => {
      setBusy(true); setError("");
      try { await request(`jobs/${ident}/overlay-release-work`, { reason, current_password: password }); onChanged(); }
      catch (e) { setError((e as Error).message); }
      finally { setPassword(""); setBusy(false); }
    }}>未投入の作業を中止して排他を返却</Button>
  </details>;
}
