import { hasPublishedResult } from "./jobKinds";
import { ResourceAllocation } from "./ResourceAllocation";
import { logicalFilter } from "./logicalGraph";
import { TopologyDeviceDetails } from "./TopologyDeviceDetails";
import React, { useEffect, useState, useRef, useMemo } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Checkbox,
  FormGroup,
  FormSelect,
  FormSelectOption,
  Tabs,
  Tab,
  TabTitleText,
  Title,
} from "@patternfly/react-core";
import { InlineJob, CliCode } from "./OfflineAnalysis";
import { TopologyCanvas } from "./TopologyCanvas";
import { downloadFile } from "./download";
import { LocationPlan, LocationDraft } from "./LocationPlan";
import { TopologyLinkDetails } from "./TopologyLinkDetails";
import { Connections } from "./ConnectionsTable";
import { SavedVniMap } from "./SavedVniMap";
import { DesiredState } from "./DesiredState";
import { TopologyMaterials } from "./TopologyMaterials";
import { ArtifactTable } from "./ArtifactTable";
import { CablePlanEditor, CableDraft } from "./CablePlanEditor";

export function TopologyPage({
  project,
  scope,
  request,
  documents = false,
  physical = false,
  cables = false,
  onLocationApply,
  onOverlayReference,
}: {
  project: string;
  scope: string;
  request: (path: string, body?: object) => Promise<any>;
  documents?: boolean;
  physical?: boolean;
  cables?: boolean;
  onLocationApply?: (job: string) => void;
  onOverlayReference?: (reference: { id: string; phase: string }) => void;
}) {
  const [selectedLink, setSelectedLink] = useState<any>(null);
  const [selectedReference, setSelectedReference] = useState<any>(null);
  const [logicalSelection, setLogicalSelection] = useState("");
  const [diagramView, setDiagramView] = useState("physical");
  const [selectedService, setSelectedService] = useState("");
  const [includeLogicalViews, setIncludeLogicalViews] = useState(false);
  const [includeNodes, setIncludeNodes] = useState(false);
  const [vniFormat, setVniFormat] = useState("health");
  const [downloadKind, setDownloadKind] = useState("materials");
  const [minConfidence, setMinConfidence] = useState("low");
  const [peerMode, setPeerMode] = useState("network");
  const [peerSource, setPeerSource] = useState("description");
  const [includeOverlayService, setIncludeOverlayService] = useState(false);
  const [viewFabrics, setViewFabrics] = useState<string[]>([]);
  const locationDraft = useRef<LocationDraft | null>(null);
  const cableDraft = useRef<CableDraft | null>(null);
  const [cablePlan, setCablePlan] = useState<string | null>(null);
  const [cableFile, setCableFile] = useState("");
  const [cableLoading, setCableLoading] = useState(false);
  const cableVersion = useRef(0);
  const [cableClass, setCableClass] = useState("confirmed");
  const [importCursor, setImportCursor] = useState<number | null>(null);
  const [imports, setImports] = useState<any[]>([]);
  const [sensitivePackage, setSensitivePackage] = useState(false);
  const [source, setSource] = useState(""),
    [saved, setSaved] = useState<any[]>([]);
  const [hosts, setHosts] = useState<any[]>([]),
    [targets, setTargets] = useState<string[]>([]);
  const [issues, setIssues] = useState<Record<string, string>>({});
  const [includeUnassigned, setIncludeUnassigned] = useState(true);
  const unresolved = targets.filter((host) => Object.hasOwn(issues, host));
  const [fabrics, setFabrics] = useState<any[]>([]),
    [selectedFabrics, setSelectedFabrics] = useState<string[]>([]);
  const [direction, setDirection] = useState("TD"),
    [supplement, setSupplement] = useState(false);
  const [preview, setPreview] = useState<any>(null),
    [job, setJob] = useState("");
  const [result, setResult] = useState<any>(null),
    [selectedHost, setSelectedHost] = useState("");
  const [tab, setTab] = useState<string | number>("generate"),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [showCli, setShowCli] = useState(false),
    [showSources, setShowSources] = useState(false);
  const [reload, setReload] = useState(0);
  const [initialFailure, setInitialFailure] = useState("");
  const [emptyMessage, setEmptyMessage] = useState("");
  const [generations, setGenerations] = useState<any[]>([]),
    [historyCursor, setHistoryCursor] = useState<number | null>(null),
    [historyChoice, setHistoryChoice] = useState("");
  useEffect(() => {
    setSelectedLink(null);
    setSelectedReference(null);
    setSelectedService("");
  }, [project, scope, result, viewFabrics, diagramView]);
  useEffect(() => {
    setDiagramView("physical");
  }, [result]);
  const allocationTab =
    documents && ["addresses", "allocations"].includes(String(tab));
  const base = `projects/${project}`;
  useEffect(() => {
    if (locationDraft.current?.key !== `${project}/${scope}/${job}`)
      locationDraft.current = null;
  }, [project, scope, job]);
  useEffect(() => {
    let active = true;
    cableVersion.current++;
    setCablePlan(null);
    setCableFile("");
    setCableLoading(false);
    cableDraft.current = null;
    setInitialFailure("");
    setEmptyMessage("");
    setHistoryCursor(null);
    setHosts([]);
    setIssues({});
    setIncludeUnassigned(true);
    setTargets([]);
    setFabrics([]);
    setSelectedFabrics([]);
    setSaved([]);
    setGenerations([]);
    setHistoryChoice("");
    setPreview(null);
    setSource("");
    setImports([]);
    setImportCursor(null);
    setSensitivePackage(false);
    setResult(null);
    setJob("");
    setSelectedHost("");
    setTab(documents ? "vni" : "generate");
    setError("");
    if (!project) return;
    setBusy(true);
    // Only the inventory is required to prepare a fresh catalog snapshot.
    const optional = async (path: string, label: string) => {
      try {
        return await request(path);
      } catch (e) {
        if (active) {
          const message = label + "を取得できませんでした。" + (e as Error).message;
          setInitialFailure((old) => [old, message].filter(Boolean).join(" "));
        }
        return null;
      }
    };
    void Promise.all([
      request(`${base}/inventory?scope_id=${encodeURIComponent(scope)}`),
      optional(
        `${base}/saved-results?scope_id=${encodeURIComponent(scope)}&state=succeeded`,
        "収集結果の候補",
      ),
      optional(
        `${base}/topology-view?scope_id=${encodeURIComponent(scope)}`,
        "保存済み構成図",
      ),
      optional(
        `jobs?project_id=${encodeURIComponent(project)}&scope_id=${encodeURIComponent(scope)}&kind=topology-generate`,
        "構成図の履歴",
      ),
      optional(
        `jobs?project_id=${encodeURIComponent(project)}&kind=evidence-import`,
        "受領済み Package の候補",
      ),
    ])
      .then(async ([inv, history, view, generated, imported]) => {
        if (active) {
          setImportCursor(imported?.next_before ?? null);
          setImports((imported?.items ?? []).filter(hasPublishedResult));
          setHosts(inv.rows);
          setIssues(inv.identity_issues ?? {});
          setTargets(inv.rows.map((r: any) => r.hostname));
          setFabrics(inv.fabrics);
          setSelectedFabrics(inv.fabrics.map((f: any) => f.id));
          setSaved(
            (history?.items ?? []).filter(
              (s: any) => s.input_source === "device" && s.available,
            ),
          );
          setGenerations(generated?.items ?? []);
          setHistoryCursor(generated?.next_before ?? null);
          setViewFabrics(inv.fabrics.map((f: any) => f.id));
          if (view?.id) {
            const value = view.can_full
              ? await request(`jobs/${view.id}/artifacts`)
              : view;
            if (active) {
              setResult({ ...value, view_hosts: view.hosts });
              setJob(view.id);
              setHistoryChoice(view.id);
              setGenerations((old) =>
                old.some((v) => v.id === view.id)
                  ? old
                  : [
                      ...old,
                      {
                        id: view.id,
                        state: "succeeded",
                        created_at: view.created_at,
                        target_count: view.hosts.length,
                      },
                    ],
              );
              if (!documents)
                setTab(
                  value.view_only
                    ? "diagram"
                    : cables
                      ? "cables"
                      : physical
                        ? "locations"
                        : documents
                          ? "vni"
                          : "diagram",
                );
            }
          } else {
            setEmptyMessage(view?.message ?? "");
          }
        }
      })
      .catch((e) => {
        if (active) setInitialFailure(e.message);
      })
      .finally(() => {
        if (active) setBusy(false);
      });
    return () => {
      active = false;
    };
  }, [project, scope, documents, reload]);
  function change() {
    setPreview(null);
    setShowCli(false);
  }
  function selectFabrics(ids: string[], unassigned = includeUnassigned) {
    setSelectedFabrics(ids);
    setIncludeUnassigned(unassigned);
    setTargets(
      hosts
        .filter((h) => h.fabric_ids.length === 0 ? unassigned :
          h.fabric_ids.some((id: string) => ids.includes(id)))
        .map((h) => h.hostname),
    );
    change();
  }
  const visibleHosts = hosts.filter((h) => h.fabric_ids.length === 0 ? includeUnassigned :
    h.fabric_ids.some((id: string) => selectedFabrics.includes(id)),
  );
  async function moreImports() {
    setBusy(true);
    try {
      const data = await request(
        `jobs?project_id=${encodeURIComponent(project)}&kind=evidence-import&before=${importCursor}`,
      );
      setImports((old) => [
        ...old,
        ...data.items.filter(hasPublishedResult),
      ]);
      setImportCursor(data.next_before);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function prepare() {
    if (cableLoading) return;
    setBusy(true);
    setError("");
    try {
      setPreview(
        await request(`${base}/topology-preview`, {
          scope_id: scope,
          hostnames: targets,
          source_job: source.startsWith("package:") ? null : source || null,
          package_job: source.startsWith("package:") ? source.slice(8) : null,
          acknowledge_sensitive_config:
            source.startsWith("package:") && sensitivePackage,
          supplement_missing: !!source && supplement,
          direction,
          include_logical_views: includeLogicalViews,
          include_overlay_service: includeOverlayService,
          include_materials: documents,
          materials_include_nodes: documents && includeNodes,
          min_confidence: minConfidence,
          cable_plan_csv: cablePlan,
        }),
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function generate() {
    setBusy(true);
    setError("");
    try {
      const v = await request(`${base}/topology-jobs`, {
        scope_id: scope,
        confirmation: preview.confirmation,
        request_key: crypto.randomUUID(),
      });
      setJob(v.id);
      setResult(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function completed() {
    try {
      const state = await request(`jobs/${job}`);
      if (state.state === "succeeded") {
        setResult(await request(`jobs/${job}/artifacts`));
        setTab(
          cables
            ? "cables"
            : physical
              ? "locations"
              : documents
                ? "materials"
                : "diagram",
        );
        setGenerations((old) => [
          state,
          ...old.filter((s) => s.id !== state.id),
        ]);
      }
    } catch (e) {
      setError((e as Error).message);
    }
  }
  async function openGeneration() {
    setBusy(true);
    setError("");
    try {
      const view = await request(
        `${base}/topology-view?scope_id=${encodeURIComponent(scope)}&generation=${historyChoice}`,
      );
      if (!view.id) throw Error(view.message);
      const value = view.can_full
        ? await request(`jobs/${historyChoice}/artifacts`)
        : view;
      setResult({ ...value, view_hosts: view.hosts });
      setJob(historyChoice);
      setSelectedHost("");
      if (!documents)
        setTab(
          cables
            ? "cables"
            : physical
              ? "locations"
              : documents
                ? "vni"
                : "diagram",
        );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function moreHistory() {
    setBusy(true);
    try {
      const value = await request(
        `jobs?project_id=${encodeURIComponent(project)}&scope_id=${encodeURIComponent(scope)}&kind=topology-generate&before=${historyCursor}`,
      );
      setGenerations((old) => [
        ...old,
        ...value.items.filter((v: any) => !old.some((s) => s.id === v.id)),
      ]);
      setHistoryCursor(value.next_before);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const drawingHosts = new Set<string>(
    (result?.view_hosts || result?.data.hosts || hosts)
      .filter(
        (h: any) =>
          h.fabric_ids.length === 0 ||
          h.fabric_ids.some((id: string) => viewFabrics.includes(id)),
      )
      .map((h: any) => h.hostname),
  );
  const connections = [
    ...(result?.data.connections || []).filter((c: any) =>
      c.endpoints.every((e: string) => drawingHosts.has(e.split(":")[0])),
    ),
    ...(peerMode === "all"
      ? (result?.data.external_connections || []).filter(
          (c: any) =>
            c.source === peerSource && drawingHosts.has(c.observed_host),
        )
      : []),
  ];
  const filters = (
    <div className="alred-table-toolbar">
      <FormGroup label="接続先の範囲">
        <FormSelect
          aria-label="接続先の範囲"
          value={peerMode}
          onChange={(_, v) => setPeerMode(v)}
        >
          <FormSelectOption value="network" label="NW 機器間のみ" />
          <FormSelectOption
            value="all"
            label="サーバ・その他の対向候補を含む"
          />
        </FormSelect>
      </FormGroup>
      {peerMode === "all" && (
        <FormGroup label="片方向情報の取得元">
          <FormSelect
            aria-label="片方向情報の取得元"
            value={peerSource}
            onChange={(_, v) => setPeerSource(v)}
          >
            <FormSelectOption value="description" label="description ベース" />
            <FormSelectOption value="lldp" label="LLDP ベース" />
          </FormSelect>
        </FormGroup>
      )}
    </div>
  );
  const models =
    result?.data.models || (result ? { physical: result.data.model } : {});
  const graph = useMemo(
    () =>
      result
        ? filterDiagram(
            logicalFilter(
              models[diagramView] || result.data.model,
              result.data.logical_catalog || {},
              diagramView,
              logicalSelection,
            ),
            drawingHosts,
            diagramView === "overlay-service",
          )
        : null,
    [result, diagramView, viewFabrics, logicalSelection],
  );
  const serviceDetails = result?.data.overlay_service_details || {};
  const detailGraph =
    graph?.nodes.length && serviceDetails[selectedService]
      ? filterDiagram(serviceDetails[selectedService], drawingHosts, true)
      : null;
  const generationControls = (id: string) => (
    <FormGroup
      label={documents ? "構成資料・互換表の生成結果" : "保存済み構成図"}
      fieldId={id}
    >
      <FormSelect
        id={id}
        value={historyChoice}
        isDisabled={busy}
        onChange={(_, value) => setHistoryChoice(value)}
      >
        <FormSelectOption value="" label="生成結果を選択してください" />
        {generations
          .filter(hasPublishedResult)
          .map((v) => (
            <FormSelectOption
              key={v.id}
              value={v.id}
              label={`${v.created_at} / ${v.target_count} 台 / ${v.id}`}
            />
          ))}
      </FormSelect>
      <Button
        onClick={() => void openGeneration()}
        isDisabled={busy || !historyChoice}
      >
        {documents ? "生成結果を開く" : "保存済み構成図を開く"}
      </Button>
      {historyCursor && (
        <Button
          variant="link"
          onClick={() => void moreHistory()}
          isDisabled={busy}
        >
          以前の生成結果を読み込む
        </Button>
      )}
    </FormGroup>
  );
  const vniTab = (
    <Tab
      eventKey="vni"
      title={<TabTitleText>VNI-MAP</TabTitleText>}
      isDisabled={!documents && (!result || !!result.view_only)}
    >
      {documents && (
        <FormGroup label="VNI-MAP の表示形式" fieldId="vni-format">
          <FormSelect
            id="vni-format"
            value={vniFormat}
            onChange={(_, v) => setVniFormat(v)}
          >
            <FormSelectOption value="desired" label="Overlay 資源・希望状態" />
            <FormSelectOption
              value="health"
              label="状態付き VNI-MAP（保存済み正常性確認）"
            />
            <FormSelectOption
              value="gateway"
              label="Gateway 互換表（構成資料と同じ Config 世代）"
            />
          </FormSelect>
        </FormGroup>
      )}
      {documents && (
        <div hidden={vniFormat !== "desired"}>
          {vniFormat === "desired" && <DesiredState project={project} scope={scope} request={request} />}
        </div>
      )}
      {documents && (
        <div hidden={vniFormat !== "health"}>
          <SavedVniMap
            project={project}
            scope={scope}
            request={request}
            onOverlayReference={onOverlayReference}
          />
        </div>
      )}
      {(!documents || vniFormat === "gateway") && (
        <>
          {documents && generationControls("gateway-generation")}
          <p>
            Config の SVI・VRF・VNI・Gateway
            設定から生成した互換表です。稼働状態や正常性を判定する表ではありません。
          </p>
          <p>
            構成図と同じ取得世代を使用します。SVI のない L2VNI
            などはこの互換表の対象外です。
          </p>
          {result && (
            <>
              <Button variant="link" onClick={() => setShowSources((v) => !v)}>
                表示ソースデータ
              </Button>
              {showSources && <Sources selection={result.data.selection} />}
              {result.data.selection?.entries
                .filter((e: any) => e.kind === "config" && !e.record_id)
                .map((e: any) => (
                  <Alert
                    key={e.device_id}
                    isInline
                    variant="warning"
                    title={`${e.hostname}: Config が未取得です。設定なしとは判定できません。`}
                  />
                ))}
              <ArtifactTable
                key={job}
                ident={job}
                file={result.files.find(
                  (f: any) => f.path === "report/vni_gateway_map.csv",
                )}
                request={request}
              />
            </>
          )}
        </>
      )}
    </Tab>
  );
  return (
    <Card>
      <CardBody>
        <Title headingLevel="h1">
          {cables
            ? "ケーブルリスト"
            : physical
              ? "機器設置リスト"
              : documents
                ? "VNI-MAP・構成資料"
                : "接続情報・構成図"}
        </Title>
        <p>
          {documents && tab === "vni" && vniFormat === "desired"
            ? "保存済み Config と希望状態を照合します。構成資料の生成は不要です。"
            : allocationTab
            ? "割当台帳と機器別の最新保存済み Config を表示します。構成資料の生成は不要です。機器への接続は行いません。"
            : "利用可能な最新の成功結果を表示します。更新は入力・生成（構成図では一括更新）から行います。機器への接続は行いません。"}
        </p>
        {!project && (
          <Alert isInline variant="info" title="Project を選択してください。" />
        )}
        {initialFailure && !job && !preview && (
          <Alert
            isInline
            variant={hosts.length ? "warning" : "danger"}
            title={initialFailure}
          >
            {hosts.length > 0 && <p>最新の保存済みデータから再生成できます。</p>}
            <Button
              variant="link"
              isDisabled={busy}
              onClick={() => setReload((n) => n + 1)}
            >
              入力と履歴を再読み込み
            </Button>
          </Alert>
        )}
        {emptyMessage && !job && !preview && !result && !allocationTab && (
          <Alert isInline variant="info" title={emptyMessage} />
        )}
        {result?.view_only && (
          <Alert
            isInline
            variant="info"
            title="保存済み情報の閲覧です。元ログ・Config・成果物のダウンロード権限は別途判定します。"
          />
        )}
        {result &&
          peerMode === "all" &&
          (result.data.external_available === false ||
            !("external_connections" in result.data)) && (
            <Alert
              isInline
              variant="info"
              title="この世代には描画対象外の対向候補が保存されていません。一括更新で再生成してください。"
            />
          )}
        {error && !allocationTab && !(documents && tab === "vni" && vniFormat === "desired") && (
          <Alert isInline variant="danger" title={error} />
        )}

        {!documents && generationControls("topology-generation")}
        <Tabs
          mountOnEnter
          unmountOnExit={!documents}
          activeKey={tab}
          onSelect={(_, key) => setTab(key)}
        >
          {documents && vniTab}
          {documents && (
            <Tab
              eventKey="addresses"
              title={<TabTitleText>IP アドレス管理</TabTitleText>}
            >
              <ResourceAllocation
                key={project + scope}
                project={project}
                scope={scope}
                request={request}
              />
            </Tab>
          )}
          {documents && (
            <Tab
              eventKey="allocations"
              title={<TabTitleText>予約・割当一覧</TabTitleText>}
            >
              <ResourceAllocation
                key={project + scope}
                project={project}
                scope={scope}
                request={request}
                mode="reservations"
              />
            </Tab>
          )}
          {documents && (
            <Tab
              eventKey="materials"
              title={<TabTitleText>構成資料</TabTitleText>}
            >
              {generationControls("materials-generation")}
              {result && !result.view_only ? (
                <TopologyMaterials
                  key={job}
                  ident={job}
                  value={result}
                  request={request}
                />
              ) : (
                <p>
                  閲覧できる構成資料がありません。権限と入力・生成を確認してください。
                </p>
              )}
            </Tab>
          )}
          <Tab
            eventKey="generate"
            title={
              <TabTitleText>
                {documents ? "入力・生成" : "一括更新"}
              </TabTitleText>
            }
          >
            <fieldset
              disabled={busy}
              style={{ border: 0, padding: 0, margin: 0 }}
            >
              <legend>
                {documents ? "構成資料の入力条件" : "構成図の入力条件"}
              </legend>
              <FormGroup label="入力元" fieldId="topology-source">
                <FormSelect
                  id="topology-source"
                  value={source}
                  onChange={(_, v) => {
                    setSource(v);
                    setSensitivePackage(false);
                    setSupplement(false);
                    change();
                  }}
                >
                  <FormSelectOption
                    value=""
                    label="最新の保存済みデータから更新"
                  />
                  {imports.map((s) => (
                    <FormSelectOption
                      key={s.id}
                      value={`package:${s.id}`}
                      label={`Evidence Package: ${s.result?.imported?.package_id || s.id} / ${s.created_at}`}
                    />
                  ))}
                  {saved.map((s) => (
                    <FormSelectOption
                      key={s.id}
                      value={s.id}
                      label={`収集結果: ${s.change_id || s.id} / ${s.phase || s.purpose || ""}`}
                    />
                  ))}
                </FormSelect>
              </FormGroup>
              <p>
                Evidence Package
                はデータ管理のインポートで受領してください。候補は最近の利用可能な受領
                Job です。
              </p>
              {source.startsWith("package:") && (
                <>
                  <p>
                    Package 内の機器から対象を選択できます。
                    不足分の補完は明示選択した場合だけ行います。
                  </p>
                  <Checkbox
                    id="topology-package-sensitive"
                    label="機密 Config を含む Package の使用を確認しました（原文を含む場合に必要）"
                    isChecked={sensitivePackage}
                    onChange={(_, v) => {
                      setSensitivePackage(v);
                      change();
                    }}
                  />
                </>
              )}
              {source && (
                <Checkbox
                  id="topology-supplement"
                  label="指定結果・Package にない項目を、収集完了時刻以前の保存データで補完する"
                  isChecked={supplement}
                  onChange={(_, v) => {
                    setSupplement(v);
                    change();
                  }}
                />
              )}
              <FormGroup label="描画方向" fieldId="topology-direction">
                <FormSelect
                  id="topology-direction"
                  value={direction}
                  onChange={(_, v) => {
                    setDirection(v);
                    change();
                  }}
                >
                  <FormSelectOption value="TD" label="上から下" />
                  <FormSelectOption value="LR" label="左から右" />
                </FormSelect>
              </FormGroup>
              {documents && (
                <>
                  <FormGroup
                    label="最低 confidence"
                    fieldId="materials-confidence"
                  >
                    <FormSelect
                      id="materials-confidence"
                      value={minConfidence}
                      onChange={(_, v) => {
                        setMinConfidence(v);
                        change();
                      }}
                    >
                      <FormSelectOption value="low" label="low 以上" />
                      <FormSelectOption value="medium" label="medium 以上" />
                      <FormSelectOption value="high" label="high のみ" />
                    </FormSelect>
                  </FormGroup>
                  <Checkbox
                    id="materials-nodes"
                    label="node 定義を含める（--include-nodes）"
                    isChecked={includeNodes}
                    onChange={(_, v) => {
                      setIncludeNodes(v);
                      change();
                    }}
                  />
                  <p>
                    構成図と同じ固定入力から generate-doc
                    で資料を生成します。Containerlab の起動・image
                    取得・設定投入は行いません。状態付き VNI-MAP
                    は収集結果の同世代データを確認してください。
                  </p>
                </>
              )}
              {!documents && (
                <>
                  <details>
                    <summary>ケーブル工事計画 CSV（任意）</summary>
                    <p>
                      観測値は保持し、計画値を別列で表示します。同じ接続の
                      CableID と両端 DeviceID・Port
                      が必要です。接続先が変わった計画は生成時に拒否します。ケーブルリストの編集欄でも計画できます。
                    </p>
                    <p>
                      列順:
                      CableID,FromDeviceID,FromPort,ToDeviceID,ToPort,PlannedFromSFP,PlannedToSFP,PlannedSpecification,PlannedCategory,PlannedPatch,PlannedLengthM
                    </p>
                    <FormGroup
                      label="工事計画 CSV を選択"
                      fieldId="topology-cable-plan"
                    >
                      <input
                        id="topology-cable-plan"
                        type="file"
                        accept=".csv,text/csv"
                        disabled={busy || cableLoading}
                        onChange={async (e) => {
                          const file = e.target.files?.[0];
                          const version = ++cableVersion.current;
                          setCablePlan(null);
                          setCableFile("");
                          change();
                          if (!file) return;
                          if (file.size > 4 * 1024 ** 2) {
                            setError(
                              "工事計画 CSV は 4 MiB 以下にしてください。",
                            );
                            return;
                          }
                          setCableLoading(true);
                          try {
                            const text = new TextDecoder("utf-8", {
                              fatal: true,
                            }).decode(await file.arrayBuffer());
                            if (version !== cableVersion.current) return;
                            setCablePlan(text);
                            setCableFile(file.name);
                          } catch {
                            if (version === cableVersion.current)
                              setError("CSV を UTF-8 で保存してください。");
                          } finally {
                            if (version === cableVersion.current)
                              setCableLoading(false);
                          }
                        }}
                      />
                    </FormGroup>
                    {cableFile && (
                      <p>
                        選択済み: {cableFile}{" "}
                        <Button
                          variant="link"
                          onClick={() => {
                            cableVersion.current++;
                            setCablePlan(null);
                            setCableFile("");
                            change();
                          }}
                        >
                          計画の適用を解除
                        </Button>
                      </p>
                    )}
                  </details>
                  <Checkbox
                    id="topology-logical-views"
                    label="Underlay／EVPN／論理 L3・L2 も生成する"
                    isChecked={includeLogicalViews}
                    onChange={(_, value) => {
                      setIncludeLogicalViews(value);
                      change();
                    }}
                  />
                  <Checkbox
                    id="topology-overlay-service"
                    label="Overlay Service 概要も生成する"
                    isChecked={includeOverlayService}
                    onChange={(_, value) => {
                      setIncludeOverlayService(value);
                      change();
                    }}
                  />
                  <p>
                    同じ保存済み入力から生成します。EVPN
                    は論理セッションで、物理結線や現在の疎通を保証する表示ではありません。
                  </p>
                </>
              )}
              <h2>対象機器</h2>
              {unresolved.length > 0 && (
                <Alert isInline variant="warning" title={`機器 ID 未確定の対象が ${unresolved.length} 台あります。`}>
                  <p>「IAM と管理」→「機器台帳」で該当行を編集し、公開後に再収集してください。今回の対象から外すと、その機器を含まない範囲で生成します。</p>
                  <ul>{unresolved.slice(0, 10).map((host) =>
                    <li key={host}>{host}　{issues[host]}</li>)}</ul>
                  <Button variant="link" onClick={() => {
                    setTargets(targets.filter((host) => !Object.hasOwn(issues, host)));
                    change();
                  }}>未確定の機器を対象から外す</Button>
                </Alert>
              )}
              <details>
                <summary>描画対象 Fabric（複数選択）</summary>
                <p>
                  条件を変更すると、条件に合う全機器が再選択されます。下の機器一覧で個別に除外できます。
                </p>
                <Checkbox
                  id="topology-all-fabrics"
                  label="範囲内のすべての Fabric"
                  isDisabled={!fabrics.length}
                  isChecked={fabrics.length > 0 && selectedFabrics.length === fabrics.length}
                  onChange={(_, checked) =>
                    selectFabrics(checked ? fabrics.map((f) => f.id) : [])
                  }
                />
                {fabrics.map((f) => (
                  <Checkbox
                    key={f.id}
                    id={`topology-fabric-${f.id}`}
                    label={f.name}
                    isChecked={selectedFabrics.includes(f.id)}
                    onChange={(_, checked) =>
                      selectFabrics(
                        checked
                          ? [...selectedFabrics, f.id]
                          : selectedFabrics.filter((id) => id !== f.id),
                      )
                    }
                  />
                ))}
                {hosts.some((h) => !h.fabric_ids.length) && (
                  <Checkbox id="topology-unassigned" label="Fabric 未所属の機器を含める"
                    isChecked={includeUnassigned}
                    onChange={(_, checked) => selectFabrics(selectedFabrics, checked)} />
                )}
              </details>
              <p>
                選択: {targets.length} 台 / Fabric: {selectedFabrics.length} 件
              </p>
              <Button
                variant="link"
                onClick={() => {
                  setTargets(visibleHosts.map((h) => h.hostname));
                  change();
                }}
              >
                すべて選択
              </Button>
              {visibleHosts.map((h) => (
                <Checkbox
                  key={h.hostname}
                  id={`topology-host-${h.hostname}`}
                  label={h.hostname + (h.fabric_ids.length ? "" : "（Fabric 未所属）") +
                    (Object.hasOwn(issues, h.hostname) ? "（機器 ID 未確定）" : "")}
                  isChecked={targets.includes(h.hostname)}
                  onChange={(_, v) => {
                    setTargets(
                      v
                        ? [...targets, h.hostname]
                        : targets.filter((t) => t !== h.hostname),
                    );
                    change();
                  }}
                />
              ))}
            </fieldset>
            <Button
              onClick={() => void prepare()}
              isDisabled={busy || !targets.length || unresolved.length > 0}
            >
              入力と対象を確認
            </Button>
            {preview && (
              <section aria-label="構成図の生成確認">
                <p>
                  対象 {preview.count} 台 / 未取得項目 {preview.missing.length}{" "}
                  件
                </p>
                <p>
                  機器別に取得時刻が異なる場合があります。表示ソースデータで採用時刻を確認してください。
                </p>
                {preview.dci_boundary_domains > 0 && (
                  <p>
                    DCI 境界：{preview.dci_boundary_domains}{" "}
                    domain。PE・閉域は管理対象外の登録参照です。
                    片方向の観測や所属を物理的な接続確認とは扱いません。
                  </p>
                )}
                <Button onClick={() => void generate()} isDisabled={busy}>
                  {documents ? "構成資料を生成" : "構成図を生成"}
                </Button>
                <Button
                  variant="link"
                  onClick={() => setShowSources((v) => !v)}
                >
                  表示ソースデータ
                </Button>
                {showSources && <Sources selection={preview.selection} />}
              </section>
            )}
            <div>
              <Button
                variant="link"
                isDisabled={busy || !targets.length}
                onClick={async () => {
                  if (!preview) await prepare();
                  setShowCli((v) => !v);
                }}
              >
                同等の CLI
              </Button>
              {showCli && preview && (
                <CliCode
                  code={preview.cli}
                  label={documents ? "構成資料生成" : "構成図生成"}
                />
              )}
            </div>
          </Tab>
          {!documents && (
            <Tab
              eventKey="diagram"
              title={<TabTitleText>構成図</TabTitleText>}
              isDisabled={!result}
            >
              <FormGroup label="表示ビュー">
                <FormSelect
                  aria-label="表示ビュー"
                  value={diagramView}
                  onChange={(_, value) => {
                    setDiagramView(value);
                    setLogicalSelection("");
                    setSelectedHost("");
                  }}
                >
                  {Object.keys(models).map((view) => (
                    <FormSelectOption
                      key={view}
                      value={view}
                      label={
                        {
                          physical: "Physical（物理接続）",
                          underlay: "Underlay（VRF default）",
                          "logical-l3": "論理 L3（VRF／IP）",
                          "logical-l2": "論理 L2（VLAN／Trunk）",
                          evpn: "EVPN（論理接続）",
                          "overlay-service": "Overlay Service（サービス概要）",
                        }[view] || view
                      }
                    />
                  ))}
                </FormSelect>
              </FormGroup>
              {diagramView.startsWith("logical-") && (
                <>
                  <FormGroup
                    label={
                      diagramView === "logical-l3" ? "論理 VRF" : "論理 VLAN"
                    }
                  >
                    <FormSelect
                      aria-label="論理範囲"
                      value={logicalSelection}
                      onChange={(_, v) => {
                        setLogicalSelection(v);
                        setSelectedHost("");
                        setSelectedLink(null);
                      }}
                    >
                      <FormSelectOption value="" label="すべて" />
                      {[
                        ...new Set<string>(
                          Object.entries(result?.data.logical_catalog || {})
                            .filter(([h]) => drawingHosts.has(h))
                            .flatMap(([, v]: [string, any]) =>
                              diagramView === "logical-l3"
                                ? v.interfaces.map((i: any) => i.vrf)
                                : v.vlans.map(String),
                            ),
                        ),
                      ]
                        .sort((a, b) =>
                          a.localeCompare(b, undefined, { numeric: true }),
                        )
                        .map((v) => (
                          <FormSelectOption key={v} value={v} label={v} />
                        ))}
                    </FormSelect>
                  </FormGroup>
                  <Alert
                    isInline
                    variant="info"
                    title="保存した設定と結線証跡による表示です。同名 VRF／VLAN だけでは接続しません。L2 中継を跨ぐ L3 隣接の推測・共有 subnet の自動集約は未対応です。"
                  />
                </>
              )}
              {diagramView === "underlay" && (
                <Alert
                  isInline
                  variant="info"
                  title="default VRF の IP 設定を両端で確認できる接続を表示します。経路隣接・疎通の成功を表すものではありません。"
                />
              )}
              {diagramView === "evpn" && (
                <Alert
                  isInline
                  variant="info"
                  title="EVPN の線は論理接続です。物理ケーブル・SFP は接続情報一覧で確認してください。"
                />
              )}
              {diagramView === "overlay-service" && (
                <Alert
                  isInline
                  variant="info"
                  title={
                    graph?.nodes.length
                      ? "サービスと RT／AF に基づく論理関係の概要です。管理機器や物理ケーブルではありません。サービスを選択すると保存済みの詳細図を確認できます。"
                      : "この概要は生成対象の全機器を含む閲覧・描画範囲で表示します。選択範囲で新規生成するか、閲覧可能な範囲のフィルターを確認してください。"
                  }
                />
              )}
              <details>
                <summary>図の Fabric フィルター</summary>
                {fabrics.map((f: any) => (
                  <Checkbox
                    key={f.id}
                    id={"diagram-fabric-" + f.id}
                    label={f.display_name || f.name || f.id}
                    isChecked={viewFabrics.includes(f.id)}
                    onChange={(_, yes) => {
                      setSelectedHost("");
                      setViewFabrics(
                        yes
                          ? [...viewFabrics, f.id]
                          : viewFabrics.filter((id) => id !== f.id),
                      );
                    }}
                  />
                ))}
                {(result?.view_hosts || result?.data.hosts || hosts).some(
                  (h: any) => h.fabric_ids.length === 0,
                ) && (
                  <p>
                    Fabric
                    未所属の機器は、ヘッダーの機器範囲に従って表示します。
                  </p>
                )}
              </details>
              {filters}
              {peerMode === "all" && (
                <p>
                  図に描画していない対向も候補として表示します。片方向の情報は接続の確定やサーバ種別の保証ではありません。
                </p>
              )}
              {result?.data.limitations.map((v: string) => (
                <Alert key={v} isInline variant="info" title={v} />
              ))}
              {result && (
                <>
                  <Button
                    variant="link"
                    onClick={() => setShowSources((v) => !v)}
                  >
                    表示ソースデータ
                  </Button>
                  {showSources && <Sources selection={result.data.selection} />}
                  <p>
                    ホストをクリックすると物理・論理・EVPN
                    の機器詳細を切り替えて確認できます。結線をクリックすると両端情報と不整合の理由を表示します。
                  </p>
                  <TopologyCanvas
                    key={`${job}/${diagramView}`}
                    model={graph}
                    onLink={(edge) => {
                      setSelectedLink(edge);
                      setSelectedHost("");
                    }}
                    onReference={setSelectedReference}
                    onLogical={(service) => {
                      if (
                        diagramView === "overlay-service" &&
                        serviceDetails[service]
                      )
                        setSelectedService(service);
                    }}
                    onHost={(host) => {
                      setSelectedLink(null);
                      setSelectedHost(host);
                      setPeerMode("all");
                    }}
                  />
                </>
              )}
              {diagramView === "overlay-service" && graph?.nodes.length > 0 && (
                <section aria-label="個別サービスの詳細">
                  <FormGroup label="サービス詳細">
                    <FormSelect
                      aria-label="サービス詳細"
                      value={selectedService}
                      onChange={(_, value) => setSelectedService(value)}
                    >
                      <FormSelectOption
                        value=""
                        label="サービスを選択してください"
                      />
                      {Object.keys(serviceDetails).map((service) => (
                        <FormSelectOption
                          key={service}
                          value={service}
                          label={service}
                        />
                      ))}
                    </FormSelect>
                  </FormGroup>
                  {result.data.overlay_detail_omitted > 0 && (
                    <Alert
                      isInline
                      variant="info"
                      title={`この生成では詳細を 20 件まで作成しています。省略: ${result.data.overlay_detail_omitted} 件。必要な範囲に絞って再生成するか、CLI の詳細生成を使用してください。`}
                    />
                  )}
                  {detailGraph?.nodes.length > 0 && (
                    <>
                      <h3>サービス詳細: {selectedService}</h3>
                      <p>
                        同じ固定入力の
                        VRF／VNI／Gateway／配置と論理関係です。機器の収集・設定操作は開始しません。
                      </p>
                      <TopologyCanvas
                        key={`${job}/detail/${selectedService}`}
                        model={detailGraph}
                        onHost={() => {}}
                      />
                      <Button onClick={() => setSelectedService("")}>
                        サービス詳細を閉じる
                      </Button>
                    </>
                  )}
                </section>
              )}
              {selectedLink &&
                result &&
                ["evpn", "overlay-service"].includes(diagramView) && (
                  <section aria-label="論理接続の詳細">
                    <h3>
                      {diagramView === "evpn"
                        ? "EVPN 論理接続"
                        : "Overlay Service 論理関係"}
                    </h3>
                    <p>
                      {selectedLink.data.source_host} →{" "}
                      {selectedLink.data.target_host}
                    </p>
                    <pre>
                      {selectedLink.label || "追加の観測ラベルはありません。"}
                    </pre>
                    <p>
                      保存済み
                      Config／観測に基づく論理関係です。物理的な直結や現在の確立状態を示すものではありません。
                    </p>
                    <Button onClick={() => setSelectedLink(null)}>
                      論理接続の詳細を閉じる
                    </Button>
                  </section>
                )}
              {selectedLink && result && diagramView !== "overlay-service" && (
                <TopologyLinkDetails
                  key={`${diagramView}/${selectedLink.id}`}
                  view={diagramView}
                  edge={selectedLink}
                  data={result.data}
                  restricted={!!result.view_only}
                  onClose={() => setSelectedLink(null)}
                />
              )}
              {selectedReference && (
                <section aria-label="管理外参照の詳細">
                  <h2>{selectedReference.label}</h2>
                  <p>
                    DCI: {selectedReference.domain_id} /
                    管理対象外。収集・投入先ではありません。
                  </p>
                  <Button
                    variant="link"
                    onClick={() => setSelectedReference(null)}
                  >
                    参照の詳細を閉じる
                  </Button>
                </section>
              )}
              {selectedHost && (
                <>
                  <TopologyDeviceDetails
                    key={`${job}/${diagramView}/${selectedHost}`}
                    host={selectedHost}
                    initialView={diagramView}
                    data={result?.data}
                    detail={result?.data.device_details?.[selectedHost]}
                  >
                    <Connections
                      items={connections.filter((c: any) =>
                        c.endpoints.some(
                          (ep: string) => ep.split(":")[0] === selectedHost,
                        ),
                      )}
                      host={selectedHost}
                    />
                  </TopologyDeviceDetails>
                </>
              )}
            </Tab>
          )}
          {!documents && (
            <Tab
              eventKey="links"
              title={<TabTitleText>接続情報・診断</TabTitleText>}
              isDisabled={!result}
            >
              <h2>接続情報一覧</h2>
              {filters}
              {peerMode === "all" && (
                <p>
                  片方向の対向候補は接続の確定ではありません。切り替えは接続一覧に適用し、既存の診断判定は変更しません。
                </p>
              )}
              <Connections items={connections} />
              <h2>リンク不整合レポート</h2>
              {result?.view_only && (
                <p>
                  範囲別の参照画面では診断詳細を表示していません。診断なし・正常を意味しません。
                </p>
              )}

              {result && (
                <>
                  <p>
                    評価範囲: {result.data.diagnostics.spec.evaluation_status} /
                    結果: {result.data.diagnostics.spec.result}
                  </p>
                  <p>
                    記録がない場合は未取得です。物理的な未接続を意味しません。
                  </p>
                  {(result.data.diagnostic_reviews || []).map((d: any) => (
                    <section key={d.id || d.diagnostic_id}>
                      <h3>
                        {d.classification} / {d.code}
                      </h3>
                      <p>{d.message}</p>
                      <p>
                        自機: {endpoint(d.local_endpoint)} / 観測した対向:{" "}
                        {endpoint(d.observed_endpoint)} / description の対向:{" "}
                        {endpoint(d.configured_endpoint)}
                      </p>
                      <p>推奨確認: {d.recommended_check}</p>
                    </section>
                  ))}
                  {!result.view_only &&
                    !result.data.diagnostics.spec.diagnostics.length && (
                      <p>
                        この評価範囲で記録された診断はありません。評価範囲・未取得データも確認してください。
                      </p>
                    )}
                </>
              )}
            </Tab>
          )}
          {!documents && vniTab}
          {!documents && (
            <Tab
              eventKey="locations"
              title={<TabTitleText>機器設置リスト</TabTitleText>}
              isDisabled={!result || result.view_only}
            >
              <p>
                保存済み Config の snmp-server location と show inventory
                から生成した観測値です。ラック名・開始 U・終了 U
                は別列で表示します。
              </p>
              <p>
                UNKNOWN は未取得または判定不能です。parsed は解析成功、unset は
                Config に記載なし、unstructured
                は読み取りルールに一致しない状態です。Config と inventory
                の取得日時は別々に確認してください。
              </p>
              <Alert
                isInline
                variant="info"
                title="観測値と計画値は別管理です。Config 生成は機器へ投入しません。"
              />
              {result && (
                <>
                  <Button
                    variant="link"
                    onClick={() => setShowSources((v) => !v)}
                  >
                    表示ソースデータ
                  </Button>
                  {showSources && (
                    <>
                      <Sources selection={result.data.selection} />
                      <p>
                        読み取り規則:{" "}
                        {result.data.definition_sources?.location_rules?.path ||
                          "内蔵の underscore-9"}
                      </p>
                    </>
                  )}
                  {(result.data.locations?.warnings || []).map(
                    (w: any, i: number) => (
                      <Alert
                        key={i}
                        isInline
                        variant="warning"
                        title={w.message}
                      >
                        <p>{w.devices.join(", ")}</p>
                      </Alert>
                    ),
                  )}
                  <ArtifactTable
                    key={job}
                    ident={job}
                    file={result.files.find(
                      (f: any) => f.path === "report/physical-locations.csv",
                    )}
                    request={request}
                  />
                </>
              )}
              {result?.data.location_config_supported === false && (
                <p>
                  Package の観測情報からの location Config
                  計画は未対応です。最新の保存済み機器データから生成してください。
                </p>
              )}
              {result && result.data.location_config_supported !== false && (
                <LocationPlan
                  onApply={onLocationApply}
                  draft={locationDraft}
                  key={job}
                  project={project}
                  scope={scope}
                  baseline={job}
                  files={result.files}
                  request={request}
                />
              )}
            </Tab>
          )}
          {!documents && (
            <Tab
              eventKey="cables"
              title={<TabTitleText>ケーブルリスト</TabTitleText>}
              isDisabled={!result || result.view_only}
            >
              <p>
                構成図と同じ固定世代の接続情報・設置位置・inventory
                から作成した確認用帳票です。工事確定版ではありません。
              </p>
              <p>
                From／To
                のラック・U・機器・ポート・SFP・コネクタは別列です。最大速度は
                SFP
                辞書の仕様値で、実際のリンク速度ではありません。実ケーブルの規格・色・長さ・極性・パッチ経路は未確認のため
                UNKNOWN です。
              </p>
              <FormGroup label="表示する接続情報" fieldId="cable-class">
                <FormSelect
                  id="cable-class"
                  value={cableClass}
                  onChange={(_, v) => setCableClass(v)}
                >
                  <FormSelectOption
                    value="confirmed"
                    label="収集データ上で接続が一致した一覧"
                  />
                  <FormSelectOption
                    value="candidates"
                    label="未確定の候補・不整合（要確認）"
                  />
                </FormSelect>
              </FormGroup>
              <Alert
                isInline
                variant="info"
                title="工事計画は一括更新の CSV 入力で追加できます。Planned 列は計画値で、規格・色の候補を表示します。工事確定を意味しません。下の編集欄から計画を作成できます。"
              />
              {result && (
                <>
                  <Button
                    variant="link"
                    onClick={() => setShowSources((v) => !v)}
                  >
                    表示ソースデータ
                  </Button>
                  {showSources && <Sources selection={result.data.selection} />}
                  <ArtifactTable
                    key={job + cableClass}
                    ident={job}
                    file={result.files.find(
                      (f: any) =>
                        f.path === `report/physical-cables-${cableClass}.csv`,
                    )}
                    request={request}
                  />
                  <CablePlanEditor
                    key={job}
                    ident={job}
                    group={cableClass}
                    draft={cableDraft}
                    request={request}
                    file={result.files.find(
                      (f: any) => f.path === "report/physical-cables.json",
                    )}
                    apply={(csv) => {
                      setCablePlan(csv);
                      setCableFile("画面で編集した工事計画.csv");
                      change();
                      setTab("generate");
                    }}
                  />
                </>
              )}
            </Tab>
          )}
          <Tab
            eventKey="download"
            title={<TabTitleText>ダウンロード</TabTitleText>}
            isDisabled={!result || result.view_only}
          >
            {documents && (
              <>
                {generationControls("materials-download-generation")}
                <FormGroup
                  label="取得する成果物"
                  fieldId="materials-download-kind"
                >
                  <FormSelect
                    id="materials-download-kind"
                    value={downloadKind}
                    onChange={(_, v) => setDownloadKind(v)}
                  >
                    <FormSelectOption value="materials" label="構成資料" />
                    <FormSelectOption value="gateway" label="Gateway 互換表" />
                  </FormSelect>
                </FormGroup>
                <p>
                  選択した生成世代の原本です。状態付き VNI 表の取得は VNI-MAP
                  タブで収集結果を選択してください。
                </p>
                <Button
                  variant="secondary"
                  isDisabled={!result || !!result.view_only}
                  onClick={() =>
                    void downloadFile(request, `jobs/${job}/download`).catch(
                      (e) => setError(e.message),
                    )
                  }
                >
                  この生成結果一式を ZIP で取得
                </Button>
                <p>
                  ZIP は選択中の生成結果全体（構成図・接続・設置・ケーブル・VNI
                  互換表と生成済み資料）を含みます。別の収集結果の VNI
                  表は含みません。
                </p>
              </>
            )}
            {result?.files
              .filter(
                (f: any) =>
                  !documents ||
                  (downloadKind === "materials"
                    ? f.path.startsWith("report/materials/")
                    : /^report\/vni_gateway_map\.(csv|md)$/.test(f.path)),
              )
              .map((f: any) => (
                <p key={f.id}>
                  {f.path}{" "}
                  <Button
                    variant="link"
                    onClick={() =>
                      void downloadFile(
                        request,
                        `jobs/${job}/artifacts/${f.id}`,
                      ).catch((e) => setError(e.message))
                    }
                  >
                    ダウンロード
                  </Button>
                </p>
              ))}
          </Tab>
        </Tabs>
        {job && !result && (
          <InlineJob
            ident={job}
            request={request}
            showResult={false}
            onFinished={() => void completed()}
          />
        )}
      </CardBody>
    </Card>
  );
}
function Sources({ selection }: { selection: any }) {
  return (
    <div
      className="alred-table-scroll"
      role="region"
      aria-label="表示ソースデータの表"
      tabIndex={0}
    >
      <p>補完基準時刻: {selection?.reference_time || "最新の保存済みデータ"}</p>
      <table className="alred-data-table" aria-label="表示ソースデータ">
        <thead>
          <tr>
            <th scope="col">ホスト名</th>
            <th scope="col">種別</th>
            <th scope="col">採用時刻</th>
            <th scope="col">採用元</th>
            <th scope="col">表示元のパス・収集記録 ID</th>
          </tr>
        </thead>
        <tbody>
          {(selection?.entries || []).map((e: any) => (
            <tr key={`${e.device_id}-${e.kind}`}>
              <td>{e.hostname}</td>
              <td>
                {["config", "running_config"].includes(e.kind)
                  ? "Config"
                  : e.kind === "log"
                    ? "収集ログ"
                    : `コマンド: ${e.kind}`}
              </td>
              <td>{e.collected_at || "未取得"}</td>
              <td>
                {e.older ? (
                  <strong>注意: 基準時刻より前の保存データで補完</strong>
                ) : (
                  (
                    {
                      latest: "最新",
                      selected: "指定収集結果",
                      supplement: "補完",
                      missing: "未取得",
                      package: "Evidence Package",
                    } as Record<string, string>
                  )[e.origin]
                )}
              </td>
              <td style={{ overflowWrap: "anywhere" }}>
                {e.source_path || "未取得"}
                <br />
                {e.record_id || "なし"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function endpoint(v: any) {
  return v ? `${v.node} / ${v.interface || "記録なし"}` : "記録なし";
}

function filterDiagram(
  model: any,
  hosts: Set<string>,
  requireLogicalScope = false,
) {
  if (requireLogicalScope) {
    const visible =
      model.logical_scope_hosts?.length &&
      model.logical_display_hosts?.length &&
      model.logical_display_hosts.every((h: string) => hosts.has(h)) &&
      model.nodes.every(
        (n: any) => n.data.hostname === null || n.data.logical_resource,
      );
    return visible ? model : { ...model, nodes: [], edges: [] };
  }
  const nodes = new Map<string, any>(model.nodes.map((n: any) => [n.id, n]));
  const visibleHosts = new Set(hosts);
  for (const n of model.nodes)
    if (n.data.reference?.display_hosts.every((h: string) => hosts.has(h)))
      visibleHosts.add(n.data.hostname);
  const keep = new Set<string>(
    model.nodes
      .filter((n: any) => visibleHosts.has(n.data.hostname))
      .map((n: any) => n.id),
  );
  for (const id of [...keep]) {
    let parent = nodes.get(id)?.parentId;
    const seen = new Set();
    while (parent && nodes.has(parent) && !seen.has(parent)) {
      seen.add(parent);
      keep.add(parent);
      parent = nodes.get(parent)?.parentId;
    }
  }
  return {
    ...model,
    nodes: model.nodes.filter((n: any) => keep.has(n.id)),
    edges: model.edges.filter(
      (e: any) =>
        keep.has(e.source) &&
        keep.has(e.target) &&
        visibleHosts.has(e.data.source_host) &&
        visibleHosts.has(e.data.target_host),
    ),
  };
}
