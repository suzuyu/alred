import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  FormGroup,
  Form,
  TextInput,
  Title,
} from "@patternfly/react-core";
export function DownloadSettings({
  request,
}: {
  request: (path: string, body?: object) => Promise<any>;
}) {
  const [value, setValue] = useState<any>(null),
    [warning, setWarning] = useState(""),
    [archive, setArchive] = useState(""),
    [artifact, setArtifact] = useState("");
  const [password, setPassword] = useState(""),
    [reason, setReason] = useState(""),
    [message, setMessage] = useState(""),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  function load(v: any) {
    setValue(v);
    setWarning(String(v.warning_bytes));
    setArchive(v.max_archive_bytes === null ? "" : String(v.max_archive_bytes));
    setArtifact(
      v.max_artifact_bytes === null ? "" : String(v.max_artifact_bytes),
    );
  }
  useEffect(() => {
    let active = true;
    request("admin/download-policy")
      .then((v) => {
        if (active) load(v);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, []);
  async function save() {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const reply = await request("admin/download-policy", {
        revision: value.revision,
        current_password: password,
        reason,
        policy: {
          schema_version: 1,
          warning_bytes: Number(warning),
          max_archive_bytes: archive ? Number(archive) : null,
          max_artifact_bytes: artifact ? Number(artifact) : null,
        },
      });
      load(reply.result);
      setMessage("ダウンロード設定を保存しました。");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPassword("");
      setBusy(false);
    }
  }
  const valid = (v: string, optional = false) =>
    (optional && !v) ||
    (/^[0-9]+$/.test(v) && Number.isSafeInteger(Number(v)) && Number(v) > 0);
  return (
    <section>
      <Title headingLevel="h1">ダウンロード設定</Title>
      {error && <Alert isInline variant="danger" title={error} />}
      {message && <Alert isInline variant="success" title={message} />}
      <p>
        既定は 1 GiB（1073741824
        bytes）以上で警告します。上限の空欄はサイズによる制限なしです。ディスク空き容量の保護は常に適用します。既存
        CLI の Evidence Package 等の上限は変更しません。
      </p>
      {value && (
        <Form onSubmit={(event) => event.preventDefault()}>
          <p style={{ overflowWrap: "anywhere" }}>
            共通設定ファイル：{value.path}。CLI
            側で編集した場合も次の取得・生成から適用します。
          </p>
          <FormGroup label="警告サイズ（bytes）" fieldId="download-warning">
            <TextInput
              id="download-warning"
              value={warning}
              onChange={(_, v) => setWarning(v)}
            />
          </FormGroup>
          <FormGroup
            label="ZIP サイズ上限（bytes・空欄は上限なし）"
            fieldId="download-archive"
          >
            <TextInput
              id="download-archive"
              value={archive}
              onChange={(_, v) => setArchive(v)}
            />
          </FormGroup>
          <FormGroup
            label="個別ダウンロード上限（bytes・空欄は上限なし）"
            fieldId="download-artifact"
          >
            <TextInput
              id="download-artifact"
              value={artifact}
              onChange={(_, v) => setArtifact(v)}
            />
          </FormGroup>
          <FormGroup label="現在のパスワード" fieldId="download-password">
            <TextInput
              id="download-password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(_, v) => setPassword(v)}
            />
          </FormGroup>
          <FormGroup label="変更理由" fieldId="download-reason">
            <TextInput
              id="download-reason"
              value={reason}
              onChange={(_, v) => setReason(v)}
            />
          </FormGroup>
          <Button
            isDisabled={
              busy ||
              !password ||
              !reason.trim() ||
              !valid(warning) ||
              !valid(archive, true) ||
              !valid(artifact, true)
            }
            onClick={() => void save()}
          >
            設定を保存
          </Button>
          <Button
            variant="link"
            isDisabled={busy}
            onClick={() =>
              void request("admin/download-policy")
                .then(load)
                .catch((e) => setError(e.message))
            }
          >
            再読込
          </Button>
        </Form>
      )}
    </section>
  );
}
