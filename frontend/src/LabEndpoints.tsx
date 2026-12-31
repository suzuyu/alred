import { Topology } from "./LabDelivery";
import { LabRoute, StaticRoutes, invalidRoutes, routeDraft, routeCSV } from "./LabRoute";
import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  Form,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextArea,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { Estimate } from "./LabSizing";
import { TopologyCanvas } from "./TopologyCanvas";
import { JobProgress } from "./JobProgress";
import { useJobState } from "./useJobState";
import { CliCode } from "./OfflineAnalysis";
import { LabTransfer } from "./LabTransfer";
import { downloadFile } from "./download";

type Request = (path: string, body?: object) => Promise<any>;
export const headers = {
  linux: [
    "hostname",
    "VLAN_ID",
    "IP_CIDR",
    "DEF_GW",
    "IPV6_CIDR",
    "DEF_GW6",
    "LEAF1",
    "LEAF1_IF",
    "LEAF2",
    "LEAF2_IF",
    "SET_DEFAULT_ROUTE",
    "ROUTES4",
    "ROUTES6",
  ],
  kind: [
    "cluster",
    "hostname",
    "VLAN_ID",
    "IP_CIDR",
    "DEF_GW",
    "ROUTES4",
    "IPV6_CIDR",
    "DEF_GW6",
    "ROUTES6",
    "LEAF1",
    "LEAF1_IF",
    "LEAF2",
    "LEAF2_IF",
  ],
};
// Preserve management routing on rows created before route columns existed.
export function linuxForAppend(csv: string) {
  const lines = csv.trimEnd().split(/\r?\n/);
  const header = headers.linux.join(",");
  if (!lines[0] && lines.length === 1) return header;
  const existing = lines[0].replaceAll('"', "");
  if (existing === header) return lines.join("\n");
  const names = existing.split(",");
  if (![10, 11, 12].includes(names.length) || existing !== headers.linux.slice(0, names.length).join(",")) return null;
  const suffix = headers.linux.slice(names.length).map(k => k === "SET_DEFAULT_ROUTE" ? ",false" : ",").join("");
  return [header, ...lines.slice(1).map(row => row.trim() ? row + suffix : row)].join("\n");
}

export const workerName = (number: number) =>
  number === 1 ? "worker" : "worker" + number;
export function nextWorker(csv: string, cluster: string) {
  const [head, ...rows] = csv.split(/\r?\n/);
  const cols = head.replaceAll('"', "").split(",");
  const names = new Set(
    rows
      .map((row) => row.replaceAll('"', "").split(","))
      .filter((fields) => fields[cols.indexOf("cluster")] === cluster)
      .map((fields) => fields[cols.indexOf("hostname")]),
  );
  let i = 1;
  while (names.has(workerName(i))) i++;
  return workerName(i);
}
export const quoted = (v: string) => '"' + v.replaceAll('"', '""') + '"';
const shell = (v: string) => "'" + v.replaceAll("'", "'\\''") + "'";
function save(name: string, content: string) {
  const url = URL.createObjectURL(
    new Blob([content], { type: "text/csv;charset=utf-8" }),
  );
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function GenerationResult({
  id,
  request,
  project,
  change,
  published,
}: {
  id: string;
  request: Request;
  project: string;
  change: (path: string, body: any, revision: number) => Promise<any>;
  published: () => void;
}) {
  const [result, setResult] = useState<any>(null);
  const [files, setFiles] = useState<any[]>([]);
  const [failure, setFailure] = useState("");
  const [password, setPassword] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [isPublished, setIsPublished] = useState(false);
  const [kindOpen, openKind] = useState(false);
  const [scriptOpen, openScript] = useState(false);
  const { job, error } = useJobState(id, request, busy);
  async function publish() {
    setBusy(true);
    setFailure("");
    try {
      const inventory = await request(`projects/${project}/inventory`);
      await change(
        `projects/${project}/publish`,
        {
          revision: inventory.revision,
          plan_id: result.plan_id,
          current_password: password,
          reason,
        },
        inventory.revision,
      );
      setIsPublished(true);
      published();
    } catch (e: any) {
      setFailure(e.message);
    } finally {
      setBusy(false);
      setPassword("");
    }
  }
  useEffect(() => {
    let active = true;
    if (job?.state === "succeeded")
      request(`jobs/${id}/artifacts`)
        .then((v) => {
          if (active) {
            setResult(v.data);
            setFiles(v.files || []);
          }
        })
        .catch((e) => {
          if (active) setFailure(e.message);
        });
    return () => {
      active = false;
    };
  }, [id, job?.state]);
  return (
    <section>
      {job && (
        <JobProgress
          job={job}
          label={
            job.state === "succeeded"
              ? "追加世代を生成済み"
              : "Lab 追加世代を生成"
          }
        />
      )}
      {(error || failure || job?.error) && (
        <Alert
          isInline
          variant="warning"
          title={error || failure || job.error}
        />
      )}
      {job && ["queued", "running"].includes(job.state) && (
        <Button
          onClick={() =>
            request(`jobs/${id}/cancel`, {
              reason: "利用者による生成中断",
            }).catch((e) => setFailure(e.message))
          }
        >
          生成を中断
        </Button>
      )}
      {result && (
        <>
          <Alert
            isInline
            variant="success"
            title="新しい追加世代を作成しました。公開版・稼働中の Lab は変更していません。"
          />
          <p>生成世代: {result.generation_id}</p>
          <details onToggle={(e) => openKind(e.currentTarget.open)}>
            <summary>kind YAML</summary>
            {kindOpen && <Topology key={result.plan_id} kind plan={{
              request, base: "projects/" + project, plan_id: result.plan_id,
              generation_id: result.generation_id,
            }} />}
          </details>
          <details onToggle={(e) => openScript(e.currentTarget.open)}>
            <summary>初期化スクリプト</summary>
            {scriptOpen && <Topology key={result.plan_id} script plan={{
              request, base: "projects/" + project, plan_id: result.plan_id,
              generation_id: result.generation_id,
            }} />}
          </details>
          {files
            .filter((f) => f.path === "lab-runtime.tar.gz")
            .map((f) => (
              <Button
                key={f.id}
                variant="secondary"
                onClick={() =>
                  downloadFile(request, `jobs/${id}/artifacts/${f.id}`).catch(
                    (e) => setFailure(e.message),
                  )
                }
              >
                topology・startup Config・Linux script 一式を取得（tar.gz）
              </Button>
            ))}
          {result.bundle && (
            <>
              <p>固定世代の bundle です。取得だけでは転送・起動しません。</p>
              {result.bundle.execution_directory && (
                <p>
                  実行先 directory: {result.bundle.execution_directory}
                  （このパス専用）
                </p>
              )}
              {result.bundle_cli && (
                <CliCode label="bundle 作成の CLI" code={result.bundle_cli} />
              )}
            </>
          )}
          {result.bundle_unavailable && (
            <Alert isInline variant="info" title={result.bundle_unavailable} />
          )}
          <LabTransfer
            planId={result.plan_id}
            project={project}
            lab={result.lab_id}
            generation={result.generation_id}
            request={request}
          />
          <p>追加 node: {result.added_nodes.join(", ")}</p>
          <p>
            結線の追加: {result.diff.links.added.length} 本 ／ 削除:{" "}
            {result.diff.links.removed.length} 本
          </p>
          <ul>
            {result.diff.links.added.map((v: any, i: number) => (
              <li key={i}>
                {v.map((e: string[]) => e.join(":")).join(" ↔ ")}
              </li>
            ))}
          </ul>
          <ul>
            {result.diff.links.removed.map((v: any, i: number) => (
              <li key={i}>
                削除: {v.map((e: string[]) => e.join(":")).join(" ↔ ")}
              </li>
            ))}
          </ul>
          <p>
            Leaf Config:{" "}
            {
              result.diff.configs.filter((v: any) => v.status !== "UNCHANGED")
                .length
            }{" "}
            台変更
          </p>
          {result.plan_id && (
            <section>
              <Title headingLevel="h3">生成世代を台帳へ公開</Title>
              <p>
                表示した差分を確認して公開してください。機器台帳の生成世代を更新します。転送・起動は実施しません。
              </p>
              <CliCode label="生成世代公開の CLI" code={result.publish_cli} />
              {isPublished ? (
                <Alert
                  isInline
                  variant="success"
                  title="生成世代を台帳へ公開しました。"
                />
              ) : (
                <Form>
                  <FormGroup
                    label="公開確認用パスワード"
                    fieldId="endpoint-publish-password"
                  >
                    <TextInput
                      id="endpoint-publish-password"
                      type="password"
                      autoComplete="current-password"
                      value={password}
                      onChange={(_, v) => setPassword(v)}
                    />
                  </FormGroup>
                  <FormGroup label="公開理由" fieldId="endpoint-publish-reason">
                    <TextInput
                      id="endpoint-publish-reason"
                      value={reason}
                      onChange={(_, v) => setReason(v)}
                    />
                  </FormGroup>
                  <Button
                    onClick={() => void publish()}
                    isDisabled={busy || !password || !reason.trim()}
                  >
                    この生成世代を台帳へ公開
                  </Button>
                </Form>
              )}
            </section>
          )}
          {result.runtime_binding_required && !result.bundle && (
            <p>
              kind の bundle 作成には実行先 directory
              の固定が必要です。生成世代を CLI でも指定できます。
            </p>
          )}
        </>
      )}
    </section>
  );
}
export function LabEndpoints({
  project,
  request,
  change,
}: {
  project: string;
  request: Request;
  change: (path: string, body: any, revision: number) => Promise<any>;
}) {
  const [catalog, setCatalog] = useState<any>(null),
    [inventory, setInventory] = useState<any>(null);
  const [executionDirectory, setExecutionDirectory] = useState("");
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [ports, setPorts] = useState(["", "", "", ""]),
    [choices, setChoices] = useState<any>(null);
  const [vlan, setVlan] = useState(""),
    [kind, setKind] = useState("linux"),
    [name, setName] = useState("");
  const [role, setRole] = useState("control-plane"),
    [ipv4, setIPv4] = useState(""),
    [ipv6, setIPv6] = useState("");
  const [viaLab, route] = useState(true);
  const [routes, setRoutes] = useState(routeDraft());
  const [linux, setLinux] = useState(headers.linux.join(",") + "\n"),
    [cluster, setCluster] = useState(headers.kind.join(",") + "\n");
  const [result, setResult] = useState<any>(null),
    [cli, setCli] = useState(false);
  const [draftRevision, setDraftRevision] = useState(0);
  const [notice, setNotice] = useState("");
  const [diagram, setDiagram] = useState<any>(null);
  const [diagramHost, setDiagramHost] = useState("");
  const [diagramScope, setDiagramScope] = useState("all");
  const [diagramHosts, setDiagramHosts] = useState<string[]>([]);
  const [diagramNeighbors, setDiagramNeighbors] = useState(false);
  function invalidateDiagram() {
    setDiagramHost("");
    setDiagram((old: any) =>
      old
        ? {
            ...old,
            model: null,
            message: "描画範囲を変更しました。構成図を表示してください。",
          }
        : null,
    );
  }
  const [imageText, setImageText] = useState('{"topology":{"nodes":{}}}');
  let images: any = null;
  try {
    images = JSON.parse(imageText);
  } catch {
    /* YAML is normalized by server validation. */
  }
  const setImages = (value: any) =>
    setImageText(JSON.stringify(value, null, 2));
  const [imageMode, setImageMode] = useState("inherit");
  const [imageValue, setImageValue] = useState("");
  useEffect(() => {
    const saved = images?.topology?.nodes?.[name]?.image;
    setImageMode(saved ? "override" : "inherit");
    setImageValue(
      saved ||
        images?.topology?.kinds?.[kind === "linux" ? "linux" : "k8s-kind"]
          ?.image ||
        catalog?.image_defaults?.[kind === "linux" ? "linux" : "k8s-kind"] ||
        "",
    );
  }, [name, kind, catalog?.generation_id, imageText]);
  const [generationJob, setGenerationJob] = useState("");
  const [replaceEndpoints, setReplaceEndpoints] = useState(false);
  useEffect(() => {
    setReplaceEndpoints(false);
  }, [linux, cluster, imageText]);
  const base = `projects/${project}`;
  useEffect(() => {
    let active = true;
    if (!project) return;
    request(`${base}/inventory`)
      .then(async (value) => {
        if (!active) return;
        setInventory(value);
        if (value.backend === "containerlab" && value.lab) {
          const query = new URLSearchParams({
            lab_id: value.lab.lab_id,
            generation_id: value.lab.generation_id,
          });
          const data = await request(`${base}/lab-endpoints?${query}`);
          if (active) {
            setCatalog(data);
            if (data.endpoint_intent) {
              setLinux(data.endpoint_intent.csv.linux);
              setCluster(data.endpoint_intent.csv.kind);
              setImages(
                data.endpoint_intent.image_profile || {
                  topology: { nodes: {} },
                },
              );
            }
            setReplaceEndpoints(false);
          }
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [project]);
  function choose(i: number, value: string) {
    setPorts((old) =>
      old.map((v, n) =>
        n === i ? value : i % 2 === 0 && n === i + 1 ? "" : v,
      ),
    );
    setChoices(null);
    setVlan("");
  }
  async function loadDiagram() {
    setDiagramHost("");
    setBusy(true);
    setError("");
    try {
      setDiagram(
        await request(
          `${base}/lab-endpoint-diagram?` +
            new URLSearchParams({
              lab_id: catalog.lab_id,
              generation_id: catalog.generation_id,
              ...(diagramScope === "selected"
                ? {
                    diagram_hosts: diagramHosts.join(","),
                    diagram_neighbors: String(diagramNeighbors),
                  }
                : {}),
            }),
        ),
      );
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  async function candidates() {
    setBusy(true);
    setError("");
    setChoices(null);
    setVlan("");
    try {
      setChoices(
        await request(`${base}/lab-endpoint-candidates`, {
          lab_id: catalog.lab_id,
          generation_id: catalog.generation_id,
          left_host: ports[0],
          left_port: ports[1],
          right_host: ports[2],
          right_port: ports[3],
        }),
      );
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  function add() {
    if (
      !images ||
      typeof images !== "object" ||
      !images.topology ||
      typeof images.topology !== "object"
    ) {
      setError(
        "Image profile を「追加定義を検証」で確認してから、フォームで機器を追加してください。入力内容は保持しています。",
      );
      return;
    }
    const values: Record<string, string> = {
      hostname:
        kind === "linux"
          ? name
          : role === "worker"
            ? nextWorker(cluster, name)
            : role,
      cluster: name,
      VLAN_ID: vlan,
      IP_CIDR: ipv4,
      SET_DEFAULT_ROUTE: String(viaLab),
      ...routeCSV(routes),
      IPV6_CIDR: ipv6,
      LEAF1: ports[0],
      LEAF1_IF: ports[1],
      LEAF2: ports[2],
      LEAF2_IF: ports[3],
    };
    const fields = kind === "linux" ? headers.linux : headers.kind;
    const line = fields.map((k) => quoted(values[k] || "")).join(",") + "\n";
    if (kind === "linux") {
      const previous = linuxForAppend(linux);
      if (previous === null) {
        setError("Linux CSV の列順を確認してください。");
        return;
      }
      setLinux(previous + "\n" + line);
      route(true);
    } else setCluster((old) => old.trimEnd() + "\n" + line);
    {
      const nodes = { ...(images.topology?.nodes || {}) };
      if (imageMode === "override") nodes[name] = { image: imageValue };
      else delete nodes[name];
      setImages({ topology: { ...images.topology, nodes } });
    }
    setResult(null);
    setRoutes(routeDraft());
    setIPv4("");
    setIPv6("");
  }
  async function generate() {
    setBusy(true);
    setError("");
    try {
      const accepted = await request(`${base}/lab-endpoint-generations`, {
        revision: inventory.revision,
        lab_id: catalog.lab_id,
        generation_id: catalog.generation_id,
        linux_csv: linux,
        kind_cluster_csv: cluster,
        image_profile: imageText,
        replace_endpoints: replaceEndpoints,
        execution_directory: executionDirectory || null,
        request_key: crypto.randomUUID().replaceAll("-", ""),
      });
      setGenerationJob(accepted.id);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  async function validate() {
    setBusy(true);
    setError("");
    setResult(null);
    try {
      const validated = await request(`${base}/lab-endpoint-csv`, {
        lab_id: catalog.lab_id,
        generation_id: catalog.generation_id,
        linux_csv: linux,
        kind_cluster_csv: cluster,
        image_profile: imageText,
      });
      setResult(validated);
      setImages(validated.image_profile);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  async function draft(saveDraft: boolean) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const value = await request(
        saveDraft
          ? `${base}/lab-endpoint-draft`
          : `${base}/lab-endpoint-draft?lab_id=${encodeURIComponent(catalog.lab_id)}`,
        saveDraft
          ? {
              lab_id: catalog.lab_id,
              generation_id: catalog.generation_id,
              revision: draftRevision,
              linux_csv: linux,
              kind_cluster_csv: cluster,
              image_profile: imageText,
            }
          : undefined,
      );
      if (!saveDraft && value.revision > 0) {
        if (value.generation_id !== catalog.generation_id) {
          setError(
            `下書きの固定元世代 ${value.generation_id} が現在の公開世代と異なります。CLI で旧世代の内容を確認し、新世代で再検証してください。`,
          );
          return;
        }
        setLinux(value.linux_csv);
        setCluster(value.kind_cluster_csv);
        setImageText(value.image_profile || '{"topology":{"nodes":{}}}');
        setImageMode("inherit");
        setResult(null);
      }
      setDraftRevision(value.revision);
      setNotice(
        value.revision === 0
          ? "保存済みの下書きはありません。"
          : saveDraft
            ? "下書きを保存しました。公開・起動はしていません。"
            : "下書きを読み込みました。使用前に再検証してください。",
      );
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  const options = (values: string[]) => [
    <FormSelectOption key="" value="" label="選択してください" />,
    ...values.map((v) => <FormSelectOption key={v} value={v} label={v} />),
  ];
  const selected = choices?.vlans.find((v: any) => String(v.vlan) === vlan);
  return (
    <section>
      <Title headingLevel="h2">サーバー・クラスタ</Title>
      {error && <Alert isInline variant="danger" title={error} />}
      {notice && <Alert isInline variant="info" title={notice} />}
      {!project && (
        <Alert
          isInline
          variant="info"
          title="Lab Project を選択してください。"
        />
      )}
      {inventory && !catalog && !error && (
        <Alert
          isInline
          variant="info"
          title="Containerlab の「入力・生成」で Lab の計画を作成・公開してください。"
        />
      )}
      {catalog && (
        <>
          <p>
            固定世代: {catalog.generation_id}。変換済み Lab Config
            から接続先を選びます。
          </p>
          <section>
            <Title headingLevel="h3">Lab 構成図</Title>
            <p>
              固定した生成世代の結線です。稼働状態・到達性を示す表示ではありません。ホストを選び、接続先
              Leaf の入力へ反映できます。
            </p>
            <FormGroup label="描画範囲" fieldId="endpoint-diagram-scope">
              <FormSelect
                id="endpoint-diagram-scope"
                value={diagramScope}
                onChange={(_, v) => {
                  setDiagramScope(v);
                  invalidateDiagram();
                }}
              >
                <FormSelectOption value="all" label="固定世代の全ホスト" />
                <FormSelectOption value="selected" label="ホストを選択" />
              </FormSelect>
            </FormGroup>
            {diagramScope === "selected" && (
              <>
                <FormGroup
                  label="描画ホスト（複数選択）"
                  fieldId="endpoint-diagram-hosts"
                >
                  <select
                    id="endpoint-diagram-hosts"
                    multiple
                    size={6}
                    style={{ width: "100%" }}
                    value={diagramHosts}
                    onChange={(e) => {
                      setDiagramHosts(
                        Array.from(
                          e.currentTarget.selectedOptions,
                          (o) => o.value,
                        ),
                      );
                      invalidateDiagram();
                    }}
                  >
                    {(
                      diagram?.available_hosts || Object.keys(catalog.hosts)
                    ).map((host: string) => (
                      <option key={host} value={host}>
                        {host}
                      </option>
                    ))}
                  </select>
                </FormGroup>
                <Checkbox
                  id="endpoint-diagram-neighbors"
                  label="直接接続する隣接機器を 1 段追加"
                  isChecked={diagramNeighbors}
                  onChange={(_, value) => {
                    setDiagramNeighbors(value);
                    invalidateDiagram();
                  }}
                />
              </>
            )}
            <Button
              variant="secondary"
              isDisabled={
                busy || (diagramScope === "selected" && !diagramHosts.length)
              }
              onClick={() => void loadDiagram()}
            >
              Lab 構成図を表示
            </Button>
            {diagram?.message && (
              <Alert isInline variant="info" title={diagram.message} />
            )}
            {diagram?.model && (
              <>
                <p>
                  表示: {diagram.node_count} / {diagram.total_nodes} 台・
                  {diagram.link_count} / {diagram.total_links} 結線。範囲外:{" "}
                  {diagram.omitted_nodes} 台・{diagram.omitted_links} 結線。
                </p>
                <TopologyCanvas model={diagram.model} onHost={setDiagramHost} />
              </>
            )}
            {diagramHost && (
              <section aria-label="構成図の選択機器">
                <p>選択機器: {diagramHost}</p>
                {catalog.hosts[diagramHost] ? (
                  <>
                    <Button onClick={() => choose(0, diagramHost)}>
                      接続先 Leaf 1 に選択
                    </Button>
                    <Button onClick={() => choose(2, diagramHost)}>
                      接続先 Leaf 2 に選択
                    </Button>
                    <p>
                      下のポート一覧で物理ポートを選び、vPC・VLAN
                      の候補を確認してください。
                    </p>
                  </>
                ) : (
                  <p>
                    追加サーバー／クラスタの定義は下の CSV と Image profile
                    で編集できます。
                  </p>
                )}
              </section>
            )}
            {diagram && (
              <p>
                表示ソースデータ: labs/{catalog.lab_id}/generations/
                {catalog.generation_id}
                /generated/topology.clab.yaml、links_confirmed.csv
              </p>
            )}
          </section>
          <Alert
            isInline
            variant="info"
            title="接続候補の確認・CSV 検証・新しい追加世代の生成に対応しています。生成結果から実行サーバーへ転送できます。起動前確認後に、管理者による起動または手動起動を選べます。"
          />
          <p>
            Linux の既定 Image: {catalog.image_defaults?.linux} ／ kind の既定
            Image: {catalog.image_defaults?.["k8s-kind"]}
            （生成時の固定値。実行サーバー上の存在・互換性は未確認）
          </p>
          <p>
            Lab 共通の下書き: default / 読込済み revision: {draftRevision}
            。読込は画面の編集内容を置き換えます。
          </p>
          <Button
            variant="secondary"
            isDisabled={busy}
            onClick={() => void draft(false)}
          >
            保存済み下書きを読み込む
          </Button>
          <Button
            variant="secondary"
            isDisabled={busy}
            onClick={() => void draft(true)}
          >
            下書きを保存
          </Button>
          <Form>
            {[0, 2].map((i) => (
              <React.Fragment key={i}>
                <FormGroup
                  label={`Leaf ${i / 2 + 1}`}
                  fieldId={`endpoint-host-${i}`}
                >
                  <FormSelect
                    id={`endpoint-host-${i}`}
                    value={ports[i]}
                    isDisabled={busy}
                    onChange={(_, v) => choose(i, v)}
                  >
                    {options(Object.keys(catalog.hosts))}
                  </FormSelect>
                </FormGroup>
                <FormGroup
                  label={`Leaf ${i / 2 + 1} の物理ポート`}
                  fieldId={`endpoint-port-${i}`}
                >
                  <FormSelect
                    id={`endpoint-port-${i}`}
                    value={ports[i + 1]}
                    isDisabled={busy}
                    onChange={(_, v) => choose(i + 1, v)}
                  >
                    {options(
                      Object.keys(catalog.hosts[ports[i]]?.ports || {})
                        .filter((v) => v.startsWith("Ethernet"))
                        .sort((a, b) =>
                          a.localeCompare(b, undefined, { numeric: true }),
                        ),
                    )}
                  </FormSelect>
                  {catalog.hosts[ports[i]]?.errors?.map((e: string) => (
                    <p key={e}>{e}</p>
                  ))}
                  {ports[i + 1] && (
                    <details>
                      <summary>ポート設定の根拠</summary>
                      <pre style={{ whiteSpace: "pre-wrap" }}>
                        {catalog.hosts[ports[i]]?.ports[
                          ports[i + 1]
                        ]?.provenance?.join("\n")}
                      </pre>
                    </details>
                  )}
                </FormGroup>
              </React.Fragment>
            ))}
            <Button
              onClick={() => void candidates()}
              isDisabled={busy || ports.some((p) => !p)}
            >
              接続候補を確認
            </Button>
            {choices?.reasons.map((reason: string) => (
              <Alert key={reason} isInline variant="warning" title={reason} />
            ))}
            {choices && (
              <FormGroup label="VLAN" fieldId="endpoint-vlan">
                <FormSelect
                  id="endpoint-vlan"
                  value={vlan}
                  onChange={(_, v) => setVlan(v)}
                  isDisabled={busy}
                >
                  <FormSelectOption value="" label="選択してください" />
                  {choices.vlans.map((v: any) => (
                    <FormSelectOption
                      key={v.vlan}
                      value={String(v.vlan)}
                      label={`VLAN ${v.vlan}${v.selectable ? "" : " / " + v.reasons.join(" / ")}`}
                      isDisabled={!v.selectable}
                    />
                  ))}
                </FormSelect>
                {selected?.gateway && (
                  <p>
                    VRF: {selected.gateway.vrf} / L2VNI:{" "}
                    {selected.gateway.l2vni || "未設定"} / Gateway:{" "}
                    {[...selected.gateway.ipv4, ...selected.gateway.ipv6].join(
                      ", ",
                    )}
                  </p>
                )}
              </FormGroup>
            )}
            <FormGroup label="種類" fieldId="endpoint-kind">
              <FormSelect
                id="endpoint-kind"
                value={kind}
                onChange={(_, v) => { setKind(v); setRoutes(routeDraft()); }}
              >
                <FormSelectOption value="linux" label="Linux サーバー" />
                <FormSelectOption
                  value="kind"
                  label="Kubernetes（kind）member"
                />
              </FormSelect>
            </FormGroup>
            <FormGroup
              label={kind === "linux" ? "サーバー名" : "クラスタ名"}
              fieldId="endpoint-name"
            >
              <TextInput
                id="endpoint-name"
                value={name}
                onChange={(_, v) => setName(v)}
              />
            </FormGroup>
            <LabRoute linux={kind === "linux"} viaLab={viaLab} change={route} />
            {kind === "kind" && (
              <FormGroup label="member" fieldId="endpoint-member">
                <FormSelect
                  id="endpoint-member"
                  value={role}
                  onChange={(_, v) => setRole(v)}
                >
                  <FormSelectOption
                    value="control-plane"
                    label="control-plane"
                  />
                  <FormSelectOption
                    value="worker"
                    label={nextWorker(cluster, name)}
                  />
                </FormSelect>
                <p>
                  control-plane は 1 台、worker は 1 台以上です。worker
                  は追加ごとに自動採番し、別の Leaf ペア・ポートを選べます。
                </p>
              </FormGroup>
            )}
            <FormGroup
              label="起動 Image の指定方法"
              fieldId="endpoint-image-mode"
            >
              <FormSelect
                id="endpoint-image-mode"
                value={imageMode}
                onChange={(_, v) => setImageMode(v)}
              >
                <FormSelectOption value="inherit" label="全体設定を継承" />
                <FormSelectOption
                  value="override"
                  label="このサーバー・クラスタで個別指定"
                />
              </FormSelect>
            </FormGroup>
            <FormGroup
              label="起動 Image（TAG または digest）"
              fieldId="endpoint-image"
            >
              <TextInput
                id="endpoint-image"
                value={
                  imageMode === "inherit"
                    ? images?.topology?.kinds?.[
                        kind === "linux" ? "linux" : "k8s-kind"
                      ]?.image ||
                      catalog.image_defaults?.[
                        kind === "linux" ? "linux" : "k8s-kind"
                      ] ||
                      ""
                    : imageValue
                }
                readOnly={imageMode === "inherit"}
                onChange={(_, v) => setImageValue(v)}
              />
              <p>
                kind はクラスタ全体へ適用します。control-plane／worker ごとの
                Image 指定はしません。
              </p>
            </FormGroup>
            <FormGroup label="IPv4（CIDR）" fieldId="endpoint-ipv4">
              <TextInput
                id="endpoint-ipv4"
                value={ipv4}
                onChange={(_, v) => setIPv4(v)}
              />
            </FormGroup>
            <FormGroup label="IPv6（CIDR）" fieldId="endpoint-ipv6">
              <TextInput
                id="endpoint-ipv6"
                value={ipv6}
                onChange={(_, v) => setIPv6(v)}
              />
            </FormGroup>
            <StaticRoutes value={routes} update={setRoutes} ipv4={ipv4} ipv6={ipv6} />
            <Button
              variant="secondary"
              onClick={add}
              isDisabled={
                busy || !selected?.selectable || !name || (!ipv4 && !ipv6) || invalidRoutes(routes, ipv4, ipv6)
              }
            >
              追加定義へ追加
            </Button>
            <FormGroup
              label="Linux 追加定義（CSV）"
              fieldId="endpoint-linux-csv"
            >
              <TextArea
                id="endpoint-linux-csv"
                rows={6}
                value={linux}
                onChange={(_, v) => {
                  setLinux(v);
                  setResult(null);
                }}
              />
            </FormGroup>
            <FormGroup label="kind 追加定義（CSV）" fieldId="endpoint-kind-csv">
              <TextArea
                id="endpoint-kind-csv"
                rows={6}
                value={cluster}
                onChange={(_, v) => {
                  setCluster(v);
                  setResult(null);
                }}
              />
            </FormGroup>
            <details>
              <summary>追加 node の Image 指定</summary>
              <TextArea
                aria-label="追加 Image profile YAML"
                value={imageText}
                rows={6}
                onChange={(_, v) => {
                  setImageText(v);
                  setResult(null);
                }}
              />
              <p>YAML／JSON を編集できます。検証後にフォームへ反映します。</p>
              <Button
                variant="link"
                onClick={() => {
                  setImages({
                    topology: { ...(images?.topology || {}), nodes: {} },
                  });
                  setImageMode("inherit");
                  setResult(null);
                }}
              >
                個別指定をすべて解除
              </Button>
            </details>
            <Button
              onClick={() => void validate()}
              isDisabled={busy}
              isLoading={busy}
            >
              追加定義を検証
            </Button>
            <Button variant="link" onClick={() => setCli((v) => !v)}>
              同等の CLI
            </Button>
          </Form>
          {cli && (
            <>
              <p>
                同じ内容の CSV を CLI
                の実行場所へ配置してから実行してください。固定世代の候補確認と
                CSV 検証を行います。
              </p>
              <Button onClick={() => save("lab-image-profile.yaml", imageText)}>
                Image profile を保存
              </Button>
              <CliCode
                label="追加定義検証の CLI"
                code={`alred project lab-endpoints --project-dir ${shell(inventory.root)} --lab-id ${shell(catalog.lab_id)} --generation-id ${shell(catalog.generation_id)} --linux-csv clab_linux_server.csv --kind-cluster-csv clab_kind_cluster.csv --clab-lab-profile lab-image-profile.yaml`}
              />
            </>
          )}
          {generationJob && (
            <GenerationResult
              key={generationJob}
              id={generationJob}
              request={request}
              project={project}
              change={change}
              published={() =>
                setNotice(
                  "台帳の公開を反映しました。次の編集はページを開き直してください。",
                )
              }
            />
          )}
          {result && (
            <>
              <Estimate request={request} options={result.estimate_input} />
              <Alert
                isInline
                variant="success"
                title="固定 Config との整合性を確認しました。実 runtime／管理・Pod・Service network の競合は未検証です。"
              />
              {catalog.endpoint_intent && (
                <>
                  <Alert
                    isInline
                    variant="warning"
                    title="既存の追加定義を全置換します。CSV から省いたサーバー・クラスタは新世代に含まれません。旧世代と稼働 Lab は保持します。"
                  />
                  <Checkbox
                    id="replace-endpoints"
                    label="追加定義全体の置換と、省略した行の削除を確認しました"
                    isChecked={replaceEndpoints}
                    onChange={(_, v) => setReplaceEndpoints(v)}
                  />
                </>
              )}
              <FormGroup
                label="bundle の実行先 directory（任意）"
                fieldId="endpoint-execution-directory"
              >
                <TextInput
                  id="endpoint-execution-directory"
                  value={executionDirectory}
                  isDisabled={busy}
                  onChange={(_, value) => setExecutionDirectory(value)}
                  placeholder="/srv/containerlab/runs/lab-a"
                />
                <p>
                  kind
                  を含む一式の取得に必要です。実行サーバー上の絶対パスを指定してください。空欄でも世代を生成できます。directory
                  の作成・転送・起動は行いません。
                </p>
              </FormGroup>
              <Button
                onClick={() => void generate()}
                isDisabled={
                  busy || (!!catalog.endpoint_intent && !replaceEndpoints)
                }
              >
                新しい追加世代を生成
              </Button>
              <CliCode
                label="追加世代生成の CLI"
                code={`alred project lab-endpoints --project-dir ${shell(inventory.root)} --lab-id ${shell(catalog.lab_id)} --generation-id ${shell(catalog.generation_id)} --linux-csv clab_linux_server.csv --kind-cluster-csv clab_kind_cluster.csv --clab-lab-profile lab-image-profile.yaml --create-generation${catalog.endpoint_intent ? " --replace-endpoints" : ""}`}
              />
              <Button
                onClick={() =>
                  save(
                    "lab-image-profile.yaml",
                    JSON.stringify(result.image_profile, null, 2),
                  )
                }
              >
                Image profile をダウンロード
              </Button>
              <Button
                onClick={() => save("clab_linux_server.csv", result.csv.linux)}
              >
                Linux CSV をダウンロード
              </Button>
              <Button
                onClick={() => save("clab_kind_cluster.csv", result.csv.kind)}
              >
                kind CSV をダウンロード
              </Button>
            </>
          )}
        </>
      )}
    </section>
  );
}
