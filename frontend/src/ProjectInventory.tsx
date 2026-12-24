import React, { useEffect, useState } from "react";
import { DefinitionEditor } from "./DefinitionEditor";
import { SavedResults } from "./SavedResults";
import { InspectionMaintenance } from "./InspectionMaintenance";
import { DeviceDirectory } from "./DeviceDirectory";
import { ReferenceChanges } from "./ReferenceChanges";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Checkbox,
  Form,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextArea,
  TextInput,
  Title,
} from "@patternfly/react-core";

type Props = {
  projectId: string;
  scopeId: string;
  busy: boolean;
  get: (p: string) => Promise<any>;
  change: (p: string, b: object, r?: number) => Promise<any>;
  manage?: boolean;
  systemAdmin?: boolean;
  definitionRequest?: (path: string, body?: object, revision?: number) => Promise<any>;
  onExport?: () => void;
  exportRequest?: (path: string, body: object) => Promise<any>;
};
type Fabric = {
  id: string;
  name: string;
  infrastructure: string;
  members: string[];
};
type Correction = {
  base: string;
  original: string;
  hostname: string;
  ip: string;
  device_type: string;
  same_device: boolean;
  new_device_id?: string;
};
const MAX_FILE = 2 * 1024 * 1024;
function download(name: string, text: string) {
  const url = URL.createObjectURL(
    new Blob([text], { type: "text/plain;charset=utf-8" }),
  );
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
export function ProjectInventory({
  projectId,
  scopeId,
  busy,
  get,
  change,
  manage = true,
  systemAdmin = false,
  definitionRequest,
  onExport,
  exportRequest,
}: Props) {
  const [state, setState] = useState<any>(null),
    [error, setError] = useState(""),
    [notice, setNotice] = useState(""),
    [tick, setTick] = useState(0);
  const [hosts, setHosts] = useState(""),
    [format, setFormat] = useState("hosts-txt"),
    [mode, setMode] = useState("merge"),
    [defs, setDefs] = useState<Record<string, string>>({}),
    [files, setFiles] = useState<Record<string, string>>({});
  const [candidates, setCandidates] = useState<any[]>([]);
  const [plan, setPlan] = useState<any>(null),
    [reason, setReason] = useState(""),
    [password, setPassword] = useState("");
  const [action, setAction] = useState(""),
    [filter, setFilter] = useState(""),
    [page, setPage] = useState(0);
  const [simple, setSimple] = useState(false),
    [fabrics, setFabrics] = useState<Fabric[]>([]),
    [fid, setFid] = useState(""),
    [fname, setFname] = useState(""),
    [infra, setInfra] = useState(""),
    [members, setMembers] = useState<string[]>([]);
  const [previewPage, setPreviewPage] = useState(0);
  const [source, setSource] = useState(false),
    [cli, setCli] = useState(false);
  const [adoptMetadata, setAdoptMetadata] = useState(false);
  const [identityConfirmation, setIdentityConfirmation] = useState<any>(null);
  const [edit, setEdit] = useState<Correction | null>(null);
  const correction = plan?.host_correction;
  const [exceptions, setExceptions] = useState(false);
  const editable = manage && state?.can_manage && state.current &&
    !state.pending && state.backend !== "containerlab" && !state.drift?.length;
  useEffect(() => {
    if (action === "host-plan" || (correction && !action) ||
        (correction && action === "publish")) {
      document.getElementById(action ? "inventory-confirm" : "inventory-diff")
        ?.scrollIntoView({ block: "start" });
    }
  }, [action, correction, state]);
  useEffect(() => {
    let live = true;
    setAction("");
    setPassword("");
    setAdoptMetadata(false);
    setIdentityConfirmation(null);
    setState(null);
    setError("");
    if (projectId)
      get(
        `projects/${encodeURIComponent(projectId)}/inventory${scopeId ? `?scope_id=${encodeURIComponent(scopeId)}` : ""}`,
      )
        .then((d) => {
          if (live) setState(d);
        })
        .catch((e) => {
          if (live) setError(e.message);
        });
    return () => {
      live = false;
    };
  }, [projectId, scopeId, tick]);
  const resetPreview = () => {
    setPlan(null);
    setAction("");
    setPassword("");
    setNotice("");
  };
  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setError("");
    setNotice("");
    const payload: any = {
      revision:
        action === "publish" && plan ? plan.iam_revision : state.revision,
      reason,
      current_password: password,
    };
    if (action === "link-identity") {
      payload.confirmation = identityConfirmation.confirmation;
      payload.revision = identityConfirmation.revision;
      payload.adopt_cli_metadata = adoptMetadata;
    }
    if (action === "plan") {
      payload.hosts = hosts;
      payload.input_format = format;
      payload.inventory_mode = mode;
      payload.definitions = { ...defs };
      if (simple) {
        const infrastructure_detection: Record<string, any> = {},
          fabric_instances: Record<string, any> = {};
        fabrics.forEach((f) => {
          infrastructure_detection[f.infrastructure] = {
            display_name: f.infrastructure,
          };
          fabric_instances[f.id] = {
            display_name: f.name,
            infrastructure: f.infrastructure,
            fabric_type: "service",
            members: f.members,
          };
        });
        payload.definitions.fabrics = JSON.stringify({
          schema_version: 1,
          infrastructure_detection,
          fabric_detection: { service: {} },
          fabric_instances,
        });
      }
    }
    if (action === "publish") payload.plan_id = plan?.id || state.pending;
    if (action === "host-plan") Object.assign(payload, edit);
    try {
      const result = await change(
        `projects/${encodeURIComponent(projectId)}/${action}`,
        payload,
        payload.revision,
      );
      if (action === "plan" || action === "host-plan") {
        setPlan(result);
        setPreviewPage(0);
        setCandidates(result.rows);
        setNotice("構成案を保存しました。まだ台帳は公開していません。");
      } else {
        setPlan(null);
        setNotice(
          action === "initialize"
            ? "Project を初期化しました。台帳を入力できます。"
            : "処理が完了しました。現在の台帳を再取得します。",
        );
      }
      setAction("");
      setReason("");
      setTick((v) => v + 1);
    } catch (e) {
      setError(
        (e as Error).message +
          " 公開で結果が不明な場合は状態を更新し、公開途中なら同じ plan で再開してください。自動再送しません。",
      );
    } finally {
      setPassword("");
    }
  };
  const upload = async (kind: string, file?: File) => {
    if (!file) return;
    resetPreview();
    setError("");
    if (file.size > MAX_FILE) {
      setError("各ファイルは 2 MiB 以下にしてください。");
      return;
    }
    try {
      const text = new TextDecoder("utf-8", { fatal: true }).decode(
        await file.arrayBuffer(),
      );
      if (kind === "hosts") {
        setHosts(text);
        setCandidates([]);
        setFormat(/\.ya?ml$/i.test(file.name) ? "hosts-yaml" : "hosts-txt");
      } else setDefs((d) => ({ ...d, [kind]: text }));
      setFiles((f) => ({ ...f, [kind]: file.name }));
    } catch {
      setError("UTF-8 ファイルを選択してください。");
    }
  };
  const hostnames =
    format === "hosts-txt"
      ? [
          ...new Set(
            hosts
              .split("\n")
              .map((line) => line.split("#")[0].trim().split(/\s+/)[1])
              .filter(Boolean),
          ),
        ]
      : (candidates || []).map((r: any) => r.hostname);
  const shown = (state?.rows || []).filter((r: any) =>
    [r.hostname, r.ip, r.role, r.site, r.infrastructure, ...r.fabric_ids]
      .join(" ")
      .toLowerCase()
      .includes(filter.toLowerCase()),
  );
  return (
    <Card>
      <CardBody>
        <Title headingLevel="h1">
          {manage ? "Project の機器台帳・Fabric" : "機器一覧"}
        </Title>
        {!projectId && <p>ヘッダーで Project を選択してください。</p>}
        {error && <Alert isInline variant="danger" title={error} />}
        {projectId && !state && error && (
          <>
            <p>
              読み込みに失敗しました。更新版を起動して同じ Project
              を再取得できます。旧版のエラーが続く場合は、フッターの「alred
              情報」で実行版を確認してください。
            </p>
            <Button
              variant="secondary"
              isDisabled={busy}
              onClick={() => setTick((t) => t + 1)}
            >
              台帳の状態を更新
            </Button>
          </>
        )}
        {notice && <Alert isInline variant="success" title={notice} />}
        {state && (
          <>
            {onExport &&
              state.current &&
              !state.pending &&
              !state.identity_link && (
                <Button
                  variant="secondary"
                  isDisabled={busy}
                  onClick={onExport}
                >
                  機器台帳をダウンロード
                </Button>
              )}
            {!manage && state.identity_link && (
              <Alert
                isInline
                variant="warning"
                title="CLI Project の関連付け待ちです。IAM と管理 → 機器台帳で確認してください。"
              />
            )}
            <p>
              表示範囲: ヘッダーで選択した権限範囲 / 機器 {state.rows.length} 台
              / 公開版: {state.current || "未公開"}
            </p>
            <Button
              variant="secondary"
              isDisabled={busy}
              onClick={() => {
                setError("");
                setTick((t) => t + 1);
              }}
            >
              台帳の状態を更新
            </Button>
            {state.drift?.length > 0 && (
              <Alert
                isInline
                variant="warning"
                title="参照コピーの手編集を検出しました。表示は公開済みの不変台帳です。変更を確認して再取込するまで上書きしません。"
              />
            )}
            {state.pending && (
              <Alert
                isInline
                variant="warning"
                title="公開途中です。台帳の利用を保留しています。Project オーナーが同じ plan の公開を再開してください。"
              />
            )}
            {manage &&
              state.can_manage &&
              state.current &&
              !state.pending &&
              !state.identity_link &&
              !action && (
                <ReferenceChanges
                  projectId={projectId}
                  busy={busy}
                  get={get}
                  change={change}
                  onPublished={() => {
                    setPlan(null);
                    setTick((t) => t + 1);
                  }}
                  onPlan={(result) => {
                    setPlan(result);
                    setPreviewPage(0);
                    setNotice(
                      "ローカル変更の取込案を保存しました。下の構成案を確認して公開してください。",
                    );
                  }}
                />
              )}
            {manage && definitionRequest && (
              <section>
                <Button variant="secondary" aria-expanded={exceptions} onClick={() => setExceptions(!exceptions)}>
                  チェックルールの管理
                </Button>
                {exceptions && <SavedResults key={projectId+":"+scopeId} project={projectId} scope={scopeId} latest={false}
                  request={get} change={definitionRequest} exceptions />}
              </section>
            )}
            {manage && state.can_manage && state.current && !state.pending && !state.identity_link &&
              <InspectionMaintenance key={projectId + "/" + scopeId + "/" + state.current} project={projectId}
                generation={state.current} hosts={state.rows.map((row: any) => row.hostname)} get={get} change={definitionRequest || change}/>}
            {state.can_manage && !state.identity_link && (
              <>
                <Button variant="link" onClick={() => setSource(!source)}>
                  表示ソースデータ
                </Button>
                {source && (
                  <p style={{ overflowWrap: "anywhere" }}>
                    {state.root}/{state.source || "未公開"}
                    （公開済みの不変台帳）
                  </p>
                )}
              </>
            )}
            {!manage ? (
              <DeviceDirectory
                rows={state.rows}
                fabrics={state.fabrics}
                generation={state.current}
                project={projectId}
                scope={scopeId}
                get={get}
                change={exportRequest}
              />
            ) : (
              <>
                <FormGroup label="機器を検索" fieldId="inventory-filter">
                  <TextInput
                    id="inventory-filter"
                    value={filter}
                    onChange={(_, v) => {
                      setFilter(v);
                      setPage(0);
                    }}
                  />
                </FormGroup>
                <div
                  className="account-table-scroll"
                  role="region"
                  aria-label="公開済み機器台帳"
                  tabIndex={0}
                >
                  <table className="account-table iam-table">
                    <thead>
                      <tr>
                        <th>Hostname</th>
                        <th>管理 IP</th>
                        <th>接続方式</th>
                        <th>Role</th>
                        <th>Site</th>
                        <th>基盤</th>
                        <th>Fabric</th>
                        <th>機器 ID</th>
                        {editable && <th>操作</th>}
                      </tr>
                    </thead>
                    <tbody>
                      {shown.slice(page * 50, (page + 1) * 50).map((r: any) => (
                        <tr key={r.hostname}>
                          <th scope="row">{r.hostname}</th>
                          <td>{r.ip}</td>
                          <td>{r.device_type}</td>
                          <td>{r.role}</td>
                          <td>{r.site || "未分類"}</td>
                          <td>{r.infrastructure || "未分類"}</td>
                          <td>{r.fabric_ids.join(", ") || "未所属"}</td>
                          <td>
                            {Object.hasOwn(state.identity_issues ?? {}, r.hostname)
                              ? <>未確定<br />{state.identity_issues[r.hostname]}</>
                              : Object.hasOwn(state.device_ids ?? {}, r.hostname)
                                ? state.device_ids[r.hostname] : "確定済み"}
                          </td>
                          {editable && <td>
                            <Button variant="link" isDisabled={busy}
                              aria-label={r.hostname + " を編集"}
                              onClick={() => {
                                resetPreview();
                                setError("");
                                setReason("");
                                setEdit({base: state.current, original: r.hostname,
                                  hostname: r.hostname, ip: r.ip, device_type: r.device_type,
                                  same_device: false,
                                  new_device_id: state.device_ids && Object.hasOwn(state.identity_issues ?? {}, r.hostname)
                                    ? "" : undefined});
                                setAction("host-plan");
                              }}>編集</Button>
                          </td>}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <div className="account-toolbar">
                  <Button
                    variant="link"
                    isDisabled={page === 0}
                    onClick={() => setPage((p) => p - 1)}
                  >
                    前の 50 件
                  </Button>
                  <span>
                    {shown.length} 件中 {Math.min(page * 50, shown.length)}〜
                    {Math.min((page + 1) * 50, shown.length)}
                  </span>
                  <Button
                    variant="link"
                    isDisabled={(page + 1) * 50 >= shown.length}
                    onClick={() => setPage((p) => p + 1)}
                  >
                    次の 50 件
                  </Button>
                </div>
              </>
            )}
            {manage &&
              systemAdmin &&
              definitionRequest &&
              state.current &&
              !state.pending &&
              !state.identity_link && (
                <details className="definition-editor">
                  <summary>Device Group 設定（フォーム・YAML 編集）</summary>
                  <DefinitionEditor
                    projectId={projectId}
                    onlyKind="device_groups"
                    preferredFabric={
                      state.fabrics?.length === 1
                        ? state.fabrics[0].id
                        : undefined
                    }
                    request={definitionRequest}
                  />
                </details>
              )}
            {manage && state.can_manage && (
              <fieldset disabled={busy} className="account-action-boundary">
                {state.identity_link && (
                  <>
                    <Alert
                      isInline
                      variant="warning"
                      title="Web 登録と CLI Project の関連付けが必要です。確認が完了するまで機器台帳は表示しません。"
                    />
                    <p style={{ overflowWrap: "anywhere" }}>
                      登録先: {state.identity_link.root}
                    </p>
                    <table
                      className="account-table"
                      aria-label="Project 登録値の比較"
                      style={{ tableLayout: "fixed", overflowWrap: "anywhere" }}
                    >
                      <thead>
                        <tr>
                          <th>項目</th>
                          <th>Web 登録</th>
                          <th>CLI Project（採用する値）</th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr>
                          <th scope="row">名前</th>
                          <td>{state.identity_link.registered_name}</td>
                          <td>{state.identity_link.name}</td>
                        </tr>
                        <tr>
                          <th scope="row">環境</th>
                          <td>{state.identity_link.registered_environment}</td>
                          <td>{state.identity_link.environment}</td>
                        </tr>
                      </tbody>
                    </table>
                    {state.identity_link.registration_changes.length > 0 && (
                      <Alert
                        isInline
                        variant="warning"
                        title={
                          state.identity_can_update_registration
                            ? "登録名・環境に差があります。同じ Project か確認してください。訂正する場合は確認画面で CLI 側の値の採用を選択します。"
                            : "登録名・環境に差があります。訂正にはシステム管理者かつ Project オーナーの権限が必要です。"
                        }
                      />
                    )}

                    <p style={{ overflowWrap: "anywhere" }}>
                      Web 登録 ID: {state.identity_link.registry_id}
                    </p>
                    <p style={{ overflowWrap: "anywhere" }}>
                      CLI Project ID: {state.identity_link.metadata_id}
                    </p>
                    <p>CLI 公開版: {state.identity_link.current || "未公開"}</p>
                    <p>
                      同じ Project であることを確認してください。既存の IAM
                      権限を維持して、この CLI Project
                      の台帳を閲覧対象にします。CLI のデータと ID
                      は変更しません。
                    </p>
                    <Button
                      isDisabled={
                        state.identity_link.registration_changes.length > 0 &&
                        !state.identity_can_update_registration
                      }
                      onClick={() => {
                        setIdentityConfirmation({
                          ...state.identity_link,
                          revision: state.revision,
                        });
                        setAdoptMetadata(false);
                        setAction("link-identity");
                      }}
                    >
                      CLI Project を関連付ける
                    </Button>
                  </>
                )}
                {!state.initialized && (
                  <>
                    <p>
                      この領域を Project
                      として初期化します。既存ファイルがある場合は上書きせず停止します。
                    </p>
                    <Button onClick={() => setAction("initialize")}>
                      Project の台帳領域を初期化
                    </Button>
                  </>
                )}
                {state.initialized &&
                  !state.pending &&
                  !state.identity_link && (
                    <>
                      {state.needs_sync && (
                        <Alert
                          isInline
                          variant="info"
                          title="CLI で作成された Fabric の IAM 対応が未同期です。既存の同名 scope と権限を確認して同期してください。"
                        />
                      )}
                      <Button
                        variant="secondary"
                        onClick={() => setAction("sync")}
                      >
                        IAM 管理範囲を同期
                      </Button>
                      {!action && (
                        <>
                          <Title headingLevel="h2">台帳を取り込む</Title>
                          <p>
                            対象は Project
                            全体です。部分的な追加は「追加・更新」を選びます。公開だけでは機器へ接続しません。
                          </p>
                          <FormGroup
                            label="hosts ファイル"
                            fieldId="inventory-file"
                          >
                            <input
                              id="inventory-file"
                              type="file"
                              accept=".txt,.yaml,.yml"
                              onChange={(e) =>
                                upload("hosts", e.target.files?.[0])
                              }
                            />
                            {files.hosts && <p>{files.hosts}</p>}
                          </FormGroup>
                          <FormGroup
                            label="入力形式"
                            fieldId="inventory-format"
                          >
                            <FormSelect
                              id="inventory-format"
                              value={format}
                              onChange={(_, v) => {
                                setFormat(v);
                                resetPreview();
                              }}
                            >
                              <FormSelectOption
                                value="hosts-txt"
                                label="hosts.txt"
                              />
                              <FormSelectOption
                                value="hosts-yaml"
                                label="hosts.yaml"
                              />
                            </FormSelect>
                          </FormGroup>
                          {format === "hosts-txt" ? (
                            <FormGroup
                              label="hosts.txt を貼り付け"
                              fieldId="inventory-hosts"
                            >
                              <TextArea
                                id="inventory-hosts"
                                value={hosts}
                                onChange={(_, v) => {
                                  setHosts(v);
                                  resetPreview();
                                }}
                                rows={6}
                              />
                            </FormGroup>
                          ) : (
                            <p>
                              YAML
                              はファイルから取り込みます。解析結果は構成案で確認できます。
                            </p>
                          )}
                          <FormGroup label="取込方式" fieldId="inventory-mode">
                            <FormSelect
                              id="inventory-mode"
                              value={mode}
                              onChange={(_, v) => {
                                setMode(v);
                                resetPreview();
                              }}
                            >
                              <FormSelectOption
                                value="merge"
                                label="追加・更新（省略した機器・属性は維持）"
                              />
                              <FormSelectOption
                                value="replace"
                                label="全件置換（入力にない機器は台帳から除外）"
                              />
                            </FormSelect>
                          </FormGroup>
                          {mode === "replace" && (
                            <Alert
                              isInline
                              variant="warning"
                              title="Project 全体の置換です。Fabric の部分台帳をそのまま指定しないでください。"
                            />
                          )}
                          <Title headingLevel="h3">
                            分類・グループ・DCI 定義
                          </Title>
                          <p>
                            未指定の定義は公開済みのものを維持します。初回は
                            roles が組込み既定、sites／fabrics は空です。 DCI
                            を登録する場合は Project 共通の device-groups.yaml
                            と dci.yaml を同じ計画で指定してください。参加
                            Fabric・BGW・RS を検証し、機器の所有 Fabric
                            は維持します。
                          </p>
                          {(
                            [
                              "roles",
                              "sites",
                              "fabrics",
                              "device-groups",
                              "dci",
                            ] as const
                          ).map((kind) => (
                            <FormGroup
                              key={kind}
                              label={`${kind}.yaml`}
                              fieldId={`inventory-${kind}`}
                            >
                              <input
                                id={`inventory-${kind}`}
                                type="file"
                                accept=".yaml,.yml"
                                onChange={(e) =>
                                  upload(kind, e.target.files?.[0])
                                }
                              />
                              {files[kind] && (
                                <p>
                                  {files[kind]}{" "}
                                  <Button
                                    variant="link"
                                    onClick={() => {
                                      setDefs((d) => {
                                        const n = { ...d };
                                        delete n[kind];
                                        return n;
                                      });
                                      setFiles((f) => {
                                        const n = { ...f };
                                        delete n[kind];
                                        return n;
                                      });
                                      resetPreview();
                                    }}
                                  >
                                    指定を解除
                                  </Button>
                                </p>
                              )}
                            </FormGroup>
                          ))}
                          <Checkbox
                            id="inventory-simple"
                            label="選択機器から Fabric 定義を作成（初回向け・fabrics.yaml より優先）"
                            isChecked={simple}
                            onChange={(_, v) => {
                              setSimple(v);
                              resetPreview();
                            }}
                          />
                          {simple && (
                            <>
                              <p>
                                基盤・Fabric ID
                                は小文字の英数字・ハイフン・アンダースコアで指定します。複数
                                Fabric を追加できます。種別は
                                Service、対象は固定メンバーです。
                              </p>
                              {[
                                ["infra", "基盤 ID", infra, setInfra],
                                ["fid", "Fabric ID", fid, setFid],
                                ["fname", "Fabric 表示名", fname, setFname],
                              ].map(([id, label, value, set]: any) => (
                                <FormGroup
                                  key={id}
                                  label={label}
                                  fieldId={`simple-${id}`}
                                >
                                  <TextInput
                                    id={`simple-${id}`}
                                    value={value}
                                    onChange={(_: any, v: string) => set(v)}
                                  />
                                </FormGroup>
                              ))}
                              <div className="inventory-host-picker">
                                {hostnames.map((h: string) => (
                                  <Checkbox
                                    key={h}
                                    id={`member-${h}`}
                                    label={h}
                                    isChecked={members.includes(h)}
                                    onChange={(_, v) =>
                                      setMembers((m) =>
                                        v
                                          ? [...m, h]
                                          : m.filter((n) => n !== h),
                                      )
                                    }
                                  />
                                ))}
                              </div>
                              {!hostnames.length && (
                                <p>
                                  TXT を入力するか、YAML
                                  の構成案を一度作成して機器候補を取得してください。
                                </p>
                              )}
                              <Button
                                variant="secondary"
                                isDisabled={
                                  !fid ||
                                  !infra ||
                                  !fname ||
                                  !members.length ||
                                  fabrics.some((f) => f.id === fid)
                                }
                                onClick={() => {
                                  setFabrics((fs) => [
                                    ...fs,
                                    {
                                      id: fid,
                                      name: fname,
                                      infrastructure: infra,
                                      members,
                                    },
                                  ]);
                                  setMembers([]);
                                  setFid("");
                                  setFname("");
                                  resetPreview();
                                }}
                              >
                                Fabric 定義に追加
                              </Button>
                              {fabrics.map((f) => (
                                <p key={f.id}>
                                  {f.name} / {f.infrastructure} /{" "}
                                  {f.members.length} 台{" "}
                                  <Button
                                    variant="link"
                                    onClick={() => {
                                      setFabrics((fs) =>
                                        fs.filter((v) => v.id !== f.id),
                                      );
                                      resetPreview();
                                    }}
                                  >
                                    取り消す
                                  </Button>
                                </p>
                              ))}
                            </>
                          )}
                          <Button
                            isDisabled={!hosts || (simple && !fabrics.length)}
                            onClick={() => setAction("plan")}
                          >
                            構成案を作成
                          </Button>
                        </>
                      )}
                    </>
                  )}
                {plan && (
                  <>
                    <Title headingLevel="h2" id="inventory-diff">公開前の構成案</Title>
                    {correction && <Alert isInline variant="info" title="機器の訂正内容">
                      <p>ホスト名　{correction.before.hostname} → {correction.after.hostname}</p>
                      <p>管理 IP　{correction.before.ip} → {correction.after.ip}</p>
                      <p>接続方式　{correction.before.device_type} → {correction.after.device_type}</p>
                      <p>公開後の機器 ID　{correction.device_id ?? "未確定"}</p>
                      {correction.before.hostname !== correction.after.hostname &&
                        <p>下の差分では旧名の除外と新名の追加として表示されます。</p>}
                    </Alert>}
                    <p>
                      Project 全体: {plan.rows.length} 台 / Fabric:{" "}
                      {plan.fabrics.length} / plan: {plan.id}
                    </p>
                    {Object.entries(plan.changes).map(([label, hosts]: any) => (
                      <p key={label}>
                        {
                          (
                            {
                              added: "追加",
                              changed: "属性変更",
                              removed: "台帳から除外",
                              classification: "分類・所属変更",
                            } as any
                          )[label]
                        }
                        : {hosts.length} 台 {hosts.join(", ")}
                      </p>
                    ))}
                    {plan.warnings.map((w: string) => (
                      <Alert key={w} isInline variant="warning" title={w} />
                    ))}
                    {Object.entries(plan.device_registry?.unresolved ?? {}).length > 0 &&
                      <details><summary>機器 ID が未確定のホストと理由</summary>
                        <ul>{Object.entries(plan.device_registry.unresolved).map(([host, why]) =>
                          <li key={host}>{host}　{String(why)}</li>)}</ul>
                      </details>}
                    <div className="account-table-scroll">
                      <table className="account-table">
                        <thead>
                          <tr>
                            <th>Fabric</th>
                            <th>基盤</th>
                            <th>対象機器</th>
                          </tr>
                        </thead>
                        <tbody>
                          {plan.fabrics.map((f: any) => (
                            <tr key={f.id}>
                              <th>{f.name}</th>
                              <td>{f.infrastructure_name}</td>
                              <td>{f.members.join(", ")}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                    <Title headingLevel="h3">分類結果（公開前）</Title>
                    <div
                      className="account-table-scroll"
                      role="region"
                      aria-label="構成案の分類結果"
                      tabIndex={0}
                    >
                      <table className="account-table iam-table">
                        <thead>
                          <tr>
                            <th>Hostname</th>
                            <th>管理 IP</th>
                            <th>Role</th>
                            <th>Site</th>
                            <th>基盤</th>
                            <th>Fabric</th>
                            <th>分類根拠</th>
                          </tr>
                        </thead>
                        <tbody>
                          {plan.rows
                            .slice(previewPage * 50, (previewPage + 1) * 50)
                            .map((r: any) => (
                              <tr key={r.hostname}>
                                <th scope="row">{r.hostname}</th>
                                <td>{r.ip}</td>
                                <td>{r.role}</td>
                                <td>{r.site || "未分類"}</td>
                                <td>{r.infrastructure || "未分類"}</td>
                                <td>{r.fabric_ids.join(", ") || "未所属"}</td>
                                <td>
                                  {Object.entries(r.evidence)
                                    .map(
                                      ([k, v]) =>
                                        `${k}: ${({ "hostname-rule": "命名規則", explicit: "明示値", unclassified: "未分類", "fabric-members": "固定メンバー" } as any)[String(v)] || v}`,
                                    )
                                    .join(" / ")}
                                </td>
                              </tr>
                            ))}
                        </tbody>
                      </table>
                    </div>
                    <div className="account-toolbar">
                      <Button
                        variant="link"
                        isDisabled={previewPage === 0}
                        onClick={() => setPreviewPage((p) => p - 1)}
                      >
                        構成案の前の 50 件
                      </Button>
                      <span>
                        {Math.min(previewPage * 50, plan.rows.length)}〜
                        {Math.min((previewPage + 1) * 50, plan.rows.length)} /{" "}
                        {plan.rows.length} 台
                      </span>
                      <Button
                        variant="link"
                        isDisabled={(previewPage + 1) * 50 >= plan.rows.length}
                        onClick={() => setPreviewPage((p) => p + 1)}
                      >
                        構成案の次の 50 件
                      </Button>
                    </div>
                    <Button
                      variant="secondary"
                      onClick={() =>
                        download(
                          "project-plan.json",
                          JSON.stringify(plan, null, 2),
                        )
                      }
                    >
                      構成案をダウンロード
                    </Button>
                    <Button variant="link" onClick={() => setCli(!cli)}>
                      同等の CLI
                    </Button>
                    {cli && (
                      <pre
                        style={{
                          whiteSpace: "pre-wrap",
                          overflowWrap: "anywhere",
                        }}
                      >
                        {plan.cli}
                      </pre>
                    )}
                    <Button onClick={() => setAction("publish")}>
                      この構成案を公開
                    </Button>
                  </>
                )}
                {state.pending && (
                  <Button onClick={() => setAction("publish")}>
                    同じ plan の公開を再開
                  </Button>
                )}
                {action && (
                  <Form className="account-create" id="inventory-confirm" onSubmit={submit}>
                    <Title headingLevel="h2">操作内容の確認</Title>
                    <p>
                      対象: {state.name}（Project 全体） / 操作:{" "}
                      {
                        (
                          {
                            "link-identity": "CLI Project の関連付け",
                            initialize: "台帳領域の初期化",
                            plan: "構成案の作成",
                            "host-plan": "機器の編集・構成案の作成",
                            publish: "構成案の公開",
                            sync: "IAM 管理範囲の同期",
                          } as any
                        )[action]
                      }
                    </p>
                    {action === "host-plan" && edit && <>
                      <Title headingLevel="h3">{edit.original} を編集</Title>
                      <p>公開までは既存の台帳が使われます。接続情報の訂正後は SSH 接続先と関連定義を確認して再収集してください。</p>
                      <FormGroup label="ホスト名" fieldId="edit-hostname" isRequired>
                        <TextInput id="edit-hostname" isRequired aria-label="ホスト名" value={edit.hostname}
                          onChange={(_, hostname) => setEdit({...edit, hostname})} />
                      </FormGroup>
                      <FormGroup label="管理 IP" fieldId="edit-ip" isRequired>
                        <TextInput id="edit-ip" isRequired aria-label="管理 IP" value={edit.ip}
                          onChange={(_, ip) => setEdit({...edit, ip})} />
                      </FormGroup>
                      <FormGroup label="接続方式" fieldId="edit-platform">
                        <FormSelect id="edit-platform" aria-label="接続方式" value={edit.device_type}
                          onChange={(_, device_type) => setEdit({...edit, device_type})}>
                          {[...new Set<string>([...state.device_types, state.rows.find((r: any) => r.hostname === edit.original).device_type])]
                            .map(t => <FormSelectOption key={t} value={t} label={t}/>)}
                        </FormSelect>
                      </FormGroup>
                      {edit.new_device_id !== undefined && <>
                        <Alert isInline variant="warning" title={state.identity_issues[edit.original]}>
                          未使用の ID を入力してください。旧機器の履歴は引き継ぎません。Fabric の所属を直す場合は通常の台帳取込で定義を確認してください。
                        </Alert>
                        <FormGroup label="新しい機器 ID" fieldId="edit-device-id" isRequired>
                          <TextInput id="edit-device-id" aria-label="新しい機器 ID" isRequired maxLength={253}
                            placeholder="例 lab-project-leaf01" value={edit.new_device_id}
                            onChange={(_, new_device_id) => setEdit({...edit, new_device_id})} />
                        </FormGroup>
                      </>}
                      <Checkbox id="edit-same-device" label="機器交換ではなく、同じ機器の登録内容を訂正します"
                        isChecked={edit.same_device} onChange={(_, same_device) => setEdit({...edit, same_device})}/>
                      {error && <Alert isInline variant="danger" title={error} />}
                    </>}
                    {action === "link-identity" &&
                      identityConfirmation?.registration_changes.length > 0 && (
                        <Checkbox
                          id="identity-adopt-metadata"
                          isChecked={adoptMetadata}
                          onChange={(_, checked) => setAdoptMetadata(checked)}
                          label="同じ Project であることを確認し、Web 登録を CLI の名前・環境に合わせる"
                        />
                      )}
                    {(action === "publish" || action === "sync") && (
                      <Alert
                        isInline
                        variant="warning"
                        title="基盤・Fabric の IAM 管理範囲も同期します。同じ親の同名 scope がある場合は既存の権限を維持して対応付けます。"
                      />
                    )}
                    <FormGroup
                      label="変更理由"
                      fieldId="inventory-reason"
                      isRequired
                    >
                      <TextInput
                        id="inventory-reason"
                        aria-label="変更理由"
                        value={reason}
                        isRequired
                        onChange={(_, v) => setReason(v)}
                      />
                    </FormGroup>
                    <FormGroup
                      label="自分の現在のパスワード"
                      fieldId="inventory-password"
                      isRequired
                    >
                      <TextInput
                        id="inventory-password"
                        aria-label="自分の現在のパスワード"
                        type="password"
                        autoComplete="current-password"
                        value={password}
                        isRequired
                        onChange={(_, v) => setPassword(v)}
                      />
                    </FormGroup>
                    <Button
                      type="submit"
                      isDisabled={
                        (action === "host-plan" && !edit?.same_device) ||
                        action === "link-identity" &&
                        identityConfirmation?.registration_changes.length > 0 &&
                        !adoptMetadata
                      }
                    >
                      再認証して実行
                    </Button>
                    <Button
                      variant="link"
                      onClick={() => {
                        setAction("");
                        setPassword("");
                      }}
                    >
                      キャンセル
                    </Button>
                  </Form>
                )}
              </fieldset>
            )}
          </>
        )}
      </CardBody>
    </Card>
  );
}
