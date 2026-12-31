import { ImagePreferences, ImageSummary } from "./ImagePreferences";
import { ImageDistribution } from "./ImageDistribution";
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
  initialServer,
  goServers,
}: {
  initialServer: string;
  goServers: () => void;
  request: Request;
  manage: Request;
}) {
  const [tab, switchTab] = useState(initialServer ? 2 : 0),
    [fileMode, useFile] = useState(false);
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
  const [editing, edit] = useState<any>(), [message, notify] = useState("");
  const generation = useRef(0);
  const [listError, setListError] = useState("");
  const [needsRefresh, setNeedsRefresh] = useState(false);
  const [loading, setLoading] = useState(false);
  function invalidateCatalog() {
    ++generation.current;
    setLoading(false);
    setNeedsRefresh(true);
  }
  function reload() {
    const current = ++generation.current;
    setLoading(true);
    edit(undefined);
    request("admin/clab-images")
      .then((v) => {
        if (active.current && current === generation.current) {
          setData(v);
          setNeedsRefresh(false);
          setListError("");
        }
      })
      .catch((e) => {
        if (!active.current || current !== generation.current) return;
        if (e.status === 401 || e.status === 403) setData(null);
        setListError(e.message);
      })
      .finally(() => {
        if (active.current && current === generation.current) setLoading(false);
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
    setPassword("");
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
      if (active.current)
        setError(
          e.message +
            (e.code === "WEBUI_STORAGE_UNAVAILABLE"
              ? " 登録は自動再送しません。実行履歴と「登録済み Image」の一覧を照合してください。"
              : ""),
        );
    } finally {
      if (active.current) setBusy(false);
    }
  }
  const allowed = all ? ["*"] : projects;
  const cli =
    data && file
      ? `alred clab-server image-catalog --root ${shell(data.root)} --store ${shell(data.store_path)} --archive ${shell(file.name)} --revision ${revision} --source-note ${shell(source.trim() || "保存アーカイブのアップロード")} ${allowed.map((id) => "--project-id " + shell(id)).join(" ")}`
      : "";
  return (
    <section>
      <Title headingLevel="h2">Container image 管理</Title>
      <p>
        Project ごとに利用範囲を指定し、検査した Image
        を保管します。配布先はローカルまたは SSH
        接続の実行サーバーです。導入してもラボは起動しません。
      </p>
      <div className="lab-actions">
        {["登録済み Image", "Image を登録", "実行サーバー別の配置状況"].map(
          (name, index) => (
            <Button
              key={name}
              variant={tab === index ? "primary" : "secondary"}
              aria-pressed={tab === index}
              isDisabled={busy}
              onClick={() => {
                switchTab(index);
                edit(undefined); notify("");
                setPassword("");
                setAck(false);
              }}
            >
              {name}
            </Button>
          ),
        )}
      </div>
      {error && <Alert isInline variant="danger" title={error} />}
      {listError && (
        <Alert isInline variant="warning" title="登録済み Image を取得できません">
          {listError}
          {data && <p>前回の一覧を表示しています。登録・導入の結果は実行履歴と最新の一覧で確認してください。</p>}
        </Alert>
      )}
      {needsRefresh && (
        <p role="status">登録結果が未確認です。実行履歴または「この Job の状態を再確認」で結果を確認し、一覧を更新してから未登録の TAG を選び直してください。</p>
      )}
      {(tab === 0 || listError || (needsRefresh && (tab !== 1 || fileMode))) && (
        <Button variant="secondary" isDisabled={loading || busy} onClick={reload}>
          Image 一覧を更新
        </Button>
      )}
      {tab === 0 && (
        <>
          <p>★ は新規ラボと対応する動作試験の既定 Image です。用途ごとに最初に登録した Image を自動選択します。変更は各行の「設定」から行えます。</p>
          {message && <Alert isInline variant="success" title={message} />}
          <div className="alred-table-scroll">
            <table className="alred-data-table">
              <thead>
                <tr>
                  <th>Image / TAG</th>
                  <th>用途</th>
                  <th>既定 Image</th>
                  <th>初期割り当て</th>
                  <th>操作</th>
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
                        {v.inspection.manifest_digest && (
                          <p>Manifest digest: {v.inspection.manifest_digest}</p>
                        )}
                      </details>
                    </td>
                    <ImageSummary data={data} item={v} />
                    <td><Button variant="secondary" aria-label={v.inspection.reference+" の設定"} onClick={()=>{
                      edit(v); notify("");
                      requestAnimationFrame(()=>document.querySelector(".image-preferences")?.scrollIntoView({block:"center"}));
                    }}>設定</Button></td>
                    <td>{v.inspection.platform}</td>
                    <td>
                      {(v.inspection.archive_bytes / 1024 ** 2).toFixed(1)} MiB
                    </td>
                    <td>
                      {v.allowed_projects
                        .map((p: string) =>
                          p === "*"
                            ? "全 Project"
                            : data.projects.find((s: any) => s.id === p)
                                ?.name || p,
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
          {editing && <ImagePreferences key={editing.id} data={data} item={editing}
            save={manage} close={()=>edit(undefined)} done={()=>{notify("Image 設定を保存しました。"); reload();}}/>}
          {data && (
            <ClabImagePreview
              items={data.items}
              projects={data.projects}
              request={request}
              manage={manage}
            />
          )}
        </>
      )}
      {tab === 1 && (
        <div className="lab-actions">
          <Button
            isDisabled={busy}
            variant={fileMode ? "secondary" : "primary"}
            onClick={() => {
              useFile(false);
              setPassword("");
              setAck(false);
            }}
          >
            ローカル Docker から取得
          </Button>
          <Button
            isDisabled={busy}
            variant={fileMode ? "primary" : "secondary"}
            onClick={() => useFile(true)}
          >
            ファイルをアップロード
          </Button>
        </div>
      )}
      {data && (tab === 2 || (tab === 1 && !fileMode)) && (
        <ImageDistribution
          key={tab}
          source={tab === 1}
          data={data}
          request={request}
          manage={manage}
          reload={reload}
          invalidateCatalog={invalidateCatalog}
          catalogStale={needsRefresh || !!listError || loading}
          initialServer={initialServer}
          goServers={goServers}
        />
      )}
      {tab === 1 && fileMode && (
        <>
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
          <FormGroup
            label="由来・利用許諾の確認内容（任意）"
            fieldId="image-source"
          >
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
          <FormGroup
            label="Image 登録確認用パスワード"
            fieldId="image-password"
          >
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
          {finished && (
            <Button onClick={() => switchTab(0)}>登録一覧を確認</Button>
          )}
        </>
      )}
    </section>
  );
}
