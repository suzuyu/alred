import { PackageCopy } from "./VirtualLabs";
import { Estimate } from "./LabSizing";
import {
  LabTargets,
  type LabDiagram,
  acquisitionSpan,
  minuteMs,
} from "./LabTargets";
import { labJob } from "./LabNavigation";
import { SupportCreate } from "./SupportPackages";
import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Checkbox,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { InventoryExport } from "./InventoryExport";
import { InlineJob, CliCode } from "./OfflineAnalysis";
import { downloadFile } from "./download";
type Request = (path: string, body?: object) => Promise<any>;
export function DataDownloads(props: {
  projectId: string;
  scopeId: string;
  busy: boolean;
  request: Request;
}) {
  const [kind, setKind] = useState("inventory");
  return (
    <>
      <Card>
        <CardBody>
          <FormGroup label="ダウンロードするデータ" fieldId="download-kind">
            <FormSelect
              id="download-kind"
              value={kind}
              onChange={(_, v) => setKind(v)}
            >
              <FormSelectOption value="inventory" label="機器台帳（hosts）" />
              <FormSelectOption value="evidence" label="Evidence Package" />
              <FormSelectOption value="support" label="Support Bundle" />
            </FormSelect>
          </FormGroup>
        </CardBody>
      </Card>
      {kind === "inventory" ? (
        <InventoryExport {...props} />
      ) : kind === "support" ? (
        <SupportCreate
          project={props.projectId}
          scope={props.scopeId}
          request={props.request}
        />
      ) : (
        <EvidenceCreate
          project={props.projectId}
          scope={props.scopeId}
          request={props.request}
        />
      )}
    </>
  );
}
function labInventoryNotice(inventory: {
  initialized: boolean;
  current: string | null;
  identity_link?: unknown;
  reference_only?: boolean;
  pending: string | boolean | null;
  backend?: string;
  rows: unknown[];
}) {
  if (inventory.current && inventory.rows.length) return null;
  if (inventory.identity_link)
    return "Project の登録 ID が一致しません。管理者に登録の照合を依頼してください。";
  if (inventory.reference_only)
    return "参照専用の Project です。上の「参照専用 Project」から資料世代を選んでください。";
  if (!inventory.initialized)
    return "作成元の機器台帳が初期化されていません。";
  if (inventory.pending)
    return "機器台帳の公開処理が完了していません。公開後に台帳を再読み込みしてください。";
  if (!inventory.current)
    return inventory.backend === "containerlab"
      ? "このラボの機器台帳が未公開です。資料を取り込んである場合は、上の「取込済み Package」から生成を再開できます。"
      : "作成元の機器台帳が未公開です。台帳の公開状況を確認してください。";
  return "現在の範囲で閲覧できる機器がありません。「機器一覧」で基盤・機器範囲と閲覧権限を確認してください。";
}

export function EvidenceCreate({
  lab = false,
  project,
  scope,
  request,
}: {
  project: string;
  scope: string;
  lab?: boolean;
  request: Request;
}) {
  const [rows, setRows] = useState<any[]>([]),
    [selected, setSelected] = useState<string[]>([]),
    [root, setRoot] = useState("");
  const [sourceMode, setSourceMode] = useState("latest"),
    [sourceJob, setSourceJob] = useState("");
  const [sources, setSources] = useState<any[]>([]),
    [sourceCursor, setSourceCursor] = useState<number | null>(null);
  const [supplement, setSupplement] = useState(false);
  const [includeGroups, setGroupsIncluded] = useState(lab);
  const [includeDciBoundaries, setIncludeDciBoundaries] = useState(false);
  const sourceRequest = React.useRef(0);
  async function loadSources(before?: number) {
    const ticket = ++sourceRequest.current;
    try {
      const value = await request(
        `projects/${project}/saved-results?` +
          new URLSearchParams({
            scope_id: scope,
            input_source: "device",
            state: "succeeded",
            ...(before ? { before: String(before) } : {}),
          }),
      );
      if (ticket !== sourceRequest.current) return;
      setSources((old) => (before ? [...old, ...value.items] : value.items));
      setSourceCursor(value.next_before);
    } catch (e) {
      if (ticket === sourceRequest.current) setError((e as Error).message);
    }
  }
  const [profile, setProfile] = useState("digital-twin"),
    [mode, setMode] = useState("sanitized"),
    [ack, setAck] = useState(false),
    [cutoff, setCutoff] = useState("");
  const [preview, setPreview] = useState<any>(null),
    [job, setJob] = useState<any>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [inventoryLoading, setInventoryLoading] = useState(true);
  const [inventory, setInventory] = useState<any>(null);
  const [inventoryAttempt, retryInventory] = useState(0);
  const inventoryNotice = lab && inventory ? labInventoryNotice(inventory) : null;
  const [groups, setGroups] = useState<any[]>([]);
  const [groupError, setGroupError] = useState("");
  const [diagram, setDiagram] = useState<LabDiagram | null>(null);
  const [drawing, setDrawing] = useState(false);
  const [diagramError, setDiagramError] = useState("");
  const [refresh, redraw] = useState(0);
  const [listOnly, setListOnly] = useState(false);
  const roleCounts: Record<string, number> = Object.create(null);
  const selectedSites = new Set<string>();
  if (lab) {
    const active = new Set(selected);
    for (const row of rows) {
      if (!active.has(row.hostname)) continue;
      if (row.site && row.site !== "UNKNOWN") selectedSites.add(row.site);
      if (row.role) roleCounts[row.role] = (roleCounts[row.role] ?? 0) + 1;
    }
  }
  const unresolved = lab
    ? selected.filter((host) =>
        Object.hasOwn(inventory?.identity_issues ?? {}, host),
      )
    : [];
  const grouped = sourceMode === "site" || sourceMode === "fabric";
  const [assignments, assign] = useState(new Map<string, string>());
  const sourceGroups = new Map<string, { label: string; hosts: Set<string> }>();
  if (grouped) {
    const fabrics = new Map<string, string>(
      (inventory?.fabrics || []).map((f: any) => [f.id, f.name]),
    );
    for (const row of rows) {
      const keys =
        sourceMode === "site"
          ? [row.site && row.site !== "UNKNOWN" ? row.site : ""]
          : row.fabric_ids.filter((id: string) => fabrics.has(id));
      for (const id of keys.length ? keys : [""]) {
        const label = !id
          ? "未所属"
          : sourceMode === "site"
            ? id
            : fabrics.get(id) + " (" + id + ")";
        if (!sourceGroups.has(id))
          sourceGroups.set(id, { label, hosts: new Set() });
        sourceGroups.get(id)!.hosts.add(row.hostname);
      }
    }
  }
  const jobsByHost = new Map<string, string>();
  const conflicts = new Set<string>();
  for (const [key, group] of sourceGroups) {
    const job = assignments.get(key);
    if (!job) continue;
    const source = sources.find((item) => item.id === job);
    if (!source) continue;
    for (const name of source.hosts) {
      if (!group.hosts.has(name)) continue;
      if (jobsByHost.has(name) && jobsByHost.get(name) !== job)
        conflicts.add(name);
      jobsByHost.set(name, job);
    }
  }
  const byTime = sourceMode === "time";
  const validTime =
    !byTime ||
    (/(?:Z|[+-]\d{2}:?\d{2})$/i.test(cutoff) &&
      Number.isFinite(Date.parse(cutoff)));
  const tooMany = new Set(jobsByHost.values()).size > 32;
  const readySource = grouped
    ? jobsByHost.size > 0 && !conflicts.size && !tooMany
    : sourceMode === "result"
      ? !!sourceJob
      : validTime;
  const cannotPrepare =
    busy ||
    drawing ||
    !!unresolved.length ||
    !selected.length ||
    !readySource ||
    (grouped && !selected.some((n) => jobsByHost.has(n))) ||
    (mode === "verbatim" && !ack);
  const canDraw = !!(lab && inventory?.current && rows.length && readySource);
  const sourceCriteria = {
    scope_id: scope,
    source_job: sourceMode === "result" ? sourceJob || null : null,
    supplement_missing: sourceMode === "result" && supplement,
    at_or_before: byTime || sourceMode === "latest" ? cutoff || null : null,
  };
  const criteria = JSON.stringify({
    ...sourceCriteria,
    ...(grouped && { source_jobs: Object.fromEntries(jobsByHost) }),
    inventory_revision: inventory?.current,
  });
  useEffect(() => {
    let live = true;
    if (lab && project)
      request(
        `projects/${project}/device-groups?scope_id=${encodeURIComponent(scope)}`,
      )
        .then((v) => {
          if (live) {
            setGroups(v.items);
            setGroupError(v.warnings.join(" "));
          }
        })
        .catch((e) => {
          if (live) setGroupError(e.message);
        });
    return () => {
      live = false;
    };
  }, [lab, project, scope, inventoryAttempt]);
  useEffect(() => {
    let live = true;
    setDiagram(null);
    setDiagramError("");
    setDrawing(canDraw && !listOnly);
    if (!canDraw || listOnly) return;
    const timer = window.setTimeout(
      () => {
        request(`projects/${project}/lab-selection`, JSON.parse(criteria))
          .then((v) => {
            if (live) setDiagram(v);
          })
          .catch((e) => {
            if (live) setDiagramError(e.message + " 一覧で選択できます。");
          })
          .finally(() => {
            if (live) setDrawing(false);
          });
      },
      cutoff ? 400 : 0,
    );
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [criteria, project, canDraw, refresh, listOnly]);
  useEffect(() => {
    let active = true;
    setRows([]);
    setSelected([]);
    setInventory(null);
    setInventoryLoading(!!project);
    if (project)
      request(
        `projects/${project}/inventory?scope_id=${encodeURIComponent(scope)}`,
      )
        .then((v) => {
          if (active) {
            setInventory(v);
            setRows(v.rows);
            setSelected(v.rows.map((r: any) => r.hostname));
            setRoot(v.root);
          }
        })
        .catch((e) => {
          if (active) setError(e.message);
        })
        .finally(() => {
          if (active) setInventoryLoading(false);
        });
    return () => {
      active = false;
    };
  }, [project, scope, inventoryAttempt]);
  const revision = React.useRef(0);
  function changeSource() {
    reset();
    if (lab) {
      setSelected(rows.map((r) => r.hostname));
      setDiagram(null);
    }
  }
  function reset(keepAck = false) {
    revision.current++;
    if (!keepAck) setAck(false);
    setJob(null);
    setPreview(null);
    setError("");
  }
  async function prepare(withGroups = includeGroups) {
    setBusy(true);
    reset(true);
    const ticket = revision.current;
    try {
      const p = await request(`projects/${project}/evidence-create-preview`, {
        hostnames: selected,
        ...(lab && {
          include_lab_groups: withGroups,
          inventory_revision: inventory.current,
          diagram_records: diagram
            ? Object.fromEntries(
                selected.map((name) => [name, diagram.records[name]]),
              )
            : null,
        }),
        profile,
        config_content: mode,
        acknowledge_sensitive_config: ack,
        ...sourceCriteria,
        ...(grouped && {
          source_jobs: Object.fromEntries(
            selected
              .filter((name) => jobsByHost.has(name))
              .map((name) => [name, jobsByHost.get(name)]),
          ),
        }),
        include_dci_boundaries: includeDciBoundaries,
      });
      if (ticket === revision.current)
        setPreview({ ...p, request_key: crypto.randomUUID() });
    } catch (e) {
      if (ticket === revision.current) setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function execute() {
    const ticket = revision.current;
    setBusy(true);
    setError("");
    try {
      const value = await labJob(
        request,
        `projects/${project}/evidence-create-jobs`,
        {
          scope_id: scope,
          confirmation: preview.confirmation,
          request_key: preview.request_key,
        },
      );
      if (ticket !== revision.current) return;
      setJob(value);
      setPreview(null);
    } catch (e) {
      if (ticket === revision.current) setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const quote = (s: string) => "'" + s.replaceAll("'", "'\\''") + "'";
  const cli =
    (sourceMode === "latest" || byTime) &&
    readySource &&
    root &&
    selected.length &&
    !unresolved.length
      ? `cd ${quote(root)}\nalred evidence-package create --project-dir . --latest-saved --profile ${profile} --config-content ${mode} --target-hosts-match exact --target-hosts ${selected.map(quote).join(" ")}${cutoff ? " --at-or-before " + quote(cutoff) : ""}${mode === "verbatim" ? " --acknowledge-sensitive-config" : ""}${lab && includeGroups ? " --include-lab-groups" : ""}${includeDciBoundaries ? " --include-dci-boundaries" : ""} --keep-latest-packages 0`
      : "";
  return (
    <Card>
      <CardBody>
        <section aria-label="Evidence Package 作成">
          {lab ? (
            <>
              <Title headingLevel="h2">収集結果からラボ用の資料を作成</Title>
              <p>
                用途は「digital-twin：ラボ生成用」、Config
                は「秘密値を除去」です。機器への再接続はありません。Config
                は各機器に必須、LLDP は任意です。
              </p>
            </>
          ) : (
            <>
              <Title headingLevel="h1">Evidence Package</Title>
              <p>
                最新の保存済みデータ、または指定した機器収集の結果から作成します。新しい機器アクセスは行いません。Health
                レポート用 profile は接続準備中です。
              </p>
            </>
          )}
          {error && <Alert isInline variant="danger" title={error} />}
          {lab && inventoryLoading ? (
            <p role="status">作成元の機器台帳を読み込んでいます…</p>
          ) : lab && (!inventory || inventoryNotice) ? (
            <>
              {inventoryNotice && (
                <Alert isInline variant="info" title={inventoryNotice}>
                  画面上部の Project で収集元を選んでください。受取先は② で指定します。
                  「最新」は収集元の公開台帳にある機器ごとに保存資料を探します。
                </Alert>
              )}
              <Button
                variant="secondary"
                onClick={() => {
                  setError("");
                  retryInventory((n) => n + 1);
                }}
              >
                台帳を再読み込み
              </Button>
            </>
          ) : lab && job ? (
            <Button
              variant="secondary"
              onClick={() => {
                setJob(null);
                reset();
              }}
            >
              資料の選択に戻る
            </Button>
          ) : (
            <fieldset
              disabled={busy || inventoryLoading}
              style={{
                display: "grid",
                gap: 16,
                border: 0,
                padding: 0,
                minWidth: 0,
              }}
            >
              <FormGroup label="作成元データ" fieldId="evidence-source-mode">
                <FormSelect
                  id="evidence-source-mode"
                  value={sourceMode}
                  onChange={(_, v) => {
                    setSourceMode(v);
                    assign(new Map());
                    if (lab) setCutoff("");
                    setSourceJob("");
                    setSupplement(false);
                    changeSource();
                    if (v === "result" || v === "site" || v === "fabric")
                      void loadSources();
                  }}
                >
                  <FormSelectOption
                    value="latest"
                    label={
                      lab
                        ? "機器ごとの最新データ（既定）"
                        : "最新の保存済みデータ"
                    }
                  />
                  {lab && (
                    <FormSelectOption
                      value="time"
                      label="指定日時時点のデータ"
                    />
                  )}
                  <FormSelectOption
                    value="result"
                    label="指定した機器収集の結果"
                  />
                  {lab && (
                    <FormSelectOption
                      value="site"
                      label="Site 別に収集結果を指定"
                    />
                  )}
                  {lab && (
                    <FormSelectOption
                      value="fabric"
                      label="Fabric 別に収集結果を指定"
                    />
                  )}
                </FormSelect>
              </FormGroup>
              {grouped && (
                <div className="lab-source-groups">
                  <p>
                    機器を含む収集結果を選びます。未指定の機器や不足資料は補完しません。使わない機器は下の一覧で選択を外してください。
                  </p>
                  {Array.from(sourceGroups, ([id, group]) => (
                    <label key={id}>
                      {sourceMode === "site" ? "Site" : "Fabric"}　{group.label}
                      （{group.hosts.size} 台）
                      <select
                        value={assignments.get(id) || ""}
                        onChange={(e) => {
                          assign(new Map(assignments).set(id, e.target.value));
                          changeSource();
                        }}
                      >
                        <option value="">収集結果を選択してください</option>
                        {sources.map((item) => {
                          const matches = item.hosts.filter((h: string) =>
                            group.hosts.has(h),
                          ).length;
                          return (
                            matches > 0 && (
                              <option key={item.id} value={item.id}>
                                {item.completed_at} ／ {matches} 台一致 ／{" "}
                                {item.id}
                              </option>
                            )
                          );
                        })}
                      </select>
                    </label>
                  ))}
                  {sourceCursor && (
                    <Button
                      variant="link"
                      onClick={() => void loadSources(sourceCursor)}
                    >
                      以前の収集結果を読み込む
                    </Button>
                  )}
                  {tooMany && (
                    <Alert
                      isInline
                      variant="warning"
                      title="一度に指定できる収集結果は 32 件までです。"
                    />
                  )}
                  {!!conflicts.size && (
                    <Alert
                      isInline
                      variant="warning"
                      title="共有機器に異なる収集結果が指定されています。選び直してください。"
                    >
                      {[...conflicts].join("、")}
                    </Alert>
                  )}
                </div>
              )}
              {sourceMode === "result" && (
                <>
                  {lab && !sources.length && (
                    <p>
                      選べる収集結果がない場合は、収集元 Project
                      と機器範囲を確認するか「機器ごとの最新データ」を選びます。
                    </p>
                  )}
                  <FormGroup
                    label="使用する収集結果"
                    fieldId="evidence-source-job"
                  >
                    <FormSelect
                      id="evidence-source-job"
                      value={sourceJob}
                      onChange={(_, v) => {
                        setSourceJob(v);
                        changeSource();
                      }}
                    >
                      <FormSelectOption
                        value=""
                        label="収集結果を選択してください"
                      />
                      {sources.map((i) => (
                        <FormSelectOption
                          key={i.id}
                          value={i.id}
                          label={`${i.created_at} / ${i.purpose} / ${i.target_count} 台 / ${i.id}`}
                        />
                      ))}
                    </FormSelect>
                  </FormGroup>
                  {sourceCursor && (
                    <Button
                      variant="link"
                      onClick={() => void loadSources(sourceCursor)}
                    >
                      以前の収集結果を読み込む
                    </Button>
                  )}
                  <Checkbox
                    id="evidence-supplement"
                    label="不足する機器・成果物だけ、指定収集の完了時刻以前の最新で補完する"
                    isChecked={supplement}
                    onChange={(_, v) => {
                      setSupplement(v);
                      changeSource();
                    }}
                  />
                  <p>
                    指定した収集の
                    Config・ログは後日の最新へ差し替えません。補完した機器と取得時刻は作成前に確認できます。未登録・取得失敗の成果物は欠損として扱います。
                  </p>
                </>
              )}
              {!lab && (
                <>
                  <FormGroup
                    label="用途（--profile）"
                    fieldId="evidence-profile"
                  >
                    <FormSelect
                      id="evidence-profile"
                      value={profile}
                      onChange={(_, v) => {
                        setProfile(v);
                        reset();
                      }}
                    >
                      <FormSelectOption
                        value="digital-twin"
                        label="digital-twin：ラボ生成用"
                      />
                      <FormSelectOption
                        value="ai-analysis"
                        label="ai-analysis：解析用（仮名化）"
                      />
                    </FormSelect>
                  </FormGroup>
                  <FormGroup label="Config の機密区分" fieldId="evidence-mode">
                    <FormSelect
                      id="evidence-mode"
                      value={mode}
                      onChange={(_, v) => {
                        setMode(v);
                        setAck(false);
                        reset();
                      }}
                    >
                      <FormSelectOption
                        value="sanitized"
                        label="秘密値を除去"
                      />
                      <FormSelectOption
                        value="verbatim"
                        label="原文を含む（機密情報の取得権限が必要）"
                      />
                    </FormSelect>
                  </FormGroup>
                </>
              )}
              {mode === "verbatim" && (
                <Checkbox
                  id="evidence-ack"
                  label="認証情報を含み得る原文 Config の持ち出しを確認しました"
                  isChecked={ack}
                  onChange={(_, v) => {
                    setAck(v);
                    reset(true);
                  }}
                />
              )}
              {lab && sourceMode === "latest" && (
                <p>
                  別日に収集した Site
                  もまとめて表示します。機器ごとに最新の保存済み資料を使うため、取得時刻が異なる場合があります。
                </p>
              )}
              {(byTime || (!lab && sourceMode === "latest")) && (
                <FormGroup
                  label={
                    byTime
                      ? "取得日時の上限（必須・タイムゾーン付き ISO 8601）"
                      : "取得日時の上限（任意・タイムゾーン付き ISO 8601）"
                  }
                  fieldId="evidence-cutoff"
                >
                  <TextInput
                    id="evidence-cutoff"
                    value={cutoff}
                    onChange={(_, v) => {
                      setCutoff(v);
                      changeSource();
                    }}
                    placeholder="2026-09-26T12:00:00+09:00"
                  />
                </FormGroup>
              )}
              {byTime && cutoff && !validTime && (
                <p role="status">タイムゾーンを含む日時を入力してください。</p>
              )}
              {lab && (
                <Checkbox
                  id="lab-include-groups"
                  label="③ 生成条件に Site・ロール・Fabric を引き継ぐ"
                  description="既定でオンです。選択した機器の所属 ID と表示優先順位を Package に含め、受取先に開示します。開示しない場合はチェックを外してください。"
                  isChecked={includeGroups}
                  isDisabled={busy}
                  onChange={(_, v) => {
                    reset();
                    setGroupsIncluded(v);
                  }}
                />
              )}
              <Checkbox
                id="evidence-dci-boundaries"
                label="DCI の PE・閉域参照を含める"
                isChecked={includeDciBoundaries}
                onChange={(_, value) => {
                  setIncludeDciBoundaries(value);
                  reset();
                }}
              />
              {includeDciBoundaries && (
                <p>
                  全参加 BGW／RS が対象に含まれる DCI
                  だけを採用します。境界は公開台帳版の登録情報です。
                  匿名化時は事業者・閉域・PE
                  の名前も変換します。機器アクセスは行いません。
                </p>
              )}
              {unresolved.length > 0 && (
                <Alert
                  isInline
                  variant="warning"
                  title="機器 ID 未確定のため作成を保留します"
                >
                  {unresolved.join("、")}。台帳の機器 ID
                  を確認するか、選択から外してください。
                </Alert>
              )}
              {lab && groupError && (
                <Alert variant="warning" isInline title={groupError} />
              )}
              {lab && (
                <Estimate
                  request={request}
                  options={{
                    count: selected.length,
                    role_counts: roleCounts,
                    use_defaults: true,
                  }}
                  brief
                />
              )}
              {lab ? (
                <LabTargets
                  key={project + sourceMode + criteria}
                  selected={selected}
                  rows={rows}
                  groups={groups}
                  fabrics={inventory?.fabrics || []}
                  ids={inventory?.device_ids || {}}
                  change={(names) => {
                    setSelected(names);
                    reset();
                  }}
                  diagram={diagram}
                  loading={drawing}
                  locked={busy}
                  enabled={canDraw}
                  prompt={
                    byTime
                      ? "取得日時の上限を入力すると構成図を表示します。"
                      : grouped
                        ? "グループごとに収集結果を選ぶと構成図を表示します。"
                        : "収集結果を選ぶと構成図を表示します。"
                  }
                  listOnly={listOnly}
                  toggleDiagram={() => {
                    reset();
                    setListOnly(!listOnly);
                  }}
                  refresh={() => {
                    reset();
                    redraw((n) => n + 1);
                  }}
                  error={diagramError}
                />
              ) : (
                <fieldset>
                  <legend>対象機器</legend>
                  <Checkbox
                    id="evidence-all"
                    label="すべて選択"
                    isChecked={
                      rows.length > 0 && selected.length === rows.length
                    }
                    onChange={(_, v) => {
                      setSelected(v ? rows.map((r) => r.hostname) : []);
                      reset();
                    }}
                  />
                  {rows.map((r) => (
                    <Checkbox
                      key={r.hostname}
                      id={"evidence-" + r.hostname}
                      label={r.hostname}
                      isChecked={selected.includes(r.hostname)}
                      onChange={(_, v) => {
                        setSelected(
                          v
                            ? [...selected, r.hostname]
                            : selected.filter((h) => h !== r.hostname),
                        );
                        reset();
                      }}
                    />
                  ))}
                </fieldset>
              )}
              <Button isDisabled={cannotPrepare} onClick={() => void prepare()}>
                作成内容・取得時刻を確認
              </Button>
              <details>
                <summary>同等の CLI</summary>
                {(sourceMode === "result" || grouped) && !preview && (
                  <Button
                    variant="link"
                    isDisabled={cannotPrepare}
                    onClick={() => void prepare()}
                  >
                    固定入力の CLI を表示
                  </Button>
                )}
                <CliCode
                  label="Evidence 作成の同等 CLI"
                  code={preview?.cli || cli}
                />
                <p>
                  最新データの確認前 CLI
                  は実行時の最新を選択します。指定結果と確認後の CLI
                  は固定した世代を使用します。
                </p>
              </details>
              {preview && (
                <section aria-label="Evidence 作成確認">
                  <Title headingLevel="h2">
                    固定した対象：{preview.count} 台
                  </Title>
                  <p>
                    原本サイズ合計：{preview.source_bytes.toLocaleString()}{" "}
                    bytes。
                  </p>
                  <p>
                    必要作業容量の目安：
                    {preview.working_bytes_estimate.toLocaleString()} bytes
                    （原本の分割・変換・圧縮のための一時領域。圧縮後のサイズとは異なります）。
                  </p>
                  {preview.missing.length > 0 && (
                    <Alert
                      isInline
                      variant="warning"
                      title="未取得データがあります。digital-twin の Config 欠損は作成エラーになります。"
                    />
                  )}
                  {lab && (
                    <section aria-label="生成条件への所属の引継ぎ">
                      <strong>
                        選択した機器の Site 数　{selectedSites.size} ／
                        所属情報の引継ぎ　{includeGroups ? "あり" : "なし"}
                      </strong>
                      {includeGroups ? (
                        <p>
                          選択した機器の Site、ロール、両方の表示優先順位と
                          Fabric ID を受取先に開示します。
                        </p>
                      ) : (
                        <>
                          <p>
                            このまま作成すると、③ 生成条件の図と一覧で Site
                            が未所属になる場合があります。所属 ID
                            と表示優先順位を受取先に開示できる場合は、以下から追加できます。
                          </p>
                          <Button
                            variant="secondary"
                            isDisabled={cannotPrepare}
                            onClick={() => {
                              setGroupsIncluded(true);
                              void prepare(true);
                            }}
                          >
                            Site・ロール・Fabric を含めて再確認
                          </Button>
                        </>
                      )}
                    </section>
                  )}
                  {preview.dci_boundary_domains !== undefined && (
                    <p>
                      DCI 境界：{preview.dci_boundary_domains} domain（全参加
                      BGW／RS を含む登録）。
                      取得日時の上限は収集データに適用し、境界登録の時刻とは異なります。
                    </p>
                  )}
                  <EvidenceSelection selection={preview} />
                  {preview.profile === "digital-twin" &&
                    preview.missing.some((e: any) => e.kind === "config") && (
                      <p>
                        Config が必要な機器：
                        {preview.missing
                          .filter((e: any) => e.kind === "config")
                          .map((e: any) => e.hostname)
                          .join(", ")}
                        。対象か収集結果を選び直してください。
                      </p>
                    )}
                  <Button
                    isDisabled={
                      busy ||
                      (preview.profile === "digital-twin" &&
                        preview.missing.some((e: any) => e.kind === "config"))
                    }
                    onClick={() => void execute()}
                  >
                    Evidence Package を作成
                  </Button>
                </section>
              )}
            </fieldset>
          )}
          {job && <InlineJob key={job.id} ident={job.id} request={request} />}
        </section>
      </CardBody>
    </Card>
  );
}
export function EvidenceResult({
  sourceProject,
  ident,
  value,
  request,
}: {
  ident: string;
  sourceProject?: string;
  value: any;
  request: Request;
}) {
  const [error, setError] = useState("");
  const selection = value.data.selection;
  const mixed =
    !selection?.source_job ||
    selection.entries.some((e: any) =>
      ["latest", "supplement"].includes(e.origin),
    );
  const canTransfer =
    value.data.profile === "digital-twin" &&
    value.data.config_content === "sanitized" &&
    selection?.entries?.length &&
    "source_job" in selection;
  return (
    <section
      aria-label="Evidence Package 作成結果"
      className="lab-evidence-result"
    >
      <Title headingLevel="h2">Evidence Package 作成結果</Title>
      {error && <Alert isInline variant="danger" title={error} />}
      <p>機器別の固定した保存データから作成しました。</p>
      {selection && (
        <>
          <p>
            対象{" "}
            {selection.entries.filter((e: any) => e.kind === "config").length}{" "}
            台 ／{" "}
            {selection.source_jobs
              ? "収集結果の組合せ"
              : selection.source_job
                ? "指定した収集結果"
                : "機器別の最新"}{" "}
            ／ 補完{" "}
            {
              selection.entries.filter((e: any) => e.origin === "supplement")
                .length
            }{" "}
            件
          </p>
          <details open={mixed}>
            <summary>採用データと取得日時を確認</summary>
            <EvidenceSelection selection={selection} />
          </details>
        </>
      )}
      {value.data.missing?.length > 0 && (
        <Alert
          isInline
          variant="warning"
          title={`${value.data.missing.length} 件の未取得データを含む選択です。`}
        />
      )}
      {canTransfer ? (
        value.files
          .filter((f: any) => f.path.endsWith(".tar.gz"))
          .map((f: any) => (
            <PackageCopy
              key={ident}
              request={request}
              ident={ident}
              file={f}
              mixed={mixed}
              sourceProject={sourceProject}
            />
          ))
      ) : (
        <p>
          直接の受渡しには採用元の記録があるラボ生成用・秘密値除去済みの資料が必要です。
        </p>
      )}
      {value.files
        .filter((f: any) => /\.(tar.gz|sha256)$/.test(f.path))
        .map((f: any) => (
          <Button
            key={f.id}
            variant="secondary"
            onClick={() =>
              void downloadFile(
                request,
                `jobs/${ident}/artifacts/${f.id}`,
              ).catch((e) => setError(e.message))
            }
          >
            {f.path.split("/").pop()} を取得
          </Button>
        ))}
      <details>
        <summary>同等の CLI</summary>
        <CliCode label="Evidence Package 再生成 CLI" code={value.cli} />
      </details>
      <details>
        <summary>表示ソースデータ</summary>
        <p>固定 snapshot：{value.data.source_snapshot}</p>
      </details>
    </section>
  );
}

function EvidenceSelection({ selection }: { selection: any }) {
  let first = Infinity,
    last = -Infinity;
  for (const entry of selection.entries) {
    const at = Date.parse(entry.collected_at);
    if (Number.isFinite(at)) {
      first = Math.min(first, at);
      last = Math.max(last, at);
    }
  }
  const reference = Date.parse(selection.reference_time);
  const explicitCutoff =
    !selection.source_job && !selection.source_jobs && reference > last;
  function warn(entry: {
    older: boolean;
    origin: string;
    collected_at: string;
  }) {
    if (!entry.older) return false;
    if (entry.origin === "supplement" || explicitCutoff) return true;
    if (selection.single_collection) return false;
    const age = reference - Date.parse(entry.collected_at);
    return !Number.isFinite(age) || age >= minuteMs;
  }
  return (
    <section aria-label="採用データと取得日時">
      <p>
        比較基準：{selection.reference_time}
        （指定収集の完了時刻、指定時刻、または選択内の最新取得日時）
      </p>
      {last > first && (
        <p>
          取得時刻の幅　{acquisitionSpan(last - first)}
          {selection.single_collection && "（同じ収集結果）"}。Config
          は取得時刻、統合ログは収集完了時刻を記録します。
        </p>
      )}
      {selection.entries.some(warn) && (
        <Alert
          isInline
          variant="warning"
          title="基準より古い取得データを含みます。機器ごとの取得日時を確認してください。"
        />
      )}
      <div style={{ overflowX: "auto" }}>
        <table className="account-table">
          <thead>
            <tr>
              <th>機器</th>
              <th>種別</th>
              <th>取得日時</th>
              <th>採用元</th>
            </tr>
          </thead>
          <tbody>
            {selection.entries.map((e: any) => (
              <tr key={e.device_id + e.kind}>
                <td>{e.hostname || e.device_id}</td>
                <td>{e.kind}</td>
                <td>
                  {e.collected_at || "未取得"}
                  {warn(e) && <strong>（基準より古い取得）</strong>}
                </td>
                <td>
                  {(
                    {
                      selected: "指定した収集結果",
                      supplement: "基準時刻以前から補完",
                      missing: "未取得",
                      latest: "保存済み最新",
                    } as Record<string, string>
                  )[e.origin] || e.origin}
                  {selection.source_jobs?.[e.hostname] && (
                    <div>{selection.source_jobs[e.hostname]}</div>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
