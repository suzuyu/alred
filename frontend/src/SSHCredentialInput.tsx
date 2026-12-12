import React, { useState } from "react";
import {
  Alert,
  Button,
  FormGroup,
  TextArea,
  TextInput,
} from "@patternfly/react-core";

export function SSHCredentialInput({
  sourceId,
  profileId,
  request,
  onRegistered,
}: {
  sourceId: string;
  profileId: string;
  request: (path: string, body?: object) => Promise<any>;
  onRegistered: (ref: string) => void;
}) {
  const [content, setContent] = useState(""),
    [password, setPassword] = useState(""),
    [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  async function register() {
    setBusy(true);
    setError("");
    try {
      const result = await request("admin/ssh-credentials", {
        source_id: sourceId,
        content,
        current_password: password,
        reason,
      });
      onRegistered(result.result.credential_ref);
      setReason("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setContent("");
      setPassword("");
      setBusy(false);
    }
  }
  return (
    <section aria-label={`秘密鍵の登録 ${profileId}`}>
      <p>
        秘密鍵ファイルをアップロードするか、本文を貼り付けてください。登録後の参照を
        SSH 定義に保存します。暗号化された鍵のパスフレーズは実行時に入力します。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <label htmlFor={`ssh-key-file-${profileId}`}>
        秘密鍵ファイル（64 KiB 以下）
      </label>
      <input
        id={`ssh-key-file-${profileId}`}
        type="file"
        disabled={busy}
        onChange={async (e) => {
          const file = e.target.files?.[0];
          e.target.value = "";
          setError("");
          if (!file) return;
          if (file.size > 65536) {
            setContent("");
            setError("秘密鍵は 64 KiB 以下にしてください。");
            return;
          }
          setContent(await file.text());
        }}
      />
      <FormGroup
        label="秘密鍵の本文を貼り付け"
        fieldId={`ssh-key-paste-${profileId}`}
      >
        <TextArea
          id={`ssh-key-paste-${profileId}`}
          value={content}
          onChange={(_, v) => setContent(v)}
          isDisabled={busy}
          autoComplete="off"
          spellCheck={false}
          resizeOrientation="vertical"
        />
      </FormGroup>
      <FormGroup label="鍵登録の理由" fieldId={`ssh-key-reason-${profileId}`}>
        <TextInput
          id={`ssh-key-reason-${profileId}`}
          value={reason}
          maxLength={500}
          onChange={(_, v) => setReason(v)}
        />
      </FormGroup>
      <FormGroup
        label="自分の現在のパスワード"
        fieldId={`ssh-key-password-${profileId}`}
      >
        <TextInput
          id={`ssh-key-password-${profileId}`}
          type="password"
          value={password}
          autoComplete="current-password"
          onChange={(_, v) => setPassword(v)}
        />
      </FormGroup>
      <Button
        variant="secondary"
        isDisabled={
          busy ||
          !content ||
          !password ||
          !reason.trim() ||
          new TextEncoder().encode(content).length > 65536
        }
        onClick={() => void register()}
      >
        再認証して秘密鍵を登録
      </Button>
    </section>
  );
}
