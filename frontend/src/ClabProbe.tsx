import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { JobProgress } from "./JobProgress";
import { useJobState } from "./useJobState";
import { CliCode } from "./OfflineAnalysis";

import { BastionConnection } from "./BastionConnection";

type Request = (path: string, body?: object) => Promise<any>;
function Status({
  id,
  get,
  completed,
  suspended,
}: {
  id: string;
  get: Request;
  completed: () => void;
  suspended: boolean;
}) {
  const { job, error } = useJobState(id, get, suspended);
  const [failure, setFailure] = useState("");
  useEffect(() => {
    if (job && !["queued", "running", "cancel_requested"].includes(job.state))
      completed();
  }, [job?.state]);
  return (
    <>
      {(error || failure) && (
        <Alert isInline variant="danger" title={error || failure} />
      )}
      {job && (
        <JobProgress
          job={job}
          label={
            job.state === "succeeded"
              ? "環境確認結果を保存済み"
              : job.state === "failed"
                ? "環境確認失敗"
                : job.state === "cancelled"
                  ? "環境確認中断"
                  : "環境確認中"
          }
        />
      )}
      {job?.error && <Alert isInline variant="warning" title={job.error} />}
      {job && ["queued", "running"].includes(job.state) && (
        <Button
          variant="secondary"
          onClick={() =>
            get(`jobs/${id}/cancel`, {
              reason: "利用者による環境確認の中断",
            }).catch((e) => setFailure(e.message))
          }
        >
          環境確認を中断
        </Button>
      )}
    </>
  );
}

export function ClabProbe({
  server,
  busy,
  get,
  change,
  refreshed,
  projects,
}: {
  server: any;
  projects: { id: string; name: string }[];
  busy: boolean;
  get: Request;
  change: (path: string, body: object, revision: number) => Promise<any>;
  refreshed: () => void;
}) {
  const [password, setPassword] = useState(""),
    [reason, setReason] = useState("");
  const [job, setJob] = useState(""),
    [error, setError] = useState(""),
    [cli, setCli] = useState(false);
  const [project, setProject] = useState("");
  const [connection, setConnection] = useState<any>(null);
  const [routes, setRoutes] = useState<any[]>([]);
  const quote = (v: string) => "'" + v.replaceAll("'", "'\\''") + "'";
  const selectedRoute = routes.find((r) => r.id === connection?.route_id);
  const remoteCli =
    selectedRoute?.cli_base && connection
      ? selectedRoute.cli_base +
        ` --bastion-auth ${quote(connection.method)}` +
        (connection.method === "runtime-password"
          ? ` --bastion-username ${quote(connection.username)} --ask-bastion-pass`
          : " --ask-bastion-key-passphrase")
      : "";
  async function run() {
    setError("");
    try {
      const result = await change(
        "admin/clab-probe-jobs",
        {
          id: server.id,
          revision: server.revision,
          current_password: password,
          reason,
          request_key: crypto.randomUUID().replaceAll("-", ""),
          project_id: server.transport === "ssh" ? project : null,
          bastion: server.transport === "ssh" ? connection : null,
        },
        server.revision,
      );
      setJob(result.id);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPassword("");
      setConnection((v: any) =>
        v ? { ...v, password: "", key_passphrase: "" } : null,
      );
    }
  }
  return (
    <section>
      <Title headingLevel="h2">環境確認：{server.name}</Title>
      <p>
        Containerlab・Docker の version と導入済み Image
        を取得します。起動・Image の取得や導入は行いません。実行先 revision:{" "}
        {server.revision} ／ {server.docker_endpoint}
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {server.transport === "ssh" && (
        <>
          <FormGroup
            label="環境確認に利用する Project"
            fieldId="clab-probe-project"
          >
            <FormSelect
              id="clab-probe-project"
              value={project}
              isDisabled={busy}
              onChange={(_, v) => {
                setProject(v);
                setConnection(null);
              }}
            >
              <FormSelectOption value="" label="Project を選択してください" />
              {projects
                .filter(
                  (p) =>
                    server.allowed_projects.includes("*") ||
                    server.allowed_projects.includes(p.id),
                )
                .map((p) => (
                  <FormSelectOption key={p.id} value={p.id} label={p.name} />
                ))}
            </FormSelect>
          </FormGroup>
          {project && (
            <BastionConnection
              project={project}
              scope=""
              request={get}
              value={connection}
              onChange={setConnection}
              purpose="server"
              onChoices={setRoutes}
              disabled={busy}
              routesPath={`admin/clab-server-routes?server_id=${encodeURIComponent(server.id)}&project_id=${encodeURIComponent(project)}`}
            />
          )}
          <p>
            ホスト鍵は共通 SSH 定義で検証します。経路が表示されない場合は、登録
            profile の server 用途・Web 実行元・Project 許可を確認してください。
          </p>
        </>
      )}
      <FormGroup
        label="環境確認の再認証パスワード"
        fieldId="clab-probe-password"
      >
        <TextInput
          id="clab-probe-password"
          type="password"
          autoComplete="current-password"
          value={password}
          isDisabled={busy}
          onChange={(_, v) => setPassword(v)}
        />
      </FormGroup>
      <FormGroup label="環境確認の理由" fieldId="clab-probe-reason">
        <TextInput
          id="clab-probe-reason"
          value={reason}
          isDisabled={busy}
          onChange={(_, v) => setReason(v)}
        />
      </FormGroup>
      <Button
        isDisabled={
          busy ||
          !password ||
          !reason.trim() ||
          !server.enabled ||
          (server.transport === "ssh" &&
            (!project ||
              !connection ||
              (connection.method === "runtime-password" &&
                (!connection.username || !connection.password))))
        }
        onClick={run}
      >
        環境確認を実行
      </Button>
      {(server.transport === "local" || remoteCli) && (
        <Button variant="link" onClick={() => setCli(!cli)}>
          環境確認の同等 CLI
        </Button>
      )}
      {(server.transport === "local" || remoteCli) && cli && (
        <CliCode
          label="環境確認 CLI"
          code={
            server.transport === "ssh"
              ? remoteCli
              : `alred clab-server probe --server-id ${quote(server.id)} --server-revision ${server.revision} --docker-endpoint ${quote(server.docker_endpoint)}`
          }
        />
      )}
      {server.transport === "ssh" && connection && !remoteCli && (
        <p>
          この経路は Web 専用です。CLI
          を利用する場合は実行元の許可設定を確認してください。
        </p>
      )}
      {job && (
        <Status id={job} get={get} completed={refreshed} suspended={busy} />
      )}
    </section>
  );
}

export function ClabEnvironment({ item }: { item: any }) {
  const [query, setQuery] = useState("vrnetlab/cisco_n9kv");
  const value = item.latest?.result;
  if (!value) return <p>環境情報は未取得です。</p>;
  const images = (value.images || []).filter((row: any) =>
    `${row.repository}:${row.tag}`.includes(query),
  );
  return (
    <section>
      <Title headingLevel="h3">保存済み環境情報</Title>
      {!item.environment_confirmed && (
        <Alert
          isInline
          variant="warning"
          title="現登録での完全な確認は未完了です。表示された過去・部分取得だけで Image の不足や稼働可否を判断しないでください。"
        />
      )}
      <p>
        Containerlab: {value.containerlab_version || "未確認"} ／ Docker server:{" "}
        {value.docker_server_version || "未確認"} ／ {value.os || "未確認"} /{" "}
        {value.architecture || "未確認"}
      </p>
      <p>
        取得完了: {value.completed_at || "未完了"} ／ 登録 revision:{" "}
        {value.revision} ／ endpoint: {value.endpoint || "未確認"}
      </p>
      {value.error_code && <p>確認状態: {value.error_code}</p>}
      <ul>
        {Object.entries(value.commands || {}).map(
          ([name, c]: [string, any]) => (
            <li key={name}>
              {name}: {c.status} / exit {c.exit_code ?? "未取得"}
            </li>
          ),
        )}
      </ul>
      <FormGroup
        label="Image の絞り込み（repository / TAG）"
        fieldId="clab-images-query"
      >
        <TextInput
          id="clab-images-query"
          value={query}
          onChange={(_, v) => setQuery(v)}
        />
      </FormGroup>
      <div style={{ overflowX: "auto" }}>
        <table
          className="pf-v6-c-table pf-m-compact"
          aria-label="導入済み Image"
        >
          <thead>
            <tr>
              <th>Repository</th>
              <th>TAG</th>
              <th>Image ID</th>
            </tr>
          </thead>
          <tbody>
            {images.slice(0, 200).map((r: any) => (
              <tr key={r.repository + ":" + r.tag}>
                <td>{r.repository}</td>
                <td>{r.tag}</td>
                <td style={{ overflowWrap: "anywhere" }}>{r.image_id}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!images.length && (
        <p>
          {item.environment_confirmed
            ? "条件に一致する Image はありません。"
            : "一致する Image を確認できません。未取得の可能性があります。"}
        </p>
      )}
      {images.length > 200 && (
        <p>
          {images.length} 件中 200
          件を表示しています。絞り込みを追加してください。
        </p>
      )}
    </section>
  );
}
