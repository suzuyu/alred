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
import { JobProgress } from "./JobProgress";
import { useJobState } from "./useJobState";
import { CliCode } from "./OfflineAnalysis";
import { LabTransfer } from "./LabTransfer";
import { downloadFile } from "./download";

type Request = (path: string, body?: object) => Promise<any>;

function Execution({
  id,
  request,
  completed,
  running,
  suspended,
}: {
  id: string;
  request: Request;
  completed: (v: any) => void;
  running: (v: boolean) => void;
  suspended: boolean;
}) {
  const { job, error } = useJobState(id, request, suspended);
  const [failure, setFailure] = useState("");
  useEffect(() => {
    let active = true;
    running(
      !job || ["queued", "running", "cancel_requested"].includes(job.state),
    );
    if (job?.state === "succeeded")
      request(`jobs/${id}/artifacts`)
        .then((v) => {
          if (active) completed(v);
        })
        .catch((e) => {
          if (active) setFailure(e.message);
        });
    return () => {
      active = false;
    };
  }, [id, job?.state]);
  return (
    <>
      {(error || failure) && (
        <Alert isInline variant="danger" title={error || failure} />
      )}
      {job && (
        <JobProgress
          job={job}
          label={
            (
              {
                queued: "Lab 生成待機中",
                running: "Lab 生成中",
                cancel_requested: "中断要求中",
                succeeded: "Lab 生成完了",
                failed: "Lab 生成失敗",
                cancelled: "Lab 生成中断",
              } as Record<string, string>
            )[job.state] || job.state
          }
        />
      )}
      {job?.error && <Alert isInline variant="warning" title={job.error} />}
      {job && ["queued", "running"].includes(job.state) && (
        <Button
          variant="secondary"
          onClick={() =>
            request(`jobs/${id}/cancel`, {
              reason: "利用者による Lab 生成の中断",
            }).catch((e) => setFailure(e.message))
          }
        >
          生成を中断
        </Button>
      )}
    </>
  );
}

export function LabProjectPlan({
  project,
  request,
  change,
  openProjects,
  openImports,
}: {
  project: string;
  request: Request;
  change: (path: string, body: any, revision: number) => Promise<any>;
  openProjects: () => void;
  openImports: () => void;
}) {
  const [inventory, setInventory] = useState<any>(null),
    [imports, setImports] = useState<any[]>([]);
  const [source, setSource] = useState(""),
    [selected, setSelected] = useState<any>(null);
  const [ack, setAck] = useState(false),
    [lab, setLab] = useState("lab-a"),
    [subnet, setSubnet] = useState("192.0.2.0/24");
  const [templates, setTemplates] = useState<any>(null);
  const [templateChoice, setTemplateChoice] = useState("");
  const [templateOrigin, setTemplateOrigin] = useState<any>(null);
  const [parametersYaml, setParametersYaml] = useState("");
  const [previousParameters, setPreviousParameters] = useState("");
  const [kindImage, setKindImage] = useState("kindest/node:v1.34.3");
  const [image, setImage] = useState(""),
    [fabric, setFabric] = useState("lab-service"),
    [infra, setInfra] = useState("lab");
  const [fabricsYaml, setFabricsYaml] = useState(""),
    [password, setPassword] = useState(""),
    [reason, setReason] = useState("");
  const [error, setError] = useState(""),
    [message, setMessage] = useState(""),
    [busy, setBusy] = useState(false),
    [running, setRunning] = useState(false);
  const [job, setJob] = useState(""),
    [result, setResult] = useState<any>(null),
    [cliOpen, setCliOpen] = useState(false),
    [planCli, setPlanCli] = useState("");
  const base = `projects/${project}`;
  async function load() {
    const [state, list] = await Promise.all([
      request(`${base}/inventory`),
      request(
        `jobs?project_id=${encodeURIComponent(project)}&kind=evidence-import`,
      ),
    ]);
    setInventory(state);
    setImports(
      list.items.filter((j: any) => j.state === "succeeded" && !j.data_expired),
    );
    if (state.lab) setLab(state.lab.lab_id);
  }
  useEffect(() => {
    let active = true;
    if (project)
      Promise.all([
        request(`${base}/inventory`),
        request(
          `jobs?project_id=${encodeURIComponent(project)}&kind=evidence-import`,
        ),
      ])
        .then(([state, list]) => {
          if (active) {
            setInventory(state);
            setImports(
              list.items.filter(
                (j: any) => j.state === "succeeded" && !j.data_expired,
              ),
            );
            if (state.lab) setLab(state.lab.lab_id);
          }
        })
        .catch((e) => {
          if (active) setError(e.message);
        });
    return () => {
      active = false;
    };
  }, [project]);
  function invalidate() {
    setResult(null);
    setJob("");
    setCliOpen(false);
    setPlanCli("");
    setMessage("");
  }
  async function sourceDetails() {
    setBusy(true);
    setError("");
    invalidate();
    try {
      const v = await request(
        `${base}/lab-package?` +
          new URLSearchParams({
            package_job: source,
            acknowledge_sensitive_config: String(ack),
          }),
      );
      setSelected(v);
    } catch (e) {
      setSelected(null);
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function generate(preview = false) {
    setBusy(true);
    setError("");
    if (preview) setPlanCli("");
    else invalidate();
    try {
      const selection =
        selected ||
        (await request(
          `${base}/lab-package?` +
            new URLSearchParams({
              package_job: source,
              acknowledge_sensitive_config: String(ack),
            }),
        ));
      setSelected(selection);
      const value = await request(
        `${base}/${preview ? "lab-plan-cli" : "lab-plan-jobs"}`,
        {
          revision: inventory.revision,
          package_job: source,
          lab_id: lab,
          server_id: "local",
          route_id: "direct",
          request_key: crypto.randomUUID().replaceAll("-", ""),
          acknowledge_sensitive_config: ack,
          template_id: templateOrigin?.id || null,
          template_revision: templateOrigin?.revision || null,
          lab_parameters:
            parametersYaml ||
            JSON.stringify({
              api_version: "alred/v1",
              kind: "LabTransformParameters",
              metadata: { name: "web-lab" },
              spec: { management: { ipv4_subnet: subnet } },
            }),
          clab_lab_profile: JSON.stringify({
            topology: {
              kinds: {
                cisco_n9kv: { image },
                "k8s-kind": { image: kindImage },
              },
            },
          }),
          fabrics:
            fabricsYaml ||
            JSON.stringify({
              schema_version: 1,
              infrastructure_detection: { [infra]: {} },
              fabric_detection: { service: {} },
              fabric_instances: {
                [fabric]: {
                  infrastructure: infra,
                  fabric_type: "service",
                  members: selection.hostnames,
                },
              },
            }),
        },
      );
      if (preview) setPlanCli(value.cli);
      else {
        setJob(value.id);
        setRunning(true);
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function manage(action: "initialize" | "publish") {
    setBusy(true);
    setError("");
    try {
      await change(
        `${base}/${action}`,
        {
          revision: inventory.revision,
          current_password: password,
          reason,
          ...(action === "initialize"
            ? { backend: "containerlab" }
            : { plan_id: result.data.plan_id }),
        },
        inventory.revision,
      );
      await load();
      setMessage(
        action === "initialize"
          ? "Containerlab Project を初期化しました。"
          : "Lab の台帳を公開しました。Containerlab は起動していません。",
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPassword("");
      setBusy(false);
    }
  }
  const locked = busy || running;
  const text = (
    id: string,
    label: string,
    value: string,
    set: (v: string) => void,
  ) => (
    <FormGroup label={label} fieldId={`lab-${id}`}>
      <TextInput
        id={`lab-${id}`}
        value={value}
        isDisabled={locked}
        onChange={(_, v) => {
          invalidate();
          set(v);
        }}
      />
    </FormGroup>
  );
  const confirmation = (
    <>
      <FormGroup label="現在のパスワード" fieldId="lab-confirm-password">
        <TextInput
          id="lab-confirm-password"
          type="password"
          autoComplete="current-password"
          value={password}
          isDisabled={locked}
          onChange={(_, v) => setPassword(v)}
        />
      </FormGroup>
      <FormGroup label="変更理由" fieldId="lab-confirm-reason">
        <TextInput
          id="lab-confirm-reason"
          value={reason}
          isDisabled={locked}
          onChange={(_, v) => setReason(v)}
        />
      </FormGroup>
    </>
  );
  return (
    <section>
      <Title headingLevel="h1">Containerlab：入力・生成</Title>
      <p>
        Evidence Package から Lab
        Config・構成・台帳の計画を作成します。差分を確認して公開し、起動は別操作とします。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {message && <Alert isInline variant="success" title={message} />}
      {!project && (
        <>
          <p>
            Lab 用の Project を選択してください。未作成の場合は Project
            管理で環境 lab の空の領域を作成します。
          </p>
          <Button onClick={openProjects}>Project 管理を開く</Button>
        </>
      )}
      {inventory && !inventory.can_manage && (
        <Alert
          isInline
          variant="warning"
          title="Lab Project 全体のオーナー権限が必要です。"
        />
      )}
      {inventory?.can_manage && !inventory.initialized && (
        <Form onSubmit={(e) => e.preventDefault()}>
          <p>
            選択した空の Project を Containerlab 用に初期化します。環境は lab
            が必要です。既存の通常 Project は変換しません。
          </p>
          {confirmation}
          <Button
            isDisabled={
              locked ||
              !password ||
              !reason.trim() ||
              inventory.environment !== "lab"
            }
            onClick={() => manage("initialize")}
          >
            Containerlab Project として初期化
          </Button>
        </Form>
      )}
      {inventory?.initialized &&
        inventory.can_manage &&
        inventory.backend !== "containerlab" && (
          <>
            <Alert
              isInline
              variant="warning"
              title="この Project は通常の台帳です。新しい空の Lab Project を作成してください。"
            />
            <Button onClick={openProjects}>Project 管理を開く</Button>
          </>
        )}
      {inventory?.backend === "containerlab" && inventory.can_manage && (
        <>
          <Alert
            isInline
            variant="info"
            title="生成・台帳公開、Linux／kind の追加世代、local／SSH への転送・稼働照会に対応しています。local／SSH の稼働先を照合し、binding を明示公開すると通常の機器操作を利用できます。Lab の起動は実行サーバーの端末で操作してください。kind 内部 node の稼働照合・機器操作は対象外です。"
          />
          <Form onSubmit={(e) => e.preventDefault()}>
            <Title headingLevel="h2">生成元と実行先</Title>
            <FormGroup
              label="import 済み Evidence Package"
              fieldId="lab-package"
            >
              <FormSelect
                id="lab-package"
                value={source}
                isDisabled={locked}
                onChange={(_, v) => {
                  invalidate();
                  setSource(v);
                  setSelected(null);
                }}
              >
                <FormSelectOption value="" label="選択してください" />
                {imports.map((j) => (
                  <FormSelectOption
                    key={j.id}
                    value={j.id}
                    label={`${j.id} / ${j.updated_at || j.created_at || "取得済み"}`}
                  />
                ))}
              </FormSelect>
            </FormGroup>
            <Button variant="link" isDisabled={locked} onClick={openImports}>
              Evidence Package をアップロード・インポート
            </Button>
            <Checkbox
              id="lab-sensitive"
              label="機密 Config を含む Package の利用を確認した"
              isDisabled={locked}
              isChecked={ack}
              onChange={(_, v) => {
                invalidate();
                setAck(v);
                setSelected(null);
              }}
            />
            <Button
              variant="secondary"
              isDisabled={locked || !source}
              onClick={sourceDetails}
            >
              Package の機器を確認
            </Button>
            {selected && (
              <p>
                Package: {selected.package_id} ／ {selected.hostnames.length}{" "}
                台：{selected.hostnames.join(", ")}
              </p>
            )}
            <p>
              Containerlab
              実行サーバー：このサーバー（ローカル）／機器への経路：直接接続
            </p>
            {text("id", "Lab ID", lab, setLab)}
            <Title headingLevel="h2">Lab 変換設定</Title>
            <Button
              variant="secondary"
              isDisabled={locked}
              onClick={async () => {
                try {
                  const v = await request(`${base}/lab-templates`);
                  setTemplates(v);
                  setTemplateChoice(v.default_id || "");
                } catch (e: any) {
                  setError(e.message);
                }
              }}
            >
              利用可能な変換テンプレートを取得
            </Button>
            {templates && (
              <>
                <FormGroup
                  label="変換テンプレート"
                  fieldId="lab-template-choice"
                >
                  <FormSelect
                    id="lab-template-choice"
                    value={templateChoice}
                    isDisabled={locked}
                    onChange={(_, v) => setTemplateChoice(v)}
                  >
                    <FormSelectOption value="" label="選択してください" />
                    {templates.items.map((v: any) => (
                      <FormSelectOption
                        key={v.id}
                        value={v.id}
                        label={`${v.id} / revision ${v.revision}${v.id === templates.default_id ? "（既定）" : ""}`}
                      />
                    ))}
                  </FormSelect>
                </FormGroup>
                {!templates.items.length && (
                  <p>
                    この Project
                    で利用可能なローカル実行サーバーのテンプレートはありません。下で個別設定を入力できます。
                  </p>
                )}
                <Button
                  isDisabled={locked || !templateChoice}
                  onClick={() => {
                    const v = templates.items.find(
                      (v: any) => v.id === templateChoice,
                    );
                    if (v) {
                      invalidate();
                      setPreviousParameters(
                        parametersYaml ||
                          JSON.stringify(
                            { spec: { management: { ipv4_subnet: subnet } } },
                            null,
                            2,
                          ),
                      );
                      setParametersYaml(v.document);
                      setTemplateOrigin(v);
                    }
                  }}
                >
                  テンプレートを下書きへ適用
                </Button>
              </>
            )}
            {previousParameters && (
              <details>
                <summary>適用前の変換設定を確認</summary>
                <pre
                  style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                >
                  {previousParameters}
                </pre>
              </details>
            )}
            {templateOrigin && (
              <p>
                適用元: local / {templateOrigin.id} / revision{" "}
                {templateOrigin.revision}。下書きへのコピーです。既存 Lab
                へは未適用です。
              </p>
            )}
            {!parametersYaml &&
              text("subnet", "Lab 管理 IPv4 subnet", subnet, setSubnet)}
            <FormGroup
              label="Lab 変換設定 YAML（空欄は簡易入力）"
              fieldId="lab-parameters-yaml"
            >
              <TextArea
                id="lab-parameters-yaml"
                rows={10}
                value={parametersYaml}
                isDisabled={locked}
                onChange={(_, v) => {
                  invalidate();
                  setParametersYaml(v);
                  if (!v) setTemplateOrigin(null);
                }}
              />
            </FormGroup>
            <p>
              YAML を指定した場合はその管理 subnet と変換設定を使います。Image
              は下の独立した設定を使います。
            </p>
            {text("image", "NX-OS Image（repository:tag）", image, setImage)}
            {text(
              "kind-image",
              "Kubernetes / kind Image（repository:tag または digest）",
              kindImage,
              setKindImage,
            )}
            <Title headingLevel="h2">Lab の Fabric 所属</Title>
            <p>
              簡易入力では Package の全機器を 1 つの Fabric に配置します。複数
              Fabric は詳細定義を指定してください。管理 IP
              は生成時に割り当て、更新時は既存の割当を維持します。
            </p>
            {text("infra", "Lab 基盤 ID", infra, setInfra)}
            {text("fabric", "Lab Fabric ID", fabric, setFabric)}
            <details>
              <summary>複数 Fabric・詳細定義（fabrics.yaml）</summary>
              <FormGroup
                label="Lab Fabric 定義 YAML（空欄は簡易入力を使用）"
                fieldId="lab-fabrics-yaml"
              >
                <TextArea
                  id="lab-fabrics-yaml"
                  rows={10}
                  value={fabricsYaml}
                  isDisabled={locked}
                  onChange={(_, v) => {
                    invalidate();
                    setFabricsYaml(v);
                  }}
                />
              </FormGroup>
            </details>
            <Button
              isLoading={busy}
              isDisabled={
                locked ||
                !selected ||
                !lab ||
                !subnet ||
                !image ||
                !kindImage ||
                (!fabricsYaml && (!infra || !fabric))
              }
              onClick={() => generate()}
            >
              Lab の生成計画を作成
            </Button>
            <Button
              variant="link"
              isDisabled={
                locked ||
                !source ||
                !lab ||
                !subnet ||
                !image ||
                !kindImage ||
                (!fabricsYaml && (!infra || !fabric))
              }
              onClick={() => generate(true)}
            >
              同等の CLI
            </Button>
            {planCli && (
              <>
                <p>
                  サーバー上で実行するコマンドです。専用の入力ディレクトリを作成し、生成計画まで実行します。台帳公開・起動は実行しません。
                </p>
                <CliCode code={planCli} label="Lab 生成計画の CLI" />
              </>
            )}
          </Form>
          {job && (
            <Execution
              id={job}
              request={request}
              completed={setResult}
              running={setRunning}
              suspended={busy}
            />
          )}
          {result && (
            <section>
              <Title headingLevel="h2">生成結果・変更差分</Title>
              <p>
                計画 ID: {result.data.plan_id} ／生成世代:{" "}
                {result.data.generation_id}。台帳公開と runtime
                の稼働状態は別です。
              </p>
              {result.files
                .filter((f: any) => f.path === "lab-runtime.tar.gz")
                .map((f: any) => (
                  <Button
                    key={f.id}
                    variant="secondary"
                    onClick={() =>
                      downloadFile(
                        request,
                        `jobs/${job}/artifacts/${f.id}`,
                      ).catch((e) => setError(e.message))
                    }
                  >
                    topology・startup Config 一式を取得（tar.gz）
                  </Button>
                ))}
              <p>
                実行 bundle の取得だけでは転送・起動しません。起動先の
                Image・資源・既存 Lab への影響は別途確認が必要です。
              </p>
              <LabTransfer
                project={project}
                lab={result.data.lab_id}
                generation={result.data.generation_id}
                request={request}
              />
              {result.data.warnings.map((w: string) => (
                <Alert key={w} isInline variant="warning" title={w} />
              ))}
              <div style={{ overflowX: "auto" }}>
                <table
                  className="pf-v6-c-table pf-m-compact"
                  aria-label="Lab 生成機器一覧"
                >
                  <thead>
                    <tr>
                      <th>機器</th>
                      <th>Lab 管理 IP</th>
                      <th>Fabric</th>
                    </tr>
                  </thead>
                  <tbody>
                    {result.data.rows.map((r: any) => (
                      <tr key={r.hostname}>
                        <td>{r.hostname}</td>
                        <td>{r.ip}</td>
                        <td>{r.fabric_ids.join(", ")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p>
                結線：追加 {result.data.diff.links.added.length} ／削除{" "}
                {result.data.diff.links.removed.length} ／変更なし{" "}
                {result.data.diff.links.unchanged}
              </p>
              {result.data.diff.configs.map((c: any) => (
                <details key={c.hostname}>
                  <summary>
                    {c.hostname}: {c.status}
                    {c.raw_changed ? "（原文変更あり）" : ""}
                  </summary>
                  {c.truncated && (
                    <Alert
                      isInline
                      variant="warning"
                      title="差分の表示上限を超えています。表示できた範囲だけで変更なしと判断しないでください。"
                    />
                  )}
                  <pre
                    style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                  >
                    {c.diff || "表示用に秘密値を除去した差分はありません。"}
                  </pre>
                </details>
              ))}
              <Button variant="link" onClick={() => setCliOpen(!cliOpen)}>
                差分確認・公開の CLI
              </Button>
              {cliOpen && (
                <CliCode
                  code={result.cli}
                  label="Lab 計画の差分確認・台帳公開"
                />
              )}
              <Form onSubmit={(e) => e.preventDefault()}>
                {confirmation}
                <Button
                  isDisabled={
                    locked ||
                    !password ||
                    !reason.trim() ||
                    inventory.current === result.data.plan_id
                  }
                  onClick={() => manage("publish")}
                >
                  確認した Lab 台帳を公開
                </Button>
              </Form>
            </section>
          )}
        </>
      )}
    </section>
  );
}
