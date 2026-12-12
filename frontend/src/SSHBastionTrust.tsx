import React, { useState } from "react";
import {
  Alert,
  Button,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";

export function SSHBastionTrust({
  request,
  current,
  dirty,
  onSaved,
}: {
  request: (path: string, body?: object) => Promise<any>;
  current: any;
  dirty: boolean;
  onSaved: () => Promise<void>;
}) {
  const [profile, setProfile] = useState("");
  const [result, setResult] = useState<any>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [fingerprint, setFingerprint] = useState("");
  const [password, setPassword] = useState("");
  const [reason, setReason] = useState("");
  const [message, setMessage] = useState("");
  async function act(enroll = false) {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      if (enroll) {
        await request("admin/ssh-bastion/keys/enroll", {
          preview: result.id,
          fingerprint,
          current_password: password,
          reason,
        });
        setPassword("");
        setResult(null);
        setFingerprint("");
        await onSaved();
        setMessage(
          "踏み台のホスト鍵を登録しました。次の接続からこの鍵を検証します。",
        );
      } else {
        setResult(null);
        setFingerprint("");
        setPassword("");
        setResult(
          await request("admin/ssh-bastion/keys/scan", {
            revision: current.revision,
            profile,
          }),
        );
      }
    } catch (error) {
      setError((error as Error).message);
      setPassword("");
    } finally {
      setBusy(false);
    }
  }
  return (
    <section aria-label="踏み台のホスト鍵確認">
      <Title headingLevel="h2">踏み台のホスト鍵確認</Title>
      <p>
        保存済み接続先への SSH handshake
        で公開鍵だけを取得します。ログイン・機器コマンドは実行しません。IP
        アドレス指定に対応します。DNS 名は管理者が検証済み known_hosts
        を配置してください。
      </p>
      {dirty && (
        <Alert
          isInline
          variant="info"
          title="先に定義の変更を保存してください。未保存の接続先にはアクセスしません。"
        />
      )}
      {error && <Alert isInline variant="danger" title={error} />}
      {message && <Alert isInline variant="success" title={message} />}
      <fieldset
        disabled={busy || dirty || current.revision === "missing"}
        style={{ border: 0, padding: 0, minWidth: 0 }}
      >
        <FormGroup
          label="ホスト鍵を確認する接続先"
          fieldId="bastion-trust-profile"
        >
          <FormSelect
            id="bastion-trust-profile"
            value={profile}
            onChange={(_, v) => {
              setProfile(v);
              setResult(null);
              setFingerprint("");
              setPassword("");
              setMessage("");
            }}
          >
            <FormSelectOption value="" label="選択してください" />
            {Object.entries(current.document?.ssh_profiles || {}).map(
              ([id, p]: [string, any]) => (
                <FormSelectOption
                  key={id}
                  value={id}
                  label={`${id} / ${p.host}:${p.port}`}
                />
              ),
            )}
          </FormSelect>
        </FormGroup>
        <Button
          variant="secondary"
          isDisabled={!profile}
          isLoading={busy}
          onClick={() => void act()}
        >
          踏み台のホスト鍵を取得
        </Button>
        {result && (
          <>
            <p>
              接続先: {result.endpoint} / 状態:{" "}
              {
                (
                  {
                    new: "未登録",
                    match: "登録鍵と一致",
                    changed: "登録鍵と不一致",
                  } as any
                )[result.status]
              }
            </p>
            <p style={{ overflowWrap: "anywhere" }}>
              取得 fingerprint: <code>{result.fingerprint}</code>
            </p>
            {result.registered_fingerprints.map((v: string) => (
              <p key={v} style={{ overflowWrap: "anywhere" }}>
                登録済み: <code>{v}</code>
              </p>
            ))}
            {result.status === "changed" && (
              <Alert
                isInline
                variant="danger"
                title="登録鍵と異なります。自動更新できません。サーバー交換・再作成・接続先誤りを確認してください。"
              />
            )}
            {result.status === "new" && (
              <>
                <Alert
                  isInline
                  variant="warning"
                  title="サーバー管理者など別経路で fingerprint を確認してください。取得しただけでは相手の正当性は保証されません。"
                />
                <FormGroup
                  label="確認した fingerprint（完全一致）"
                  fieldId="bastion-trust-fingerprint"
                >
                  <TextInput
                    id="bastion-trust-fingerprint"
                    value={fingerprint}
                    onChange={(_, v) => setFingerprint(v)}
                  />
                </FormGroup>
                <FormGroup
                  label="ホスト鍵の登録理由"
                  fieldId="bastion-trust-reason"
                >
                  <TextInput
                    id="bastion-trust-reason"
                    value={reason}
                    onChange={(_, v) => setReason(v)}
                  />
                </FormGroup>
                <FormGroup
                  label="ホスト鍵登録の本人確認パスワード"
                  fieldId="bastion-trust-password"
                >
                  <TextInput
                    id="bastion-trust-password"
                    type="password"
                    value={password}
                    onChange={(_, v) => setPassword(v)}
                  />
                </FormGroup>
                <Button
                  isDisabled={
                    !reason.trim() ||
                    !password ||
                    fingerprint !== result.fingerprint
                  }
                  onClick={() => void act(true)}
                >
                  確認した踏み台の鍵を登録
                </Button>
              </>
            )}
          </>
        )}
      </fieldset>
    </section>
  );
}
