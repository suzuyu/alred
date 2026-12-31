import type { CollectionDraft } from "./CollectionAssist";
import {useVerdicts,Verdict} from "./InspectionVerdicts";
import { overlayPlanStatus } from "./overlayPlanStatus";
import { ManagedPreflightRecovery } from "./ManagedPreflightRecovery";
import { ClabImageInstallResult } from "./ClabImageInstall";
import { ClabImagePreviewResult } from "./ClabImagePreview";
import { hasPublishedResult } from "./jobKinds";
import { OverlayOperation } from "./OverlayOperation";
import { OverlayPreparationComparison } from "./OverlayPreparationComparison";
import { useJobState } from "./useJobState";
import { EvidenceImportResult } from "./EvidenceImport";
import { JobConsole } from "./JobConsole";
import { SupportResult } from "./SupportPackages";
import { EvidenceResult } from "./DataDownloads";
import { OverlayDiagnosticResult } from "./OverlayDiagnostics";
import { LogDiagnosticResult } from "./LogDiagnostics";
import { SavedRoutePicker } from "./SavedRoutePicker";
import { Waiting } from "./waiting/Waiting";
import { JobProgress } from "./JobProgress";
import { downloadFile } from "./download";
import { DeviceCollection } from "./DeviceCollection";
import { HealthResult } from "./HealthResult";
import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Checkbox,
  FormGroup,
  FormSelect,
  FormSelectOption,
  Radio,
  Title,
  TextInput,
} from "@patternfly/react-core";

type Request = (path: string, body?: object) => Promise<any>;
type Input = { name: string; side: string; content_base64: string };
const modes = [
  ["none", "除去しない"],
  ["teraterm-default", "Tera Term 標準日時"],
  ["leading-bracket", "行頭の角括弧 1 組"],
];
export const healthProfiles = [
  {
    id: "network-baseline-eos",
    title: "EOS の基本正常性確認",
    description:
      "EOS 専用。機器情報・CPU・メモリー・interface・LLDP・OSPF・BGP・MLAG・NTP・温度を確認します。NX-OS と混在する場合は両方の baseline を選択してください。",
  },
  {
    id: "network-baseline-nxos",
    title: "基本の正常性確認",
    description:
      "CPU・メモリー・インターフェース・経路・隣接機器・ログなど、NX-OS の基本状態を確認します。",
  },
  {
    id: "nxos-overlay",
    title: "Overlay の正常性確認",
    description:
      "NVE・VNI・EVPN・VLAN・VRF・SVI などを確認します。基本の正常性確認と併用できます。",
  },
  {
    id: "route-diff-nxos",
    title: "詳細な経路確認・比較",
    description:
      "IPv4／IPv6 の詳細な経路情報を扱います。時点間の比較には 2 時点の入力が必要です。inspection 単独では前後比較は行いません。",
  },
  {
    id: "nxos-route-leak",
    title: "ルートリークの基礎データ収集",
    description:
      "NX-OS の Config・全 VRF の RIB／BGP を取得します。関係別の正常性・転送確認には prefix 詳細などの追加根拠が必要です。取得成功だけではリーク正常とは判定しません。",
  },
];
export function OfflineAnalysis({
  handoff,
  projectId,
  scopeId,
  kind,
  request,
  onHistory,
  temporary,
  temporaryAllowed,
  onModeChange,
  administrator,
  deviceAccess,
}: {
  administrator: boolean;
  deviceAccess: string;
  handoff?: CollectionDraft;
  temporary: boolean;
  temporaryAllowed: boolean;
  onModeChange: (mode: string) => void;
  projectId: string;
  scopeId: string;
  kind: "route-diff" | "health-snapshot";
  request: Request;
  onHistory: () => void;
}) {
  const [initial, setInitial] = useState(handoff);
  useEffect(() => {
    if (
      initial &&
      (initial.project !== projectId || initial.scope !== scopeId || temporary)
    )
      setInitial(undefined);
  }, [projectId, scopeId, temporary, initial]);
  const [inputSource, setInputSource] = useState(
    kind === "health-snapshot" && !temporary ? "device" : "upload",
  );
  const [routeOrigins, setRouteOrigins] = useState<Record<string, string>>({
    before: "upload",
    after: "upload",
  });
  const [savedJobs, setSavedJobs] = useState<Record<string, string>>({
    before: "",
    after: "",
  });
  const [files, setFiles] = useState<Input[]>([]),
    [before, setBefore] = useState("none"),
    [after, setAfter] = useState("none");
  const [af, setAf] = useState("both"),
    [vrfs, setVrfs] = useState(""),
    [vrfMode, setVrfMode] = useState("all");
  const [profiles, setProfiles] = useState(["network-baseline-nxos"]),
    [preview, setPreview] = useState<any>(null);
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [accepted, setAccepted] = useState<any>(null),
    [ack, setAck] = useState(false),
    [showCli, setShowCli] = useState(false);
  const [purpose, setPurpose] = useState("inspection"),
    [beforeJob, setBeforeJob] = useState(""),
    [candidates, setCandidates] = useState<any[]>([]),
    [loadingBefore, setLoadingBefore] = useState(false);
  const candidateGeneration = useRef(0);
  const generation = useRef(0),
    key = useRef("");
  const resetPreview = () => {
    setPreview(null);
    setShowCli(false);
    setAck(false);
    key.current = "";
    setAccepted(null);
  };
  useEffect(() => {
    generation.current++;
    setFiles([]);
    setRouteOrigins({ before: "upload", after: "upload" });
    setSavedJobs({ before: "", after: "" });
    setPurpose("inspection");
    setBeforeJob("");
    setCandidates([]);
    setError("");
    setBusy(false);
    resetPreview();
    return () => {
      generation.current++;
    };
  }, [projectId, scopeId, kind, temporary, temporaryAllowed]);
  useEffect(() => {
    setInputSource(
      kind === "health-snapshot" && !temporary ? "device" : "upload",
    );
  }, [kind, temporary]);
  function chooseBefore(item: any) {
    setBeforeJob(item?.id || "");
    if (item) {
      setProfiles(item.profiles);
      setBefore(item.before_prefix);
    }
    resetPreview();
  }
  async function refreshBefore() {
    const ticket = ++candidateGeneration.current;
    setLoadingBefore(true);
    setError("");
    setCandidates([]);
    chooseBefore(null);
    try {
      const path = temporary ? "temporary-analysis" : `projects/${projectId}`;
      const query =
        !temporary && scopeId ? `?scope_id=${encodeURIComponent(scopeId)}` : "";
      const result = await request(`${path}/health-before-candidates${query}`);
      result.items = result.items.filter(
        (item: any) => !["device", "cli"].includes(item.input_source),
      );
      if (ticket === candidateGeneration.current) {
        setCandidates(result.items);
        chooseBefore(result.items[0]);
      }
    } catch (e) {
      if (ticket === candidateGeneration.current)
        setError((e as Error).message);
    } finally {
      if (ticket === candidateGeneration.current) setLoadingBefore(false);
    }
  }
  useEffect(() => {
    if (
      purpose === "after" &&
      kind === "health-snapshot" &&
      (temporary ? temporaryAllowed : projectId)
    ) {
      void refreshBefore();
    }
    return () => {
      candidateGeneration.current++;
    };
  }, [purpose, kind, projectId, scopeId, temporary, temporaryAllowed]);
  const selectedBefore = candidates.find((item) => item.id === beforeJob);
  const body = {
    kind,
    purpose: kind === "health-snapshot" ? purpose : "inspection",
    before_job:
      kind === "health-snapshot" && purpose === "after"
        ? beforeJob || null
        : null,
    scope_id: temporary ? null : scopeId || null,
    files,
    before_saved_job:
      kind === "route-diff" && routeOrigins.before === "saved"
        ? savedJobs.before || null
        : null,
    after_saved_job:
      kind === "route-diff" && routeOrigins.after === "saved"
        ? savedJobs.after || null
        : null,
    before_prefix: before,
    after_prefix: after,
    profiles,
    af,
    vrfs:
      vrfMode === "all"
        ? []
        : vrfs
            .split(",")
            .map((v) => v.trim())
            .filter(Boolean),
  };
  async function upload(side: string, chosen: FileList | null) {
    if (!chosen?.length || busy) return;
    const ticket = generation.current;
    setBusy(true);
    setError("");
    resetPreview();
    try {
      const items: Input[] = [];
      for (const file of Array.from(chosen)) {
        if (!file.size || file.size > 1024 * 1024)
          throw Error("各 file は空でない 1 MiB 以内のログにしてください。");
        const bytes = new Uint8Array(await file.arrayBuffer());
        let binary = "";
        for (let i = 0; i < bytes.length; i += 8192)
          binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
        items.push({ name: file.name, side, content_base64: btoa(binary) });
      }
      const selected = new Map(
        files.filter((f) => f.side === side).map((f) => [f.name, f]),
      );
      items.forEach((f) => selected.set(f.name, f));
      const combined = [
        ...files.filter((f) => f.side !== side),
        ...selected.values(),
      ];
      if (
        combined.length > 20 ||
        combined.reduce((n, f) => n + atob(f.content_base64).length, 0) >
          4 * 1024 * 1024
      )
        throw Error("合計 20 file、4 MiB 以内にしてください。");
      if (ticket === generation.current) setFiles(combined);
    } catch (e) {
      if (ticket === generation.current) {
        setError((e as Error).message);
      }
    } finally {
      if (ticket === generation.current) setBusy(false);
    }
  }
  async function act(start = false) {
    const ticket = generation.current;
    setBusy(true);
    setError("");
    try {
      if (start) {
        if (!key.current) key.current = crypto.randomUUID();
        const value = await request(
          `${temporary ? "temporary-analysis" : `projects/${projectId}`}/offline-jobs`,
          {
            ...body,
            confirmation: preview.confirmation,
            request_key: key.current,
          },
        );
        if (ticket === generation.current) {
          setAccepted(value);
          setFiles([]);
          setPreview(null);
        }
      } else {
        const value = await request(
          `${temporary ? "temporary-analysis" : `projects/${projectId}`}/offline-preview`,
          body,
        );
        if (ticket === generation.current) {
          setPreview(value);
          setAck(false);
          key.current = "";
        }
      }
    } catch (e) {
      if (ticket === generation.current) setError((e as Error).message);
    } finally {
      if (ticket === generation.current) setBusy(false);
    }
  }
  const sides = kind === "route-diff" ? ["before", "after"] : ["input"];
  const ready =
    sides.every((side) =>
      routeOrigins[side] === "saved"
        ? !!savedJobs[side]
        : files.some((f) => f.side === side),
    ) &&
    (kind !== "route-diff" || vrfMode === "all" || body.vrfs.length > 0) &&
    (kind !== "health-snapshot" ||
      (profiles.length > 0 &&
        (purpose !== "after" || (!!beforeJob && !loadingBefore))));
  return (
    <Card className="offline-analysis">
      <CardBody>
        <Title headingLevel="h1">
          {kind === "route-diff"
            ? "経路比較（Route Diff）"
            : "収集・正常性確認"}
        </Title>
        {inputSource !== "device" && (
          <p>
            {kind === "route-diff"
              ? "保存済み収集結果またはアップロードした NX-OS ログを比較します。"
              : "保存した NX-OS ログをアップロードして解析します。"}
            機器への接続は行いません。
            {temporary
              ? "Project への登録は不要です。prompt からホスト名を識別します。"
              : "ホスト名は選択範囲の公開台帳と完全一致させてください。"}
          </p>
        )}
        {kind === "health-snapshot" && (
          <section className="offline-options" aria-label="データの入力方法">
            <Title headingLevel="h2">データの入力方法</Title>
            <div className="health-input-methods">
              <Radio
                id="health-source-collect"
                name="health-source"
                label="機器から収集"
                description="選択 Fabric の機器へ SSH 接続して収集します。"
                isChecked={inputSource === "device"}
                isDisabled={busy}
                onChange={() => {
                  generation.current++;
                  resetPreview();
                  setFiles([]);
                  setInputSource("device");
                  onModeChange("project");
                }}
              />
              <Radio
                id="health-source-upload"
                name="health-source"
                label="取得済みログをアップロード"
                description="外部取得ログを解析・判定します。機器への接続なし。"
                isChecked={inputSource === "upload"}
                isDisabled={busy}
                onChange={() => { setInitial(undefined); setInputSource("upload"); }}
              />
            </div>
          </section>
        )}
        {inputSource === "device" ? (
          <DeviceCollection
            handoff={
              initial?.project === projectId && initial.scope === scopeId && !temporary
                ? initial
                : undefined
            }
            administrator={administrator}
            access={deviceAccess}
            key={`${projectId}-${scopeId}`}
            projectId={projectId}
            scopeId={scopeId}
            request={request}
            onHistory={onHistory}
          />
        ) : (
          <>
            <FormGroup label="利用方法" fieldId="offline-mode">
              <FormSelect
                id="offline-mode"
                aria-label="利用方法"
                value={temporary ? "temporary" : "project"}
                isDisabled={busy}
                onChange={(_, v) => onModeChange(v)}
              >
                <FormSelectOption
                  value="project"
                  label="Project に関連付ける"
                />
                <FormSelectOption
                  value="temporary"
                  label="一時解析（Project 不要）"
                />
              </FormSelect>
            </FormGroup>
            {temporary && (
              <p>
                本人の専用領域で解析し、原本・結果は終了後 7
                日間保存します。未実行の入力確認データも保存から 7
                日後に削除します。結果の取得または手動削除が可能です。
              </p>
            )}
            {temporary && !temporaryAllowed ? (
              <Alert
                isInline
                variant="warning"
                title="一時解析の利用許可がありません。利用者管理で許可してください。"
              />
            ) : !temporary && !projectId ? (
              <p>Project を選択してください。</p>
            ) : (
              <>
                <details className="offline-input" open={!accepted}>
                  <summary>
                    {kind === "route-diff"
                      ? "比較対象を選択"
                      : "目的・profile・入力ログ"}
                  </summary>
                  <p>
                    入力確認時に原本と解析用の設定をサーバーへ保存します。
                    {temporary
                      ? "原本・結果は本人だけが閲覧できます。既存 Project の情報は参照・更新しません。"
                      : "機密情報を含む可能性があるため、対象機器の機密情報閲覧権限が必要です。"}
                  </p>
                  {kind === "health-snapshot" && (
                    <section
                      className="offline-options"
                      aria-label="正常性確認の条件"
                    >
                      <FormGroup label="確認の目的" fieldId="health-purpose">
                        <FormSelect
                          id="health-purpose"
                          aria-label="確認の目的"
                          aria-describedby="health-purpose-help"
                          value={purpose}
                          isDisabled={busy}
                          onChange={(_, value) => {
                            setPurpose(value);
                            setFiles([]);
                            setError("");
                            resetPreview();
                          }}
                        >
                          <FormSelectOption
                            value="inspection"
                            label="現在の状態を確認する（inspection）"
                          />
                          <FormSelectOption
                            value="before"
                            label="変更前の状態を取得する（before）"
                          />
                          <FormSelectOption
                            value="after"
                            label="変更後の状態を取得して比較する（after）"
                          />
                        </FormSelect>
                        <p id="health-purpose-help" className="offline-hint">
                          現状確認は単体判定、before は変更前の記録、after
                          は選択した before との前後比較です。
                          目的を変更した場合はログを選び直してください。
                        </p>
                      </FormGroup>
                      {purpose === "after" && (
                        <section aria-label="比較元の before">
                          <Title headingLevel="h2">比較元の before</Title>
                          <p className="offline-hint">
                            同じ機器範囲・台帳版の公開済み before
                            から、完了が最も新しいものを初期選択します。一時解析では本人の有効期限内の
                            before だけが対象です。
                          </p>
                          <FormGroup
                            label="比較元 before"
                            fieldId="health-before-job"
                          >
                            <FormSelect
                              id="health-before-job"
                              aria-label="比較元 before"
                              value={beforeJob}
                              isDisabled={
                                busy || loadingBefore || !candidates.length
                              }
                              onChange={(_, value) => {
                                chooseBefore(
                                  candidates.find((item) => item.id === value),
                                );
                                setFiles([]);
                              }}
                            >
                              {!candidates.length && (
                                <FormSelectOption
                                  value=""
                                  label={
                                    loadingBefore
                                      ? "候補を確認中"
                                      : "比較可能な before がありません"
                                  }
                                />
                              )}
                              {candidates.map((item) => (
                                <FormSelectOption
                                  key={item.id}
                                  value={item.id}
                                  label={`${new Date(item.completed_at).toLocaleString()} / ${item.id} / ${item.hosts.length} 台 / ${item.assessment}`}
                                />
                              ))}
                            </FormSelect>
                          </FormGroup>
                          <Button
                            variant="link"
                            isDisabled={busy || loadingBefore}
                            onClick={() => void refreshBefore()}
                          >
                            before 候補を更新
                          </Button>
                          {selectedBefore ? (
                            <div className="offline-hint">
                              <p>対象：{selectedBefore.hosts.join(", ")}</p>
                              <p>
                                継承 profile：
                                {selectedBefore.profiles.join(", ")} / 前処理：
                                {selectedBefore.before_prefix}
                              </p>
                              <p>
                                比較元 job：{selectedBefore.id} / Change ID：
                                {selectedBefore.change_id}
                              </p>
                              {selectedBefore.expires_at && (
                                <p>
                                  比較元の保存期限：
                                  {new Date(
                                    selectedBefore.expires_at,
                                  ).toLocaleString()}
                                </p>
                              )}
                              <p>
                                対象機器・profile・前処理は before
                                の固定条件を継承します。ログは全対象分を指定してください。
                              </p>
                            </div>
                          ) : (
                            !loadingBefore && (
                              <p>
                                変更前のログで before
                                を実行してください。inspection
                                の結果は比較元に使用しません。
                              </p>
                            )
                          )}
                        </section>
                      )}
                      <fieldset
                        disabled={busy || purpose === "after"}
                        className="health-profiles"
                      >
                        <legend>正常性確認 profile</legend>
                        <p className="offline-hint">
                          複数選択できます。一覧の上から順に適用します。
                        </p>
                        {healthProfiles
                          .filter((p) => p.id !== "network-baseline-eos")
                          .map((p) => (
                            <Checkbox
                              key={p.id}
                              id={`profile-${p.id}`}
                              label={p.id}
                              description={
                                <>
                                  <strong>{p.title}</strong>
                                  <br />
                                  {p.description}
                                </>
                              }
                              isChecked={profiles.includes(p.id)}
                              onChange={(_, yes) => {
                                setProfiles((old) =>
                                  healthProfiles
                                    .filter((item) =>
                                      item.id === p.id
                                        ? yes
                                        : old.includes(item.id),
                                    )
                                    .map((item) => item.id),
                                );
                                resetPreview();
                              }}
                            />
                          ))}
                      </fieldset>
                      <p className="offline-hint" role="status">
                        選択中：{profiles.length} profile。1
                        つ以上選択してください。 role/function
                        の定義連携は未対応のため、関連判定が UNKNOWN
                        になる場合があります。
                      </p>
                    </section>
                  )}
                  <div
                    className={`offline-sources ${kind === "route-diff" ? "offline-sources-pair" : ""}`}
                  >
                    {sides.map((side) => {
                      const selected = files.filter((f) => f.side === side);
                      const title =
                        side === "input"
                          ? "外部取得ログ"
                          : side === "before"
                            ? "比較元 A（before）"
                            : "比較先 B（after）";
                      return (
                        <section
                          className="offline-source"
                          key={side}
                          aria-label={title}
                        >
                          <Title headingLevel="h2">{title}</Title>
                          {kind === "route-diff" && (
                            <FormGroup
                              label="入力方法"
                              fieldId={`origin-${side}`}
                            >
                              <FormSelect
                                id={`origin-${side}`}
                                aria-label={`${title} の入力方法`}
                                value={routeOrigins[side]}
                                isDisabled={busy}
                                onChange={(_, value) => {
                                  setRouteOrigins({
                                    ...routeOrigins,
                                    [side]: value,
                                  });
                                  setSavedJobs({ ...savedJobs, [side]: "" });
                                  setFiles((old) =>
                                    old.filter((file) => file.side !== side),
                                  );
                                  side === "before"
                                    ? setBefore("none")
                                    : setAfter("none");
                                  resetPreview();
                                }}
                              >
                                <FormSelectOption
                                  value="upload"
                                  label="ログをアップロード"
                                />
                                <FormSelectOption
                                  value="saved"
                                  label="収集済みデータ"
                                  isDisabled={temporary || !projectId}
                                />
                              </FormSelect>
                            </FormGroup>
                          )}
                          {kind === "health-snapshot" && (
                            <details className="health-log-example">
                              <summary>入力ログの記載例</summary>
                              <p>
                                prompt・ホスト名・実行コマンドを含むログを指定してください。Config
                                単体は対象外です。
                              </p>
                              <pre>
                                {
                                  "leaf01# show version\nCisco Nexus Operating System (NX-OS) Software\n...\nleaf01# show running-config\nhostname leaf01\n..."
                                }
                              </pre>
                              <p>
                                架空の抜粋です。選択 profile
                                の判定に必要なコマンドの出力も含めてください。
                              </p>
                            </details>
                          )}
                          {routeOrigins[side] === "saved" ? (
                            <SavedRoutePicker
                              key={side + projectId + scopeId}
                              project={projectId}
                              scope={scopeId}
                              value={savedJobs[side]}
                              label={title}
                              disabled={busy}
                              request={request}
                              onChange={(value) => {
                                setSavedJobs({ ...savedJobs, [side]: value });
                                resetPreview();
                              }}
                            />
                          ) : (
                            <>
                              <div
                                className="offline-upload"
                                onDragOver={(e) => e.preventDefault()}
                                onDrop={(e) => {
                                  e.preventDefault();
                                  void upload(side, e.dataTransfer.files);
                                }}
                              >
                                <input
                                  id={`offline-${side}`}
                                  className="offline-file-input"
                                  type="file"
                                  accept=".log,.txt"
                                  multiple
                                  disabled={busy}
                                  aria-label={`${title} のログファイル`}
                                  onChange={(e) => {
                                    void upload(side, e.target.files);
                                    e.target.value = "";
                                  }}
                                />
                                <Button
                                  variant="secondary"
                                  isDisabled={busy}
                                  onClick={() =>
                                    document
                                      .getElementById(`offline-${side}`)
                                      ?.click()
                                  }
                                >
                                  ログファイルを追加
                                </Button>
                                <p>または、ここにファイルをドロップ</p>
                                <p className="offline-hint">
                                  prompt 付き UTF-8 の TXT／LOG（複数選択可）
                                </p>
                              </div>
                              <div className="offline-selected">
                                <p>
                                  {selected.length
                                    ? `選択済み：${selected.length} ファイル`
                                    : "ファイル未選択"}
                                </p>
                                <ul className="offline-file-list">
                                  {selected.map((f) => (
                                    <li key={f.name}>
                                      <span>
                                        <span>{f.name}</span>
                                        <small>
                                          {Math.ceil(
                                            atob(f.content_base64).length /
                                              1024,
                                          )}{" "}
                                          KiB
                                        </small>
                                      </span>
                                      <Button
                                        variant="link"
                                        isDisabled={busy}
                                        aria-label={`${title} の ${f.name} を削除`}
                                        onClick={() => {
                                          setFiles((old) =>
                                            old.filter((v) => v !== f),
                                          );
                                          resetPreview();
                                          setError("");
                                        }}
                                      >
                                        削除
                                      </Button>
                                    </li>
                                  ))}
                                </ul>
                              </div>
                              <FormGroup
                                label="行頭タイムスタンプの除去"
                                fieldId={`prefix-${side}`}
                              >
                                <FormSelect
                                  id={`prefix-${side}`}
                                  aria-label={`${side} の前処理`}
                                  isDisabled={
                                    busy ||
                                    (kind === "health-snapshot" &&
                                      purpose === "after")
                                  }
                                  value={side === "after" ? after : before}
                                  onChange={(_, value) => {
                                    side === "after"
                                      ? setAfter(value)
                                      : setBefore(value);
                                    resetPreview();
                                  }}
                                >
                                  {modes.map(([value, label]) => (
                                    <FormSelectOption
                                      key={value}
                                      value={value}
                                      label={label}
                                    />
                                  ))}
                                </FormSelect>
                              </FormGroup>
                            </>
                          )}
                        </section>
                      );
                    })}
                  </div>
                  <div className="offline-input-actions">
                    <p className="offline-hint">
                      アップロードは各 1 MiB、全体で 20 ファイル・4 MiB
                      まで。同じ側の同名ファイルは差し替えます。
                    </p>
                    {kind === "route-diff" && (
                      <Button
                        variant="secondary"
                        isDisabled={
                          busy ||
                          (!files.length &&
                            !savedJobs.before &&
                            !savedJobs.after) ||
                          !!accepted
                        }
                        onClick={() => {
                          setFiles((old) =>
                            old.map((f) => ({
                              ...f,
                              side: f.side === "before" ? "after" : "before",
                            })),
                          );
                          setRouteOrigins({
                            before: routeOrigins.after,
                            after: routeOrigins.before,
                          });
                          setSavedJobs({
                            before: savedJobs.after,
                            after: savedJobs.before,
                          });
                          setBefore(after);
                          setAfter(before);
                          resetPreview();
                          setError("");
                        }}
                      >
                        A / B を入れ替え
                      </Button>
                    )}
                  </div>
                  {kind === "route-diff" && (
                    <section className="offline-options" aria-label="比較範囲">
                      <Title headingLevel="h2">比較範囲</Title>
                      <div className="offline-options-grid">
                        <FormGroup
                          label="アドレスファミリー（AF）"
                          fieldId="offline-af"
                        >
                          <FormSelect
                            id="offline-af"
                            aria-label="比較対象 AF"
                            value={af}
                            isDisabled={busy}
                            onChange={(_, v) => {
                              setAf(v);
                              resetPreview();
                            }}
                          >
                            <FormSelectOption
                              value="both"
                              label="IPv4 / IPv6"
                            />
                            <FormSelectOption value="ipv4" label="IPv4" />
                            <FormSelectOption value="ipv6" label="IPv6" />
                          </FormSelect>
                        </FormGroup>
                        <FormGroup
                          label="VRF（経路表）"
                          fieldId="offline-vrf-mode"
                        >
                          <FormSelect
                            id="offline-vrf-mode"
                            aria-label="比較対象 VRF"
                            value={vrfMode}
                            isDisabled={busy}
                            onChange={(_, v) => {
                              setVrfMode(v);
                              resetPreview();
                            }}
                          >
                            <FormSelectOption
                              value="all"
                              label="すべての VRF（ログ内）"
                            />
                            <FormSelectOption
                              value="selected"
                              label="VRF を指定"
                            />
                          </FormSelect>
                        </FormGroup>
                      </div>
                      {vrfMode === "selected" && (
                        <FormGroup
                          label="VRF 名"
                          fieldId="offline-vrfs"
                          isRequired
                        >
                          <TextInput
                            id="offline-vrfs"
                            aria-label="VRF 名"
                            aria-describedby="offline-vrf-help"
                            value={vrfs}
                            isDisabled={busy}
                            isRequired
                            onChange={(_, v) => {
                              setVrfs(v);
                              resetPreview();
                            }}
                          />
                          <p id="offline-vrf-help" className="offline-hint">
                            例：default, TENANT-A。ログ内の VRF
                            名と完全一致させ、複数はカンマで区切ってください。
                          </p>
                        </FormGroup>
                      )}
                      <p className="offline-hint">
                        VRF は機器内の独立した経路表です。既定ではログ内の全 VRF
                        を比較します。未取得の AF／VRF
                        の経路を補完する指定ではありません。
                      </p>
                    </section>
                  )}
                  {(before === "leading-bracket" ||
                    after === "leading-bracket") && (
                    <Alert
                      isInline
                      variant="warning"
                      title="機器本文の角括弧も除去され得ます。端末が付加した行頭の文字列であることを確認してください。"
                    />
                  )}
                  {error && <Alert isInline variant="danger" title={error} />}
                  <Button
                    variant="secondary"
                    isDisabled={busy || !ready || !!accepted}
                    isLoading={busy}
                    onClick={() => void act()}
                  >
                    入力と対象を確認
                  </Button>
                  {!preview && !accepted && (
                    <div className="offline-cli-help">
                      <Button
                        variant="link"
                        isDisabled
                        aria-describedby="offline-cli-help"
                      >
                        同等の CLI
                      </Button>
                      <p id="offline-cli-help" className="offline-hint">
                        ログと条件を指定して「入力と対象を確認」を押すと、「解析を実行」の下から表示・コピーできます。
                        入力確認でサーバー上のログ保存先を確定します。解析の実行は不要です。
                      </p>
                    </div>
                  )}
                  {preview && (
                    <section aria-label="解析実行の確認">
                      <Title headingLevel="h2">対象と固定条件</Title>
                      <p>
                        対象: {preview.hosts.join(", ")} /{" "}
                        {temporary
                          ? "Project 未使用（管理 IP・role/function は未登録）"
                          : `台帳版: ${preview.inventory_revision}`}
                      </p>
                      {preview.saved_sources?.map((source: any) => (
                        <p key={source.side}>
                          保存済み {source.side}: {source.id} ／{" "}
                          {source.purpose} ／ 完了日時 {source.completed_at}
                          。この世代を固定コピーして使用します。
                        </p>
                      ))}
                      {preview.before && (
                        <p>
                          比較元 before：{preview.before.id} /{" "}
                          {preview.before.change_id}。元の before
                          を保持し、独立したコピーで比較します。
                        </p>
                      )}
                      {preview.expires_at && (
                        <p>
                          準備入力の保存期限：
                          {new Date(preview.expires_at).toLocaleString()}。同等
                          CLI は期限・手動削除後には利用できません。
                        </p>
                      )}
                      <p>
                        実行前の空き容量確認目安:{" "}
                        {Math.ceil(preview.estimated_bytes / 1024 ** 2)} MiB
                      </p>
                      <table className="account-table">
                        <thead>
                          <tr>
                            <th>ログ</th>
                            <th>側</th>
                            <th>方式</th>
                            <th>除去行数</th>
                            <th>SHA-256</th>
                          </tr>
                        </thead>
                        <tbody>
                          {preview.files.map((f: any) => (
                            <tr key={f.id}>
                              <td>{f.name}</td>
                              <td>{f.side}</td>
                              <td>{f.mode}</td>
                              <td>{f.removed_lines}</td>
                              <td style={{ overflowWrap: "anywhere" }}>
                                {f.sha256}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                      {preview.files.map((f: any) => (
                        <details key={f.id}>
                          <summary>
                            {f.name}: 前処理の確認（先頭 10 行・最大 4,096
                            文字）
                          </summary>
                          <p>原本</p>
                          <pre>{f.original_preview}</pre>
                          <p>解析用</p>
                          <pre>{f.processed_preview}</pre>
                        </details>
                      ))}
                      <Checkbox
                        id="offline-ack"
                        label="対象機器・前処理方式と、原本を保存することを確認しました"
                        isChecked={ack}
                        onChange={(_, yes) => setAck(yes)}
                      />
                      <Button
                        isDisabled={!ack || busy}
                        onClick={() => void act(true)}
                      >
                        解析を実行
                      </Button>
                      <div>
                        <Button
                          variant="link"
                          aria-expanded={showCli}
                          onClick={() => setShowCli(!showCli)}
                        >
                          同等の CLI
                        </Button>
                        {showCli && (
                          <section aria-label="実行前の同等 CLI">
                            <p>
                              実行サーバー上の作業場所:{" "}
                              <code>{preview.cli_directory}</code>
                            </p>
                            <p>
                              入力確認で保存済みのログ:{" "}
                              <code>{preview.cli_input_directory}</code>
                              。同じサーバーで実行できます。
                              {purpose === "after"
                                ? "比較元の独立コピーを使用する、一度の実行用コマンドです。完了済み phase は上書きしません。"
                                : "出力先が既に存在する場合は新しいパスに変更してください。"}
                            </p>
                            <CliCode
                              code={preview.cli}
                              label="実行前 CLI コマンド"
                            />
                          </section>
                        )}
                      </div>
                    </section>
                  )}
                </details>
                {accepted && (
                  <>
                    <Alert
                      isInline
                      variant="success"
                      title={`受付済み: ${accepted.id}`}
                    />
                    <p>
                      この画面で進捗と結果を確認できます。ブラウザーを閉じても実行は続き、後から実行履歴で再確認できます。
                    </p>
                    <InlineJob
                      key={accepted.id}
                      ident={accepted.id}
                      request={request}
                    />
                    <Button onClick={onHistory}>実行履歴を開く</Button>
                  </>
                )}
              </>
            )}
          </>
        )}
      </CardBody>
    </Card>
  );
}

export function OfflineResult({
  ident,
  request,
  job,
  hideOperations = false,
}: {
  job?: { id: string; kind: string; input_source: string; purpose?: string; project_id?: string; temporary?: boolean };
  hideOperations?: boolean;
  ident: string;
  request: Request;
}) {
  const [value, setValue] = useState<any>(null),
    [error, setError] = useState(""),
    [raw, setRaw] = useState("");
  const [planStatus, setPlanStatus] = useState<any>(null);
  const inspectionProject = job?.id === ident && job.kind === "health-snapshot" &&
    job.input_source === "device" && job.purpose === "inspection" && !job.temporary
    ? job.project_id : undefined;
  const inspectionIndex=useVerdicts(inspectionProject?[job]:[],inspectionProject||"","",request);
  async function refreshPlanStatus() {
    const ticket = generation.current;
    try {
      const v = await request(`jobs/${ident}`);
      if (ticket === generation.current) setPlanStatus(v.overlay_work_status);
    } catch {
      if (ticket === generation.current)
        setPlanStatus({ state: "unavailable" });
    }
  }
  const [filter, setFilter] = useState(""),
    [cli, setCli] = useState(false);
  const generation = useRef(0);
  useEffect(() => {
    const ticket = ++generation.current;
    setValue(null);
    setRaw("");
    setPlanStatus(null);
    setError("");
    setCli(false);
    setFilter("");
    void request(`jobs/${ident}/artifacts?paged=true`)
      .then((v) => {
        if (ticket === generation.current) {
          setValue(v);
          if (v.kind === "overlay-plan") void refreshPlanStatus();
        }
      })
      .catch((e) => {
        if (ticket === generation.current) setError(e.message);
      });
    return () => {
      generation.current++;
    };
  }, [ident]);
  async function artifact(file: any, download: boolean) {
    const ticket = generation.current;
    setError("");
    setRaw("");
    try {
      if (download) {
        await downloadFile(request, `jobs/${ident}/artifacts/${file.id}`);
        return;
      }
      const response = await request(
        `jobs/${ident}/artifacts/${file.id}${download ? "?download=true" : ""}`,
      );
      if (ticket !== generation.current) return;
      const bytes = Uint8Array.from(atob(response.content_base64), (c) =>
        c.charCodeAt(0),
      );
      if (!download) {
        setRaw(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
        return;
      }
      const url = URL.createObjectURL(
        new Blob([bytes], { type: "application/octet-stream" }),
      );
      const link = document.createElement("a");
      link.href = url;
      link.download = response.filename;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      if (ticket === generation.current) {
        setRaw("");
        setError((e as Error).message);
      }
    }
  }
  if (!value)
    return error ? (
      <Alert isInline variant="danger" title={error} />
    ) : (
      <p role="status">実行結果を読み込み中…</p>
    );
  if (["clab-image-load", "clab-image-load-observe"].includes(value?.kind))
    return <ClabImageInstallResult value={value} />;
  if (value?.kind === "clab-image-load-preview")
    return <ClabImagePreviewResult value={value} />;
  if (value?.kind === "overlay-plan") {
    const planFile = value.files.find((f: any) =>
      f.path.endsWith("/plan/execution-plan.json"),
    );
    const root = value.data.preparation_only
      ? planFile?.path.split("preparation/")[0]
      : planFile?.path.slice(0, -"plan/execution-plan.json".length);
    const configActions = (host: string, path: string, title: string) => {
      const file =
        root && path && value.files.find((f: any) => f.path === root + path);
      return file ? (
        <>
          <Button
            variant="link"
            aria-label={`${host} ${title}を表示`}
            onClick={() => void artifact(file, false)}
          >
            表示
          </Button>
          <Button
            variant="link"
            aria-label={`${host} ${title}をダウンロード`}
            onClick={() => void artifact(file, true)}
          >
            ダウンロード
          </Button>
        </>
      ) : (
        "生成なし"
      );
    };
    return (
      <section aria-label="Overlay 計画の結果">
        <Title headingLevel="h2">Overlay 計画の結果</Title>
        <p>変更 ID：{value.data.change_id}</p>
        <p>
          現在の作業状態：{overlayPlanStatus(planStatus)}
          <Button variant="link" onClick={() => void refreshPlanStatus()}>
            作業状態を更新
          </Button>
        </p>
        <p>
          計画作成時の検証区分：
          {value.data.preparation_only
            ? "準備計画（PLAN_ONLY）"
            : value.data.capability_level || value.data.result}
        </p>
        {value.data.warnings
          ?.filter((w: any) => w.code === "BEFORE_FAIL_ACKNOWLEDGED")
          .map((w: any, i: number) => (
            <Alert key={i} isInline variant="warning" title={w.message}>
              理由：{w.acknowledgement?.reason} ／ 確認者：
              {w.acknowledgement?.actor}
            </Alert>
          ))}
        <p>
          検証区分は計画作成時の記録です。作業の完了・未完了を示すものではありません。
        </p>
        {value.data.capability_level === "PLAN_ONLY" &&
          !["rollback_closed", "completed", "cancelled"].includes(
            planStatus?.state,
          ) && (
            <Alert
              isInline
              variant="warning"
              title={
                value.data.preparation_only
                  ? "実機への投入は作業前チェック後です"
                  : "未検証の機種・OS・機能を含む計画（PLAN_ONLY）"
              }
            >
              {value.data.preparation_only
                ? "保存済みデータから事前承認できます。投入前に新しい before で再計画し、差分・競合・Capability を確認します。"
                : "機種・OS・機能の投入検証が未登録です。承認・作業前チェックで、生成 Config と切り戻し手順を確認してください。必要な権限と固定成果物を確認できる場合は、明示確認して継続できます。"}
            </Alert>
          )}
        {value.data.result === "CONFLICT" && (
          <Alert
            isInline
            variant="danger"
            title="設定の競合があります。計画は投入できません。"
          />
        )}
        <table className="account-table">
          <thead>
            <tr>
              <th>機器</th>
              <th>作成時の機器別計画結果</th>
              <th>投入 Config</th>
              <th>切り戻し Config</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(value.data.devices || {}).map(
              ([host, item]: [string, any]) => (
                <tr key={host}>
                  <td>{host}</td>
                  <td>{item.status}</td>
                  <td>
                    {configActions(host, item.forward_config, "投入 Config")}
                  </td>
                  <td>
                    {configActions(
                      host,
                      item.forward_config
                        ? item.forward_config.replace(
                            "generated-config/",
                            "rollback-config/",
                          )
                        : "",
                      "切り戻し Config",
                    )}
                  </td>
                </tr>
              ),
            )}
          </tbody>
        </table>
        <p>
          承認・機器への投入とは別の結果です。Capability と生成 Config
          を確認してください。
        </p>
        <details>
          <summary>表示ソースデータ・計画の根拠</summary>
          {value.files
            .filter((f: any) => f.path.includes("/plan/"))
            .map((f: any) => (
              <div key={f.id}>
                {f.path}{" "}
                <Button variant="link" onClick={() => void artifact(f, false)}>
                  表示
                </Button>{" "}
                <Button variant="link" onClick={() => void artifact(f, true)}>
                  ダウンロード
                </Button>
              </div>
            ))}
        </details>
        {error && <Alert isInline variant="danger" title={error} />}{" "}
        {raw && <pre>{raw}</pre>}
        {value.cli && <CliCode code={value.cli} label="同等の CLI" />}
        {!value.data.preparation_only &&
          value.files
            .filter((f: any) =>
              f.path.endsWith("/plan/preparation-comparison.json"),
            )
            .map((f: any) => (
              <OverlayPreparationComparison
                key={f.id}
                ident={ident}
                file={f}
                request={request}
              />
            ))}
        {!hideOperations &&
          planStatus &&
          planStatus.state !== "unavailable" && (
            <OverlayOperation
              ident={planStatus?.plan_job || ident}
              request={request}
              onChanged={() => void refreshPlanStatus()}
            />
          )}
      </section>
    );
  }
  if (value?.kind === "evidence-import")
    return <EvidenceImportResult value={value} ident={ident} project={job?.id===ident?job.project_id:undefined} />;
  if (value?.kind === "managed-change") {
    const label = (
      {
        apply: "投入",
        save: "設定保存",
        rollback: "rollback",
        "save-rollback": "復旧後保存",
      } as Record<string, string>
    )[value.action || "apply"];
    const result = value.data?.status?.result;
    return (
      <section aria-label={`Overlay ${label}の結果`}>
        <Title headingLevel="h2">Overlay {label}の結果</Title>
        <p>
          Change ID：{value.data?.metadata?.change_id} ／ 状態：
          {value.data?.status?.result}
        </p>
        {["APPLIED_PENDING_HEALTH", "ROLLED_BACK_PENDING_HEALTH"].includes(
          result,
        ) && (
          <Alert
            isInline
            variant="warning"
            title="正常性確認・保存は未完了です"
          >
            操作の応答だけで正常と判断せず、固定 before
            との正常性確認を行ってください。
          </Alert>
        )}
        {["APPLIED_AND_VERIFIED", "ROLLED_BACK_AND_SAVED"].includes(result) && (
          <Alert
            isInline
            variant="success"
            title="正常性確認後の設定保存が完了しました"
          />
        )}
        <table className="account-table">
          <thead>
            <tr>
              <th>機器</th>
              <th>操作状態</th>
              <th>確認できた command 数</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(value.data?.status?.devices || {}).map(
              ([host, entry]: [string, any]) => (
                <tr key={host}>
                  <td>{host}</td>
                  <td>{entry.status}</td>
                  <td>
                    {entry.commands
                      ? `${entry.commands.filter((c: any) => c.status === "SUCCESS").length} / ${entry.commands.length}`
                      : "—"}
                  </td>
                </tr>
              ),
            )}
          </tbody>
        </table>
        {value.data?.status?.first_failure && (
          <Alert
            isInline
            variant="danger"
            title={String(
              value.data.status.first_failure.message ||
                "操作を停止しました。実機状態を確認してください。",
            )}
          />
        )}
      </section>
    );
  }
  if (value?.kind === "direct-change")
    return (
      <section aria-label="直接投入・保存の結果">
        <Title headingLevel="h2">
          {value.data?.action === "save"
            ? "設定保存"
            : value.data?.automatic_save
              ? "直接投入・投入後保存"
              : "直接投入"}
          の結果
        </Title>
        <p>状態：{value.data?.status}</p>
        <table className="account-table">
          <thead>
            <tr>
              <th>機器</th>
              {value.data?.automatic_save && (
                <>
                  <th>投入</th>
                  <th>保存</th>
                </>
              )}
              <th>状態</th>
              <th>最後の command</th>
              <th>確認事項</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(value.data?.hosts || {}).map(
              ([host, data]: [string, any]) => (
                <tr key={host}>
                  <td>{host}</td>
                  {value.data?.automatic_save && (
                    <>
                      <td>
                        {value.data.push_hosts?.[host]?.status || "NOT_STARTED"}
                      </td>
                      <td>
                        {value.data.save_hosts?.[host]?.status || "NOT_STARTED"}
                      </td>
                    </>
                  )}
                  <td>{data.status}</td>
                  <td>{data.last_command?.command || "送信なし"}</td>
                  <td>
                    {data.evidence?.error ||
                      (data.status === "UNKNOWN"
                        ? "応答を確認できません。機器状態を確認してください。"
                        : data.status === "NOT_STARTED"
                          ? "未実行"
                          : "—")}
                  </td>
                </tr>
              ),
            )}
          </tbody>
        </table>
        <p>
          {value.data?.automatic_save || value.data?.action === "save"
            ? "投入・保存の応答を示します。正常性確認は別の操作です。"
            : "この結果は送信応答です。正常性確認・設定保存は別の操作です。"}
        </p>
        {value.cli && (
          <details>
            <summary>同等の CLI</summary>
            <CliCode code={value.cli} label="直接投入・保存の同等 CLI" />
          </details>
        )}
      </section>
    );
  if (value?.kind === "support-create")
    return <SupportResult ident={ident} value={value} request={request} />;
  if (value?.kind === "evidence-create")
    return <EvidenceResult key={ident} ident={ident} sourceProject={job?.id===ident?job.project_id:undefined} value={value} request={request} />;
  if (value?.kind === "saved-logging")
    return (
      <LogDiagnosticResult ident={ident} value={value} request={request} />
    );
  if (value?.kind === "overlay-diagnostics")
    return (
      <OverlayDiagnosticResult ident={ident} value={value} request={request} />
    );
  const health = value?.kind === "health-snapshot";
  return (
    <section aria-label="オフライン解析結果">
      {error && <Alert isInline variant="danger" title={error} />}
      {value && (
        <>
          {!health && <Title headingLevel="h2">経路比較の結果</Title>}
          {value.archive_state === "failed" && (
            <Alert
              isInline
              variant="warning"
              title="ZIP を作成できませんでした。収集・解析結果と個別ファイルは利用できます。"
            >
              {value.archive_error}
            </Alert>
          )}
          {typeof value.source_bytes === "number" && (
            <p>
              圧縮前の対象データ：{(value.source_bytes / 1024 ** 2).toFixed(1)}{" "}
              MiB / ZIP：
              {value.archive_state === "failed"
                ? "未作成"
                : `${(value.archive_bytes / 1024 ** 2).toFixed(1)} MiB`}
            </p>
          )}
          {inspectionProject&&inspectionIndex?.items[ident]?.length ? <div><Verdict row={job} index={inspectionIndex}/>UNKNOWN は正常や差分なしを意味しません。</div>:<p>
            {inspectionProject ? "運用判定は Checklist で確認してください。除外前の判定: " : "判定: "}
            {value.fabric_results
              ? "Fabric 別の結果で確認してください"
              : health
                ? value.data.result
                : value.data.evaluation}
            。UNKNOWN は正常や差分なしを意味しません。
          </p>}
          {health && value.managed_health && (
            <Alert
              isInline
              variant={
                ["after_completed", "rolled_back_and_verified"].includes(
                  value.managed_health.state,
                )
                  ? "info"
                  : "warning"
              }
              title={
                value.purpose === "rollback"
                  ? "復旧検証の結果"
                  : "Overlay 変更後の判定"
              }
            >
              {value.purpose === "rollback" ? "復旧検証" : "Overlay 判定"}:{" "}
              {value.managed_health.overlay} ／ Operation:{" "}
              {value.managed_health.state}。
              保存は別操作です。正常性・復旧検証の条件を満たす場合のみ保存できます。
              詳細な判定根拠はダウンロードタブの{" "}
              {value.purpose === "rollback"
                ? "rollback/verification-checklist.md"
                : "overlay/health-result.json"}{" "}
              で確認できます。
            </Alert>
          )}
          {health && value.purpose === "before" && (
            <p>変更前の状態を記録した before の単体判定です。</p>
          )}
          {health && ["after", "rollback"].includes(value.purpose) && (
            <p>
              {value.purpose === "rollback"
                ? "復旧後と before の比較結果です。"
                : "前後比較の結果です。"}
              比較元 before：{value.before?.id} /{" "}
              {value.before?.change_id ||
                (value.before?.fabrics
                  ? Object.entries(value.before.fabrics)
                      .map(
                        ([id, ref]: [string, any]) =>
                          `${ref.name || id}: ${ref.change_id}`,
                      )
                      .join(" / ")
                  : "")}
            </p>
          )}
          {!health && <RouteViewer ident={ident} request={request} />}
          {health && (
            <HealthResult ident={ident} value={{ ...value, inspectionProject }} request={request} />
          )}
          <Button variant="link" onClick={() => setCli(!cli)}>
            同等の CLI
          </Button>
          {cli && (
            <>
              {!value.cli_message && (
                <p>
                  {["after", "rollback"].includes(value.purpose)
                    ? "実行時に使用した固定 before と Operation を参照するコマンドです。再実行は現在の Operation 状態の制約を受けます。画面の対象・状態を確認してください。"
                    : "実行サーバー上の固定入力を使用する例です。出力先には未使用のディレクトリ／change ID を指定して再実行してください。"}
                </p>
              )}
              {value.cli_message && <p>{value.cli_message}</p>}
              {value.cli && (
                <CliCode code={value.cli} label="結果の CLI コマンド" />
              )}
            </>
          )}
          {!health && (
            <>
              <Title headingLevel="h3">表示ソースデータ・成果物</Title>
              <p>
                機密情報を除去していない原本を含みます。HTML
                はダウンロードして開いてください。
              </p>
              <label htmlFor={`artifact-filter-${ident}`}>
                ファイル名で絞り込み
              </label>
              <input
                id={`artifact-filter-${ident}`}
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
              />
              <div className="account-table-scroll">
                <table className="account-table">
                  <thead>
                    <tr>
                      <th>表示ソースデータ</th>
                      <th>サイズ</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {value.files
                      .filter((f: any) =>
                        f.path.toLowerCase().includes(filter.toLowerCase()),
                      )
                      .map((f: any) => (
                        <tr key={f.id}>
                          <td>{f.path}</td>
                          <td>{f.size} bytes</td>
                          <td>
                            {!f.path.endsWith(".html") && (
                              <Button
                                variant="link"
                                onClick={() => void artifact(f, false)}
                              >
                                表示
                              </Button>
                            )}
                            <Button
                              variant="link"
                              onClick={() => void artifact(f, true)}
                            >
                              ダウンロード
                            </Button>
                          </td>
                        </tr>
                      ))}
                  </tbody>
                </table>
              </div>
              {raw && (
                <pre
                  aria-label="成果物の本文"
                  style={{
                    whiteSpace: "pre-wrap",
                    maxHeight: "40rem",
                    overflow: "auto",
                  }}
                >
                  {raw}
                </pre>
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}

export function CliCode({ code, label, copyLabel = "CLI をコピー", rows = 5 }: {
  code: string;
  label: string;
  copyLabel?: string;
  rows?: number;
}) {
  const input = useRef<HTMLTextAreaElement>(null);
  const [copied, setCopied] = useState(false);
  useEffect(() => setCopied(false), [code]);
  async function copy() {
    setCopied(false);
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
    } catch {
      input.current?.focus();
      input.current?.select();
      setCopied(document.execCommand("copy"));
    }
  }
  return (
    <div>
      <textarea
        ref={input}
        aria-label={label}
        readOnly
        value={code}
        rows={rows}
        style={{ width: "100%", fontFamily: "monospace" }}
      />
      <Button variant="secondary" onClick={() => void copy()}>
        {copyLabel}
      </Button>
      <span role="status">{copied ? "コピーしました" : ""}</span>
    </div>
  );
}

export function TemporaryData({
  job,
  request,
  onDeleted,
}: {
  job: any;
  request: Request;
  onDeleted: () => void;
}) {
  const [confirm, setConfirm] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  useEffect(() => {
    setConfirm(false);
    setError("");
  }, [job.id]);
  if (!job.temporary) return null;
  return (
    <section aria-label="一時解析の保持と削除">
      <p>
        {job.data_expired
          ? "一時解析データは期限切れ、または削除済みです。"
          : job.expires_at
            ? `保存期限：${new Date(job.expires_at).toLocaleString()}（終了後 7 日間）`
            : "原本・結果は終了後 7 日間保存します。"}
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {!job.data_expired &&
        !["queued", "running", "cancel_requested"].includes(job.state) && (
          <>
            <Button
              variant="link"
              isDisabled={busy}
              onClick={() => setConfirm(!confirm)}
            >
              一時解析データを削除
            </Button>
            {confirm && (
              <div>
                <p>
                  この解析の原本・結果を削除します。復旧できず、同等 CLI
                  からも利用できなくなります。必要な成果物は先にダウンロードしてください。
                </p>
                <Button
                  variant="danger"
                  isDisabled={busy}
                  onClick={async () => {
                    setBusy(true);
                    setError("");
                    try {
                      await request(`temporary-analysis/jobs/${job.id}/purge`, {
                        confirm_job: job.id,
                      });
                      setConfirm(false);
                      onDeleted();
                    } catch (e) {
                      setError((e as Error).message);
                    } finally {
                      setBusy(false);
                    }
                  }}
                >
                  削除を確定
                </Button>
                <Button
                  variant="link"
                  isDisabled={busy}
                  onClick={() => setConfirm(false)}
                >
                  戻る
                </Button>
              </div>
            )}
          </>
        )}
    </section>
  );
}

export function InlineJob({
  ident,
  request,
  onFinished,
  showResult = true,
}: {
  ident: string;
  request: Request;
  onFinished?: () => void;
  showResult?: boolean;
}) {
  const { job, setJob, error, setError, reconnecting } = useJobState(ident, request);
  const notified = useRef("");
  useEffect(() => {
    if (
      job &&
      ["succeeded", "failed", "cancelled", "unknown"].includes(job.state) &&
      notified.current !== ident
    ) {
      notified.current = ident;
      onFinished?.();
    }
  }, [ident, job?.state, onFinished]);
  const [reason, setReason] = useState(""),
    [busy, setBusy] = useState(false);
  const generation = useRef(0);
  useEffect(() => {
    generation.current++;
    return () => {
      generation.current++;
    };
  }, [ident]);
  async function action(download = false) {
    const ticket = generation.current;
    setBusy(true);
    setError("");
    try {
      if (download) {
        await downloadFile(request, `jobs/${ident}/download`);
        return;
      }
      const value = await request(
        `jobs/${ident}/${download ? "download" : "cancel"}`,
        download ? undefined : { reason },
      );
      if (ticket !== generation.current) return;
      if (download) {
        const url = URL.createObjectURL(
          new Blob(
            [
              Uint8Array.from(atob(value.content_base64), (c) =>
                c.charCodeAt(0),
              ),
            ],
            { type: "application/zip" },
          ),
        );
        const a = document.createElement("a");
        a.href = url;
        a.download = value.filename;
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      } else setJob((previous: any) => ({ ...previous, ...value }));
    } catch (e) {
      if (ticket === generation.current) {
        setJob(null);
        setError((e as Error).message);
      }
    } finally {
      if (ticket === generation.current) setBusy(false);
    }
  }
  const labels: Record<string, string> = {
    queued: "待機中",
    running: "実行中",
    cancel_requested: "停止要求済み",
    succeeded: "完了",
    failed: "失敗",
    cancelled: "取消済み",
    unknown: "要確認",
  };
  return (
    <section aria-label="今回の実行結果">
      {error && <Alert isInline variant="danger" title={error} />}
      {job && (
        <>
          <JobProgress job={job} label={labels[job.state] || job.state}>
            {["queued", "running"].includes(job.state) && (
              <>
                <label>
                  中断理由
                  <input
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                  />
                </label>
                <Button
                  isDisabled={busy || !reason.trim()}
                  onClick={() => void action()}
                >
                  中断する
                </Button>
              </>
            )}
            {job.id === ident && job.kind === "health-snapshot" &&
              job.input_source === "device" && job.purpose === "inspection" &&
              ["queued", "running"].includes(job.state) && (
                <Waiting id={ident} target="collection" paused={reconnecting} />
              )}
          </JobProgress>
          {job.input_source === "device" && (
            <JobConsole ident={ident} request={request} />
          )}
          {job.input_source === "device" && job.result?.collection && (
            <Alert
              isInline
              variant={job.result.collection.failed ? "warning" : "info"}
              title={`収集: 成功 ${job.result.collection.collected} 台 / 失敗 ${job.result.collection.failed} 台`}
            >
              ジョブの完了は正常性の PASS を意味しません。Checklist の
              FAIL・UNKNOWN と raw を確認してください。
            </Alert>
          )}
          {job.result?.catalog?.warnings?.map((warning: any, index: number) => (
            <Alert
              key={index}
              isInline
              variant="warning"
              title="共通 Config 管理への登録が未完了です"
            >
              {warning.message} [{warning.code}]
            </Alert>
          ))}
          {job.input_source === "device" &&
            ["failed", "cancelled", "unknown"].includes(job.state) && (
              <p>
                中断・失敗した実行の機器ロックが残る場合があります。管理者が
                worker
                の停止を確認し、実行管理のロック診断・復旧を行ってください。
              </p>
            )}
          {["direct-change", "managed-change"].includes(job.kind) &&
            job.state === "unknown" && (
              <Alert
                isInline
                variant={
                  job.error === "WEBUI_PROJECT_PATH" ? "warning" : "danger"
                }
                title={
                  job.error === "WEBUI_PROJECT_PATH"
                    ? "保存先検査で停止した Job の確認が必要です"
                    : "変更の成否・部分投入の確認が必要です"
                }
              >
                {job.error === "WEBUI_PROJECT_PATH"
                  ? "接続前に停止した可能性があります。下の『接続前の失敗を確認』で検証できます。確認が完了するまで後続の投入は保留します。"
                  : "後続処理を停止し、機器ロックを保留しています。コンソールと実機状態を照合してください。同じ command を自動再送しません。"}
              </Alert>
            )}
          {job.kind === "managed-change" &&
            job.state === "unknown" &&
            job.error === "WEBUI_PROJECT_PATH" && (
              <ManagedPreflightRecovery
                ident={ident}
                request={request}
                onChanged={() => {
                  void request(`jobs/${ident}`)
                    .then((value) => {
                      setJob(value);
                      onFinished?.();
                    })
                    .catch((e) => setError((e as Error).message));
                }}
              />
            )}
          {job.result?.managed_preflight?.not_started && (
            <Alert
              isInline
              variant="info"
              title="接続前の検査で停止しました。設定は投入していません。"
            >
              保存先などの原因を解消し、作業状態を更新してから入力・承認・変更排他を再確認してください。再実行は新しい
              Job として受け付けます。
            </Alert>
          )}
          {job.error && (
            <Alert
              isInline
              variant="warning"
              title={
                job.error === "WEBUI_ROLLBACK_PUBLICATION"
                  ? "切り戻しの送信は完了しました。作業実績への成果物の公開に失敗しています。「切り戻し対応」で切り戻し後の正常性確認を実行してください。 [WEBUI_ROLLBACK_PUBLICATION]"
                  : job.error === "WEBUI_MANAGED_HEALTH_AUTH"
                  ? "観測対象すべてで SSH 認証に失敗しました。機器用ユーザー名・パスワードと機器側の認証状態を確認し、正常性確認を再実行してください。WebUI のログイン情報とは別です。 [WEBUI_MANAGED_HEALTH_AUTH]"
                  : job.error === "WEBUI_MANAGED_HEALTH_CONNECTION"
                    ? "観測対象すべてで接続前チェックに失敗しました。機器の稼働・SSH 接続経路・ホスト鍵・認証情報を確認し、正常性確認を再実行してください。 [WEBUI_MANAGED_HEALTH_CONNECTION]"
                    : job.error === "WEBUI_MANAGED_HEALTH"
                      ? "正常性確認の収集・解析を完了できませんでした。機器用の接続情報と実行ログを確認してください。After であれば正常性確認を再実行でき、設定の再投入は不要です。 [WEBUI_MANAGED_HEALTH]"
                      : job.error === "WEBUI_PROJECT_PATH"
                        ? "Project の保存先を worker が参照できませんでした。サーバーと worker の workspace が一致していることを確認してください。 [WEBUI_PROJECT_PATH]"
                        : job.error === "LOCATION_CONFIG_DRIFT"
                          ? "location 計画と機器の状態、または生成元の対応を確認できませんでした。生成時の変更前後と現在の snmp-server location を確認し、必要なら再収集・再計画してください。自動再送はしません。 [LOCATION_CONFIG_DRIFT]"
                          : job.error === "CABLE_PLAN_INVALID"
                            ? "工事計画 CSV の列・CableID・両端の機器 ID／ポート・長さを確認してください。接続先が変わった場合は現在の帳票から計画を作り直してください。 [CABLE_PLAN_INVALID]"
                            : job.error === "WEBUI_TOPOLOGY_VIEW_LIMIT"
                              ? "構成図の構造化結果が 64 MiB を超えています。対象範囲または追加ビューを絞って再生成するか、同等 CLI で資料を生成してください。前回の成功結果は維持しています。 [WEBUI_TOPOLOGY_VIEW_LIMIT]"
                              : job.error === "WEBUI_COLLECTION_FAILED"
                                ? "収集できませんでした。接続先・SSH ホスト鍵・認証情報とサーバーの collect.log を確認してください。"
                                : job.error === "RUNTIME_LOCK_RECOVERY_REQUIRED"
                                  ? "復旧確認待ちです。実行・ロック管理の「復旧確認」で状態確認後に保留を解除してください。残留ロックの解除だけでは再開できません。 [RUNTIME_LOCK_RECOVERY_REQUIRED]"
                                  : job.error === "RUNTIME_LOCK_CONFLICT"
                                    ? "機器が使用中、または復旧確認待ちです。実行・ロック管理で確認してください。解除後も再発する場合は「復旧確認」の保留解除が完了しているか確認してください。 [RUNTIME_LOCK_CONFLICT]"
                                    : String(job.error)
              }
            />
          )}
          <TemporaryData
            job={job}
            request={request}
            onDeleted={() =>
              setJob({ ...job, data_expired: true, result: null })
            }
          />
          {hasPublishedResult(job) && (
            <>
              <Button
                variant="secondary"
                isDisabled={busy}
                onClick={() => void action(true)}
              >
                成果物をダウンロード
              </Button>
              {showResult && <OfflineResult ident={ident} job={job} request={request} />}
            </>
          )}
        </>
      )}
    </section>
  );
}

function RouteViewer({ ident, request }: { ident: string; request: Request }) {
  const [allowed, setAllowed] = useState<boolean | null>(null),
    [error, setError] = useState("");
  useEffect(() => {
    let active = true,
      timer: number;
    async function check() {
      try {
        const value = await request(`jobs/${ident}/route-viewer-access`);
        if (!active) return;
        setAllowed(value.can_download);
        setError("");
      } catch (e) {
        if (!active) return;
        setAllowed(null);
        setError((e as Error).message);
      }
      if (active) timer = window.setTimeout(check, 2000);
    }
    void check();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [ident]);
  const frame = useRef<HTMLIFrameElement>(null),
    [height, setHeight] = useState(950);
  useEffect(() => {
    function resize(event: MessageEvent) {
      if (
        event.source !== frame.current?.contentWindow ||
        event.data?.type !== "alred-route-height"
      )
        return;
      const next = Number(event.data.height);
      if (Number.isFinite(next))
        setHeight(Math.min(30000, Math.max(650, next)));
    }
    window.addEventListener("message", resize);
    return () => window.removeEventListener("message", resize);
  }, [ident]);
  if (error) return <Alert isInline variant="danger" title={error} />;
  if (allowed === null) return <p>ビューアーの権限を確認しています。</p>;
  return (
    <iframe
      key={String(allowed)}
      ref={frame}
      title="Route Diff ビューアー"
      src={`/api/v1/jobs/${ident}/route-viewer`}
      sandbox={"allow-scripts" + (allowed ? " allow-downloads" : "")}
      style={{ width: "100%", height, border: 0 }}
    />
  );
}
