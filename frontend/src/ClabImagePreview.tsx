import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { ClabImageInstall } from "./ClabImageInstall";
import { BastionConnection } from "./BastionConnection";
import { InlineJob, CliCode } from "./OfflineAnalysis";

type Request = (path: string, body?: object) => Promise<any>;
export function ClabImagePreview({
  items,
  projects,
  request,
  manage,
}: {
  items: any[];
  projects: any[];
  request: Request;
  manage: Request;
}) {
  const [servers, setServers] = useState<any[]>([]),
    [project, setProject] = useState(""),
    [image, setImage] = useState(""),
    [server, setServer] = useState("");
  const [connection, setConnection] = useState<any>(null),
    [password, setPassword] = useState(""),
    [reason, setReason] = useState("");
  const [preview, setPreview] = useState<any>(null);
  const generation = useRef(0);
  const [busy, setBusy] = useState(false),
    [job, setJob] = useState(""),
    [error, setError] = useState("");
  useEffect(() => {
    generation.current++;
    setPreview(null);
  }, [job]);
  useEffect(() => {
    let active = true;
    request("admin/clab-servers")
      .then((v) => {
        if (active) setServers(v.items.map((s: any) => s.server));
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, []);
  const allowed = (a: string[]) => a.includes("*") || a.includes(project);
  const images = items.filter((v) => allowed(v.allowed_projects));
  const destinations = servers.filter(
    (v) => v.enabled && allowed(v.allowed_projects),
  );
  const selectedImage = images.find((v) => v.id === image),
    selectedServer = destinations.find((v) => v.id === server);
  async function run() {
    setBusy(true);
    setError("");
    setJob("");
    try {
      const result = await manage("admin/image-preview-jobs", {
        project_id: project,
        server_id: server,
        server_revision: selectedServer.revision,
        artifact_id: image,
        artifact_revision: selectedImage.revision,
        request_key: crypto.randomUUID().replaceAll("-", ""),
        current_password: password,
        reason,
        bastion: selectedServer.transport === "ssh" ? connection : null,
      });
      setJob(result.id);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
      setPassword("");
      setConnection((v: any) =>
        v ? { ...v, password: "", key_passphrase: "" } : null,
      );
    }
  }
  return (
    <section aria-label="Image 導入前確認">
      <Title headingLevel="h3">登録済み Image の導入前確認</Title>
      <p>
        新しく取得するサーバーの TAG・Image ID・platform と、配置先・Docker root
        の保護空き容量を確認します。Image の導入・転送・起動は行いません。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <FormGroup
        label="Image 確認に利用する Project"
        fieldId="image-preview-project"
      >
        <FormSelect
          id="image-preview-project"
          value={project}
          isDisabled={busy}
          onChange={(_, v) => {
            setProject(v);
            setImage("");
            setServer("");
            setConnection(null);
            setJob("");
          }}
        >
          <FormSelectOption value="" label="Project を選択してください" />
          {projects.map((p) => (
            <FormSelectOption key={p.id} value={p.id} label={p.name} />
          ))}
        </FormSelect>
      </FormGroup>
      <FormGroup label="確認する Image / TAG" fieldId="image-preview-artifact">
        <FormSelect
          id="image-preview-artifact"
          value={image}
          isDisabled={busy || !project}
          onChange={(_, v) => {
            setImage(v);
            setJob("");
          }}
        >
          <FormSelectOption value="" label="Image を選択してください" />
          {images.map((v) => (
            <FormSelectOption
              key={v.id}
              value={v.id}
              label={`${v.inspection.reference} / revision ${v.revision} / ${v.id.slice(0, 12)}`}
            />
          ))}
        </FormSelect>
      </FormGroup>
      <FormGroup
        label="Image 導入先の実行サーバー"
        fieldId="image-preview-server"
      >
        <FormSelect
          id="image-preview-server"
          value={server}
          isDisabled={busy || !project}
          onChange={(_, v) => {
            setServer(v);
            setConnection(null);
            setJob("");
          }}
        >
          <FormSelectOption value="" label="実行サーバーを選択してください" />
          {destinations.map((v) => (
            <FormSelectOption
              key={v.id}
              value={v.id}
              label={`${v.name} / ${v.transport} / revision ${v.revision}`}
            />
          ))}
        </FormSelect>
      </FormGroup>
      {selectedServer?.transport === "ssh" && (
        <BastionConnection
          key={server + project}
          project={project}
          scope=""
          request={request}
          value={connection}
          onChange={setConnection}
          purpose="server"
          disabled={busy}
          routesPath={`admin/clab-server-routes?server_id=${encodeURIComponent(server)}&project_id=${encodeURIComponent(project)}`}
        />
      )}
      <FormGroup
        label="Image 確認の再認証パスワード"
        fieldId="image-preview-password"
      >
        <TextInput
          id="image-preview-password"
          type="password"
          autoComplete="current-password"
          value={password}
          isDisabled={busy}
          onChange={(_, v) => setPassword(v)}
        />
      </FormGroup>
      <FormGroup label="Image 確認の理由" fieldId="image-preview-reason">
        <TextInput
          id="image-preview-reason"
          value={reason}
          maxLength={1000}
          isDisabled={busy}
          onChange={(_, v) => setReason(v)}
        />
      </FormGroup>
      <Button
        isLoading={busy}
        isDisabled={
          busy ||
          !selectedImage ||
          !selectedServer ||
          !password ||
          !reason.trim() ||
          (selectedServer.transport === "ssh" &&
            (!connection ||
              (connection.method === "runtime-password" &&
                (!connection.username || !connection.password))))
        }
        onClick={() => void run()}
      >
        Image の導入前確認を実行
      </Button>
      {job && (
        <InlineJob
          ident={job}
          request={request}
          onFinished={() => {
            const ticket = generation.current;
            request(`jobs/${job}/artifacts`)
              .then((v) => {
                if (ticket === generation.current) setPreview(v);
              })
              .catch(() => {
                if (ticket === generation.current) setPreview(null);
              });
          }}
        />
      )}
      {preview && (
        <ClabImageInstall
          key={job}
          previewJob={job}
          value={preview}
          request={request}
          manage={manage}
          local={selectedServer?.transport === "local"}
          project={project}
        />
      )}
    </section>
  );
}

export function ClabImagePreviewResult({ value }: { value: any }) {
  const result = value.data,
    plan = result.plan;
  const states: Record<string, string> = {
    READY: "導入前の条件を確認済み",
    ALREADY_PRESENT: "同じ Image が導入済み・load 不要",
    BLOCKED_TAG_COLLISION: "同じ TAG が別の Image を参照",
    BLOCKED_PLATFORM: "platform が不一致",
    BLOCKED_CAPACITY: "容量・inode・保存先を確認できない、または保護下限不足",
  };
  return (
    <section aria-label="Image 導入前確認の結果">
      <Title headingLevel="h2">Image 導入前確認の結果</Title>
      <Alert
        isInline
        variant={
          ["READY", "ALREADY_PRESENT"].includes(plan.state) ? "info" : "warning"
        }
        title={states[plan.state] || plan.state}
      >
        実際の Image
        導入・転送・起動は行っていません。条件はこの確認時点の状態です。
      </Alert>
      {plan.blockers.map((s: string, i: number) => (
        <p key={i}>{s}</p>
      ))}
      <dl>
        <dt>Image / TAG</dt>
        <dd>{plan.artifact.reference}</dd>
        <dt>Image ID</dt>
        <dd style={{ overflowWrap: "anywhere" }}>{plan.artifact.image_id}</dd>
        <dt>Platform</dt>
        <dd>{plan.artifact.platform}</dd>
        <dt>実行サーバー</dt>
        <dd>
          {plan.server.id} / revision {plan.server.revision}
        </dd>
        <dt>取得日時</dt>
        <dd>{plan.server.probe_completed_at}</dd>
        <dt>配置先</dt>
        <dd style={{ overflowWrap: "anywhere" }}>
          {result.destinations.staging}
        </dd>
        <dt>Docker root</dt>
        <dd style={{ overflowWrap: "anywhere" }}>
          {result.destinations.docker || "未確認"}
        </dd>
      </dl>
      {plan.estimate && (
        <>
          <p>
            配置先と Docker root
            が同一、または識別不明の場合は両方の追加容量を合算します。見積りは上限を保証するものではありません。
          </p>
          <div className="alred-table-scroll">
            <table
              className="alred-data-table"
              aria-label="Image 導入前の容量確認"
            >
              <thead>
                <tr>
                  <th>保存先</th>
                  <th>状態</th>
                  <th>見積り追加容量</th>
                  <th>空き容量</th>
                  <th>保護容量</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(plan.estimate.capacity).map(
                  ([role, v]: [string, any]) => (
                    <tr key={role}>
                      <td>{role === "staging" ? "配置先" : "Docker root"}</td>
                      <td>{v.status}</td>
                      <td>{(v.additional_bytes / 1024 ** 2).toFixed(1)} MiB</td>
                      <td>
                        {v.available_bytes === null
                          ? "未確認"
                          : (v.available_bytes / 1024 ** 3).toFixed(2) + " GiB"}
                      </td>
                      <td>
                        {v.hold_reserve_bytes === null
                          ? "未確認"
                          : (v.hold_reserve_bytes / 1024 ** 3).toFixed(2) +
                            " GiB"}
                      </td>
                    </tr>
                  ),
                )}
              </tbody>
            </table>
          </div>
        </>
      )}
      {value.cli && (
        <details>
          <summary>同等の CLI</summary>
          <CliCode code={value.cli} label="Image 導入前確認の同等 CLI" />
        </details>
      )}
    </section>
  );
}
