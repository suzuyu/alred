import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  FormGroup,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { InlineJob, CliCode } from "./OfflineAnalysis";
import { ClabImagePreview } from "./ClabImagePreview";
type Request = (path: string, body?: object) => Promise<any>;
const shell = (s: string) => "'" + s.replaceAll("'", "'\\''") + "'";
export function ClabImages({
  request,
  manage,
}: {
  request: Request;
  manage: Request;
}) {
  const [data, setData] = useState<any>(null),
    [file, setFile] = useState<File | null>(null);
  const [staging, setStaging] = useState<any>(null),
    [sealed, setSealed] = useState(false);
  const [checksum, setChecksum] = useState(""),
    [projects, setProjects] = useState<string[]>([]);
  const [all, setAll] = useState(false),
    [source, setSource] = useState("");
  const [password, setPassword] = useState(""),
    [reason, setReason] = useState("");
  const [ack, setAck] = useState(false),
    [revision, setRevision] = useState("0");
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [job, setJob] = useState("");
  const [finished, setFinished] = useState(false);
  const stop = useRef(false),
    active = useRef(true),
    key = useRef("");
  const base = "admin/image-uploads";
  function reload() {
    request("admin/clab-images")
      .then((v) => {
        if (active.current) setData(v);
      })
      .catch((e) => {
        if (active.current) setError(e.message);
      });
  }
  useEffect(() => {
    reload();
    return () => {
      active.current = false;
      stop.current = true;
    };
  }, []);
  async function upload() {
    if (!file) return;
    setBusy(true);
    setError("");
    stop.current = false;
    let ticket = staging;
    try {
      if (!ticket) {
        ticket = await request(base, {
          filename: file.name,
          size: file.size,
          checksum: checksum.trim() || null,
        });
        if (!active.current) return;
        setStaging(ticket);
      }
      while (ticket.offset < file.size && !stop.current) {
        const bytes = new Uint8Array(
          await file
            .slice(ticket.offset, ticket.offset + ticket.chunk_bytes)
            .arrayBuffer(),
        );
        const hash = Array.from(
          new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)),
        )
          .map((b) => b.toString(16).padStart(2, "0"))
          .join("");
        let binary = "";
        for (let i = 0; i < bytes.length; i += 8192)
          binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
        const reply = await request(`${base}/${ticket.id}/chunk`, {
          offset: ticket.offset,
          sha256: hash,
          content: btoa(binary),
        });
        if (!active.current) return;
        ticket = { ...ticket, offset: reply.offset };
        setStaging(ticket);
      }
      if (ticket.offset === file.size && !stop.current) {
        await request(`${base}/${ticket.id}/seal`, {});
        if (active.current) {
          setSealed(true);
          key.current = crypto.randomUUID().replaceAll("-", "");
        }
      }
    } catch (e: any) {
      if (active.current) setError(e.message);
    } finally {
      if (active.current) setBusy(false);
    }
  }
  async function register() {
    setBusy(true);
    setError("");
    setJob("");
    setFinished(false);
    try {
      const reply = await manage(`${base}/${staging.id}/jobs`, {
        request_key: key.current,
        revision: Number(revision),
        project_ids: all ? ["*"] : projects,
        source_note: source,
        acknowledge_source: ack,
        current_password: password,
        reason,
      });
      if (active.current) setJob(reply.id);
    } catch (e: any) {
      if (active.current) setError(e.message);
    } finally {
      setPassword("");
      if (active.current) setBusy(false);
    }
  }
  const allowed = all ? ["*"] : projects;
  const cli =
    data && file
      ? `alred clab-server image-catalog --root ${shell(data.root)} --store ${shell(data.store_path)} --archive ${shell(file.name)} --revision ${revision} --source-note ${shell(source)} ${allowed.map((id) => "--project-id " + shell(id)).join(" ")}`
      : "";
  return (
    <section>
      <Title headingLevel="h2">Container image 管理</Title>
      <p>
        全 Project 共通の Image 保管領域です。Docker save の単一 Image・TAG
        を検査して登録します。転送・load・起動は実装中です。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <Button variant="secondary" onClick={reload}>
        Image 一覧を更新
      </Button>
      <div className="alred-table-scroll">
        <table className="alred-data-table">
          <thead>
            <tr>
              <th>Image / TAG</th>
              <th>Platform</th>
              <th>容量</th>
              <th>利用可能 Project</th>
              <th>revision</th>
              <th>由来・利用確認</th>
            </tr>
          </thead>
          <tbody>
            {(data?.items || []).map((v: any) => (
              <tr key={v.id}>
                <td>
                  {v.inspection.reference}
                  <details>
                    <summary>識別子</summary>
                    <p>Archive SHA-256: {v.id}</p>
                    <p>Config digest: {v.inspection.image_config_digest}</p>
                  </details>
                </td>
                <td>{v.inspection.platform}</td>
                <td>
                  {(v.inspection.archive_bytes / 1024 ** 2).toFixed(1)} MiB
                </td>
                <td>
                  {v.allowed_projects
                    .map((p: string) =>
                      p === "*"
                        ? "全 Project"
                        : data.projects.find((s: any) => s.id === p)?.name || p,
                    )
                    .join(", ")}
                </td>
                <td>{v.revision}</td>
                <td>{v.source_note}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {data && (
        <ClabImagePreview
          items={data.items}
          projects={data.projects}
          request={request}
          manage={manage}
        />
      )}
      <Title headingLevel="h3">Image archive をアップロード・登録</Title>
      <FormGroup
        label="Docker save archive（tar / tar.gz）"
        fieldId="image-archive"
      >
        <input
          id="image-archive"
          type="file"
          accept=".tar,.gz"
          disabled={busy}
          onChange={(e) => {
            setFile(e.target.files?.[0] || null);
            setChecksum("");
            setStaging(null);
            setSealed(false);
            setJob("");
            setAck(false);
            key.current = "";
          }}
        />
      </FormGroup>
      <FormGroup label="外部 SHA-256（任意）" fieldId="image-checksum">
        <TextInput
          id="image-checksum"
          value={checksum}
          isDisabled={busy || !!staging}
          onChange={(_, v) => setChecksum(v)}
        />
      </FormGroup>
      {file && file.size >= 1024 ** 3 && (
        <Alert
          isInline
          variant="warning"
          title="1 GiB 以上の Image です。アップロード先の保護空き容量と追加コピー容量を検査します。"
        />
      )}
      <Button
        isDisabled={busy || !file || sealed}
        onClick={() => void upload()}
      >
        {staging ? "アップロードを再開" : "アップロード"}
      </Button>
      {busy && !sealed && (
        <Button
          onClick={() => {
            stop.current = true;
          }}
        >
          アップロードを中断
        </Button>
      )}
      {staging && (
        <p>
          受領: {staging.offset} / {file?.size} bytes。
          {sealed ? "受領済み・内容は未検証" : "受領中／中断"}。受領期限は 7
          日です。
        </p>
      )}
      <Checkbox
        id="image-all-projects"
        label="すべての Project に利用を許可"
        isChecked={all}
        isDisabled={busy}
        onChange={(_, v) => setAll(v)}
      />
      {!all && (
        <FormGroup
          label="利用可能 Project（複数選択）"
          fieldId="image-projects"
        >
          <select
            id="image-projects"
            multiple
            size={4}
            style={{ width: "100%" }}
            disabled={busy}
            value={projects}
            onChange={(e) =>
              setProjects(
                Array.from(e.currentTarget.selectedOptions, (o) => o.value),
              )
            }
          >
            {(data?.projects || []).map((v: any) => (
              <option key={v.id} value={v.id}>
                {v.name}
              </option>
            ))}
          </select>
        </FormGroup>
      )}
      <FormGroup label="由来・利用許諾の確認内容" fieldId="image-source">
        <TextInput
          id="image-source"
          value={source}
          isDisabled={busy}
          maxLength={1024}
          onChange={(_, v) => setSource(v)}
        />
      </FormGroup>
      <FormGroup
        label="登録の期待 revision（新規は 0）"
        fieldId="image-revision"
      >
        <TextInput
          id="image-revision"
          type="number"
          min={0}
          value={revision}
          isDisabled={busy}
          onChange={(_, v) => setRevision(v)}
        />
      </FormGroup>
      <Checkbox
        id="image-ack"
        label="由来・利用許諾と公開先 Project を確認しました"
        isChecked={ack}
        isDisabled={busy}
        onChange={(_, v) => setAck(v)}
      />
      <FormGroup label="Image 登録確認用パスワード" fieldId="image-password">
        <TextInput
          id="image-password"
          type="password"
          autoComplete="current-password"
          value={password}
          isDisabled={busy}
          onChange={(_, v) => setPassword(v)}
        />
      </FormGroup>
      <FormGroup label="Image 登録理由" fieldId="image-reason">
        <TextInput
          id="image-reason"
          value={reason}
          isDisabled={busy}
          onChange={(_, v) => setReason(v)}
        />
      </FormGroup>
      <Button
        isDisabled={
          busy ||
          !sealed ||
          !ack ||
          !allowed.length ||
          !source.trim() ||
          !reason.trim() ||
          !password ||
          !/^\d+$/.test(revision) ||
          !!job
        }
        onClick={() => void register()}
      >
        検査して Image を登録
      </Button>
      {cli && (
        <>
          <p>
            CLI は archive を置いた directory で実行してください。Image
            を取得・実行する command ではありません。
          </p>
          <CliCode label="Image 登録の同等 CLI" code={cli} />
        </>
      )}
      {job && (
        <>
          <InlineJob
            ident={job}
            request={request}
            onFinished={() => {
              setFinished(true);
              reload();
            }}
          />
          <Button
            variant="secondary"
            isDisabled={!finished}
            onClick={() => {
              setJob("");
              setAck(false);
              key.current = crypto.randomUUID().replaceAll("-", "");
            }}
          >
            別の受付として再確認する
          </Button>
        </>
      )}
    </section>
  );
}
