import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Checkbox,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { InlineJob, CliCode } from "./OfflineAnalysis";
type Request = (path: string, body?: object) => Promise<any>;
export function EvidenceImport({
  project,
  request,
  manage,
}: {
  project: string;
  request: Request;
  manage: Request;
}) {
  const [file, setFile] = useState<File | null>(null),
    [checksum, setChecksum] = useState(""),
    [sensitive, setSensitive] = useState(false),
    [ack, setAck] = useState(false),
    [large, setLarge] = useState(false);
  const [receiving, setReceiving] = useState(false),
    [busy, setBusy] = useState(false),
    [progress, setProgress] = useState(0),
    [staging, setStaging] = useState<any>(null),
    [sealed, setSealed] = useState<any>(null),
    [job, setJob] = useState<any>(null),
    [error, setError] = useState("");
  const [password, setPassword] = useState(""),
    [reason, setReason] = useState("");
  const stop = useRef(false),
    version = useRef(0),
    key = useRef("");
  useEffect(() => () => { version.current++; stop.current=true; }, []);
  const base = `projects/${project}/evidence-uploads`;
  function reset() {
    version.current++;
    setStaging(null);
    setSealed(null);
    setProgress(0);
    setError("");
    setAck(false);
    setPassword("");
    key.current = "";
  }
  async function upload() {
    if (!file) return;
    const ticket = version.current;
    setReceiving(true);
    setError("");
    stop.current = false;
    let upload = staging;
    try {
      if (!upload) {
        upload = await request(base, {
          filename: file.name,
          size: file.size,
          checksum: checksum.trim() || null,
          sensitive,
        });
        if (ticket !== version.current) return;
        setStaging(upload);
      }
      let offset = upload.offset;
      while (offset < file.size && !stop.current) {
        const bytes = new Uint8Array(
          await file.slice(offset, offset + upload.chunk_bytes).arrayBuffer(),
        );
        const hash = Array.from(
          new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)),
        )
          .map((b) => b.toString(16).padStart(2, "0"))
          .join("");
        let binary = "";
        for (let i = 0; i < bytes.length; i += 8192)
          binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
        const reply = await request(`${base}/${upload.id}/chunk`, {
          offset,
          sha256: hash,
          content: btoa(binary),
        });
        if (ticket !== version.current) return;
        offset = reply.offset;
        upload = { ...upload, offset };
        setStaging(upload);
        setProgress(offset);
      }
      if (offset === file.size) {
        const result = await request(`${base}/${upload.id}/seal`, {});
        if (ticket === version.current) {
          setSealed(result);
          key.current = crypto.randomUUID();
        }
      }
    } catch (e) {
      if (ticket === version.current) setError((e as Error).message);
    } finally {
      if (ticket === version.current) setReceiving(false);
    }
  }
  async function submit() {
    setBusy(true);
    setError("");
    try {
      const result = await manage(`${base}/${sealed.id}/jobs`, {
        sha256: sealed.sha256,
        request_key: key.current,
        acknowledge_sensitive: ack,
        current_password: password,
        reason,
      });
      setJob(result);
      setSealed(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
      setPassword("");
    }
  }
  return (
    <Card>
      <CardBody className="evidence-import-form">
        <Title headingLevel="h1">インポート</Title>
        <p>
          別環境の Evidence Package を Project
          に受領します。検証済みの資料として保管し、機器への接続・設定投入・台帳更新は行いません。
        </p>
        {!project ? (
          <Alert
            isInline
            variant="info"
            title="受領先の Project を選択してください。"
          />
        ) : (
          <>
            <p>
              ヘッダーの基盤・機器範囲では取り込み内容を絞りません。受領先は選択
              Project 全体です。Support Bundle のインポートは対象外です。
            </p>
            {error && <Alert isInline variant="danger" title={error} />}
            <fieldset disabled={receiving || busy}>
              <legend>受領ファイル</legend>
              <label htmlFor="evidence-upload-file">
                Evidence Package（tar.gz）
              </label>
              <input
                id="evidence-upload-file"
                type="file"
                accept=".gz,.tar.gz"
                onChange={(e) => {
                  reset();
                  setFile(e.target.files?.[0] || null);
                  setLarge(false);
                }}
              />
              <label htmlFor="evidence-upload-checksum">
                外部 checksum（SHA-256、任意）
              </label>
              <TextInput
                id="evidence-upload-checksum"
                value={checksum}
                onChange={(_, v) => {
                  reset();
                  setChecksum(v);
                }}
              />
              <label htmlFor="evidence-upload-kind">機密区分</label>
              <FormSelect
                id="evidence-upload-kind"
                value={sensitive ? "sensitive" : "sanitized"}
                onChange={(_, v) => {
                  reset();
                  setSensitive(v === "sensitive");
                }}
              >
                <FormSelectOption value="sanitized" label="秘密値除去版" />
                <FormSelectOption value="sensitive" label="機密原文を含む" />
              </FormSelect>
              <p>
                区分は archive
                の内容で検証します。通常を選択しても機密版を通常として受領できません。checksum
                は送信者の真正性を保証する署名ではありません。
              </p>
              {file && (
                <p>ファイルサイズ：{file.size.toLocaleString()} bytes</p>
              )}
              {file && file.size >= 1024 ** 3 && (
                <>
                  <Alert
                    isInline
                    variant="warning"
                    title="1 GiB 以上のファイルです。展開には追加の空き容量が必要です。"
                  />
                  <Checkbox
                    id="evidence-large-ack"
                    label="容量と受領先を確認しました"
                    isChecked={large}
                    onChange={(_, v) => setLarge(v)}
                  />
                </>
              )}
              <Button
                isDisabled={
                  !file ||
                  busy ||
                  receiving ||
                  (file.size >= 1024 ** 3 && !large) ||
                  !!sealed
                }
                onClick={() => void upload()}
              >
                {staging ? "受領を再開" : "アップロード"}
              </Button>
            </fieldset>
            {(receiving || staging) && (
              <section aria-label="受領進捗">
                <p>
                  {progress.toLocaleString()} / {file?.size.toLocaleString()}{" "}
                  bytes
                </p>
                <progress
                  value={progress}
                  max={file?.size || 1}
                  aria-label="アップロード済み bytes"
                />
                {receiving && (
                  <Button
                    variant="secondary"
                    onClick={() => {
                      stop.current = true;
                    }}
                  >
                    受領を一時停止
                  </Button>
                )}
                <p>
                  未完了の受領は 7
                  日間保持します。同じ画面では一時停止位置から再開できます。
                </p>
              </section>
            )}
            {sealed && (
              <section aria-label="受領内容の確認">
                <Title headingLevel="h2">検証・インポート</Title>
                <p>受領 ID：{sealed.id}</p>
                <p>archive SHA-256：{sealed.sha256}</p>
                <p>
                  {checksum
                    ? "外部 checksum と一致"
                    : "外部 checksum なし。内部 Manifest と全 member の検証を行います。"}
                </p>
                <label htmlFor="evidence-import-reason">受領理由</label>
                <TextInput
                  id="evidence-import-reason"
                  value={reason}
                  onChange={(_, v) => setReason(v)}
                  isDisabled={busy}
                />
                {sensitive && (
                  <>
                    <Checkbox
                      id="evidence-sensitive-ack"
                      label="機密原文を含む資料を、この Project で受領します"
                      isChecked={ack}
                      onChange={(_, v) => setAck(v)}
                      isDisabled={busy}
                    />
                    <label htmlFor="evidence-import-password">
                      自分のログインパスワード（再認証）
                    </label>
                    <TextInput
                      id="evidence-import-password"
                      type="password"
                      value={password}
                      onChange={(_, v) => setPassword(v)}
                      isDisabled={busy}
                    />
                  </>
                )}
                <Button
                  isDisabled={
                    busy || !reason.trim() || (sensitive && (!ack || !password))
                  }
                  onClick={() => void submit()}
                >
                  検証してインポート
                </Button>
              </section>
            )}
            {job && <InlineJob ident={job.id} request={request} />}
          </>
        )}
      </CardBody>
    </Card>
  );
}
export function EvidenceImportResult({ value }: { value: any }) {
  const data = value.data;
  return (
    <section aria-label="Evidence インポート結果">
      <Title headingLevel="h2">インポート結果</Title>
      <dl>
        <dt>Package ID</dt>
        <dd>{data.package_id}</dd>
        <dt>受領状態</dt>
        <dd>
          {data.already_imported
            ? "同じ ID・hash の受領済みデータを確認"
            : "検証・保管完了"}
        </dd>
        <dt>機密区分</dt>
        <dd>
          {data.contains_verbatim_config ? "機密原文を含む" : "秘密値除去版"}
        </dd>
        <dt>外部 checksum</dt>
        <dd>
          {data.verification.external_checksum_verified ? "一致" : "なし"}
        </dd>
        <dt>archive SHA-256</dt>
        <dd>{data.verification.archive_sha256}</dd>
      </dl>
      <p>台帳への取り込みやラボ生成は別の明示操作です。</p>
      <details>
        <summary>同等の CLI</summary>
        <CliCode code={value.cli} label="Evidence import の同等 CLI" />
      </details>
    </section>
  );
}
