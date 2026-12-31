import React, { useState } from "react";
import {
  Alert,
  Button,
  FormGroup,
  FormSelect,
  FormSelectOption,
  Radio,
  TextInput,
  Title,
} from "@patternfly/react-core";

export function SSHBastionTrust({
  request,
  current,
  dirty,
  onSaved,
  fixedProfile,
  viaServer,
  viaProject,
}: {
  request: (path: string, body?: object) => Promise<any>;
  current: any;
  dirty: boolean;
  onSaved: () => Promise<void>;
  fixedProfile?: string;
  viaServer?: boolean;
  viaProject?: string;
}) {
  const [profile, setProfile] = useState(fixedProfile || "");
  const via =
    viaServer ?? current.document?.ssh_profiles?.[profile]?.server_via;
  const label = fixedProfile ? "実行サーバー" : "踏み台";
  const [result, setResult] = useState<any>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [fingerprint, setFingerprint] = useState("");
  const [password, setPassword] = useState("");
  const [reason, setReason] = useState("");
  const [message, setMessage] = useState("");
  const [trustPreview, setTrustPreview] = useState("");
  const offerTofu =
    !!fixedProfile && result?.status === "new" && result.tofu_allowed;
  const tofu = offerTofu && trustPreview === result.id;
  function chooseMethod(trust: boolean) {
    setTrustPreview(trust ? result.id : "");
    setFingerprint("");
    setPassword("");
    setError("");
  }
  async function act(enroll = false) {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      if (enroll) {
        await request("admin/ssh-bastion/keys/enroll", {
          preview: result.id,
          fingerprint: tofu ? result.fingerprint : fingerprint,
          ...(tofu ? { trust_first_seen: true } : {}),
          current_password: password,
          reason,
        });
        setPassword("");
        setTrustPreview("");
        setResult(null);
        setFingerprint("");
        await onSaved();
        setMessage(
          `${label}のホスト鍵を登録しました。次の接続からこの鍵を検証します。`,
        );
      } else {
        setTrustPreview("");
        setResult(null);
        setFingerprint("");
        setPassword("");
        setResult(
          await request("admin/ssh-bastion/keys/scan", {
            revision: current.revision,
            profile,
            ...(via ? { via_project: viaProject } : {}),
          }),
        );
      }
    } catch (error) {
      const message = (error as Error).message;
      setError(message.includes("WEBUI_STORAGE_UNAVAILABLE") && !enroll
        ? "ホスト鍵の取得結果を確認できません。少し待って「" + label + "のホスト鍵を取得」を押してください。" + message
        : message);
      setPassword("");
    } finally {
      setBusy(false);
    }
  }
  return (
    <section aria-label={label + "のホスト鍵確認"}>
      <Title headingLevel="h2">{label}のホスト鍵確認</Title>
      <p>
        {via
          ? "踏み台に登録済み鍵でログインし、実行サーバーの公開鍵だけを取得します。実行サーバーにはログインしません。"
          : "保存済み接続先への SSH handshake で公開鍵だけを取得します。ログイン・機器コマンドは実行しません。"}{" "}
        IP アドレス指定に対応します。DNS 名は管理者が検証済み known_hosts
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
        {!fixedProfile && (
          <FormGroup
            label="ホスト鍵を確認する接続先"
            fieldId="bastion-trust-profile"
          >
            <FormSelect
              id="bastion-trust-profile"
              value={profile}
              onChange={(_, v) => {
                setProfile(v);
                setTrustPreview("");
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
        )}
        {via && !viaProject && (
          <p>
            {fixedProfile
              ? "踏み台経由のホスト鍵確認には、上の Project を選択してください。"
              : "踏み台経由の鍵確認は「Containerlab 実行サーバー」で利用 Project を選択してください。"}
          </p>
        )}
        <Button
          variant="secondary"
          isDisabled={!profile || Boolean(via && !viaProject)}
          isLoading={busy}
          onClick={() => void act()}
        >
          {label}のホスト鍵を取得
        </Button>
        {result && (
          <>
            <p>
              接続先: {result.endpoint}
              {!result.endpoint.startsWith("[") && "（ポート 22）"} / 状態:{" "}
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
              鍵の種類 <code>{result.key_type}</code> ／ 取得 fingerprint:{" "}
              <code>{result.fingerprint}</code>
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
                {offerTofu && (
                  <FormGroup label="初回登録の確認方法" role="radiogroup">
                    <Radio
                      id="server-trust-manual"
                      name="server-trust-method"
                      label="別経路で指紋を照合する（既定）"
                      isChecked={!tofu}
                      onChange={() => chooseMethod(false)}
                    />
                    <Radio
                      id="server-trust-tofu"
                      name="server-trust-method"
                      label="初回の鍵を信頼する（TOFU）"
                      description="検証用の環境などで、VM コンソールでの指紋確認を省略します。"
                      isChecked={tofu}
                      onChange={() => chooseMethod(true)}
                    />
                  </FormGroup>
                )}
                {tofu ? (
                  <Alert
                    isInline
                    variant="warning"
                    title="初回は相手の本人確認ができないため、誤ったサーバーの鍵を信頼するおそれがあります。"
                  >
                    接続先の
                    IP・ポートと鍵を確認してください。次回からは登録した鍵と一致しない場合に接続を拒否します。
                  </Alert>
                ) : (
                  <>
                    <Alert
                      isInline
                      variant="warning"
                      title="サーバー管理者など別経路で fingerprint を確認してください。取得しただけでは相手の正当性は保証されません。"
                    />
                    {fixedProfile && (
                      <details className="clab-advanced">
                        <summary>Linux サーバーで指紋を確認する方法</summary>
                        <p>
                          信頼できる VM コンソールなどで次のコマンドを実行し、
                          表示された指紋のうち取得した値と一致する SHA256:
                          から始まる部分を入力します。
                          一致しない場合は登録せず、接続先を確認してください。
                        </p>
                        <code style={{ overflowWrap: "anywhere" }}>
                          {
                            'for key in /etc/ssh/ssh_host_*_key.pub; do ssh-keygen -E sha256 -lf "$key"; done'
                          }
                        </code>
                      </details>
                    )}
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
                  </>
                )}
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
                    (!tofu && fingerprint !== result.fingerprint)
                  }
                  onClick={() => void act(true)}
                >
                  {tofu
                    ? "このホスト鍵を信頼して登録"
                    : `確認した${label}の鍵を登録`}
                </Button>
              </>
            )}
          </>
        )}
      </fieldset>
    </section>
  );
}

// Check the saved endpoint locally. A network handshake always requires a click.
export function ServerHostTrust({
  profile,
  request,
  viaProject,
  expectedRevision,
  onReady,
  onRegistrationStatus,
  onSaved,
}: {
  profile: string;
  request: (path: string, body?: object) => Promise<any>;
  viaProject?: string;
  expectedRevision?: string;
  onReady?: (ready: boolean) => void;
  onRegistrationStatus?: (ready: boolean) => void;
  onSaved?: () => void;
}) {
  const [status, setStatus] = useState<{
    revision: string;
    endpoint: string;
    via: boolean;
    registered: boolean;
  }>();
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  React.useEffect(() => {
    let active = true;
    setError("");
    setStatus(undefined);
    onReady?.(false);
    onRegistrationStatus?.(false);
    request(
      "admin/ssh-bastion/keys/status?profile=" + encodeURIComponent(profile),
    )
      .then((result) => {
        if (!active) return;
        if (expectedRevision && expectedRevision !== result.revision)
          throw Error(
            "SSH 定義が変更されました。「接続先を再読み込み」で確認してください。",
          );
        setStatus(result);
        onReady?.(result.registered);
        onRegistrationStatus?.(result.registered);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [profile, expectedRevision, refresh]);
  return (
    <section className="clab-workspace">
      {error && <Alert isInline variant="danger" title={error} />}
      {!status && !error && <p>ホスト鍵の登録状況を確認しています…</p>}
      {status && (
        <>
          <strong>
            {status.endpoint}{" "}
            {status.registered
              ? "ホスト鍵は登録済みです。接続時に照合します。"
              : "実行サーバーのホスト鍵が未登録です。"}
          </strong>
          {!status.registered && (
            <p>
              {onReady
                ? "診断の前に、ここでホスト鍵を取得し、確認方法を選んで登録してください。"
                : "実行サーバーの情報だけを保存することもできます。診断にはホスト鍵の登録が必要です。"}
            </p>
          )}
          {(!onReady || !status.registered) && (
            <SSHBastionTrust
              key={JSON.stringify([profile, status.revision, viaProject])}
              fixedProfile={profile}
              viaProject={viaProject}
              viaServer={status.via}
              request={request}
              current={{ revision: status.revision }}
              dirty={false}
              onSaved={async () => {
                setStatus({ ...status, registered: true });
                onSaved?.();
                onReady?.(true);
                onRegistrationStatus?.(true);
              }}
            />
          )}
        </>
      )}
      {(error || (status && !status.registered)) && (
        <Button variant="link" onClick={() => setRefresh((v) => v + 1)}>
          ホスト鍵の登録状況を再確認
        </Button>
      )}
    </section>
  );
}
