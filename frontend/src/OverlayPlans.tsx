import { OverlayAllocation, AllocationSelection } from "./ResourceAllocation";
import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Checkbox,
  FormSelect,
  FormSelectOption,
  Title,
  TextInput,
} from "@patternfly/react-core";
import {
  OverlayResources,
  resourceSpec,
  resourceError,
  segment,
  Routing,
} from "./OverlayResources";
import { OverlayTargetGroups } from "./OverlayTargetGroups";
import { DeviceCollection } from "./DeviceCollection";
import { CliCode, InlineJob } from "./OfflineAnalysis";

type Request = (path: string, body?: object) => Promise<any>;
import { yaml } from "./yamlText";
export { yaml } from "./yamlText";
export function OverlayPlans({
  project,
  scope,
  request,
  administrator,
  access,
  initialReference,
  initialReplan,
}: {
  project: string;
  scope: string;
  request: Request;
  administrator: boolean;
  access: string;
  initialReference?: { id: string; phase: string };
  initialReplan?: {
    id: string;
    targets: string[];
    allocation_id: string;
    change_set: any;
  };
}) {
  const [referenceMode, setReferenceMode] = useState(
    initialReplan
      ? "latest"
      : initialReference && initialReference.phase !== "before"
        ? "saved"
        : "before",
  );
  const pendingReference = useRef(initialReference);
  const [before, setBefore] = useState<any[]>([]),
    [source, setSource] = useState("");
  const [candidateLoading, setCandidateLoading] = useState(false);
  const [candidateReady, setCandidateReady] = useState(false);
  const [candidateReasons, setCandidateReasons] = useState<string[]>([]);
  const [handoff, setHandoff] = useState<any>(null);
  const [preparations, setPreparations] = useState<any[]>([]);
  const [preparationSource, setPreparationSource] = useState("");
  useEffect(() => {
    setHandoff(null);
    setPreparationSource("");
    setTargets(initialReplan?.targets || []);
  }, [project, scope]);
  const [groupSelection, setGroupSelection] = useState<any[]>([]);
  const [targets, setTargets] = useState<string[]>([]);
  const [allocation, setAllocation] = useState<AllocationSelection | null>(
    null,
  );
  const [allocationOpen, setAllocationOpen] = useState(false);
  const [poolRequest, setPoolRequest] = useState<{
    vrf: string;
    nonce: number;
  } | null>(null);
  const [vlans, setVlans] = useState([segment()]);
  const [failPassword, setFailPassword] = useState("");
  const [ackFail, setAckFail] = useState(false);
  const [failReason, setFailReason] = useState("");
  const [showBefore, setShowBefore] = useState(false);
  const [routing, setRouting] = useState<Routing[]>([]);
  const [preview, setPreview] = useState<any>(null),
    [job, setJob] = useState<any>(null),
    [cli, setCli] = useState("");
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [showYaml, setShowYaml] = useState(false);
  const [collectBefore, setCollectBefore] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const collected = useRef("");
  const generation = useRef(0);
  const candidateGeneration = useRef(0);
  const selected = before.find((v) => v.id === source);
  const base = `projects/${project}/overlay-plan`;
  useEffect(() => {
    const ticket = ++candidateGeneration.current;
    generation.current++;
    setAckFail(false);
    setFailReason("");
    setShowBefore(false);
    setBefore([]);
    setSource("");
    setCandidateReasons([]);
    setCandidateReady(false);
    setCandidateLoading(!!project && !!scope);
    setError("");
    if (!allocation && !handoff && !initialReplan) {
      setTargets([]);
      setGroupSelection([]);
    }
    setPreview(null);
    setCli("");
    if (project && scope)
      void request(
        referenceMode === "latest"
          ? `projects/${project}/inventory?scope_id=${encodeURIComponent(scope)}`
          : `projects/${project}/${referenceMode === "before" ? "health-before-candidates" : "overlay-reference-candidates"}?scope_id=${encodeURIComponent(scope)}`,
      )
        .then((v) => {
          if (ticket === candidateGeneration.current) {
            setCandidateReady(true);
            if (referenceMode === "latest") {
              setBefore([
                {
                  id: "latest",
                  change_id: "PREP-WEB",
                  hosts: v.rows.map((r: any) => r.hostname),
                  assessment: "NOT_EVALUATED",
                  profiles: ["nxos-overlay"],
                },
              ]);
              setSource("latest");
              return;
            }
            const eligible = v.items.filter(
              (i: any) =>
                i.profiles.includes("nxos-overlay") && i.input_source !== "cli",
            );
            setBefore(eligible);
            const reasons = (v.exclusions || []).map(
              (e: any) => `${e.message}（${e.count} 件）`,
            );
            if (v.items.some((i: any) => !i.profiles.includes("nxos-overlay")))
              reasons.push(
                "nxos-overlay を含まない収集結果があります。nxos-overlay を選択して before を収集してください。",
              );
            if (v.items.some((i: any) => i.input_source === "cli"))
              reasons.push(
                "CLI から取り込んだ結果は、この画面の計画参照には未対応です。",
              );
            setCandidateReasons(reasons);
            if (pendingReference.current) {
              const incoming = pendingReference.current;
              pendingReference.current = undefined;
              if (
                v.items.some(
                  (i: any) =>
                    i.id === incoming.id &&
                    i.input_source !== "cli" &&
                    i.profiles.includes("nxos-overlay"),
                )
              ) {
                setSource(incoming.id);
              } else {
                setError(
                  "引き継いだ収集結果は、この範囲・台帳版・権限で計画の参照候補として使用できません。別の最新結果は選択していません。候補を選び直すか、新しい before を収集してください。",
                );
              }
              return;
            }
            if (
              collected.current &&
              v.items.some((i: any) => i.id === collected.current)
            )
              setSource(collected.current);
          }
        })
        .catch((e) => {
          if (ticket === candidateGeneration.current) setError(e.message);
        })
        .finally(() => {
          if (ticket === candidateGeneration.current)
            setCandidateLoading(false);
        });
    return () => {
      candidateGeneration.current++;
      generation.current++;
    };
  }, [project, scope, refresh, referenceMode]);
  function reset() {
    setAckFail(false);
    generation.current++;
    setPreview(null);
    setCli("");
    setError("");
  }
  const group = { groups: { "configuration-targets": {} } };
  const document = {
    api_version: "alred/v1",
    kind: "OverlayChangeSet",
    metadata: {
      change_id:
        referenceMode === "before"
          ? selected?.change_id || ""
          : preview?.change_id || "PREP-WEB",
      source: "declared",
    },
    spec: initialReplan?.change_set.spec ||
      handoff?.change_set.spec || {
        device_groups: { "configuration-targets": { devices: targets } },
        ...resourceSpec(vlans, routing, group),
      },
  };
  const text = yaml(document);
  async function prepare(cliOnly = false) {
    const invalid =
      handoff || initialReplan ? "" : resourceError(vlans, routing);
    if (invalid) {
      setError(invalid);
      return;
    }
    const ticket = generation.current;
    setBusy(true);
    setError("");
    try {
      const value = await request(base + "-preview", {
        scope_id: scope,
        ...(initialReplan
          ? {
              replan_job: initialReplan.id,
              allocation_id: initialReplan.allocation_id,
            }
          : handoff
            ? {
                preparation_job: handoff.id,
                allocation_id: handoff.allocation_id,
              }
            : allocation
              ? allocation.candidate
                ? { allocation_candidate: allocation.candidate }
                : { allocation_id: allocation.id }
              : {}),
        before_job: source === "latest" ? "" : source,
        reference_mode: referenceMode,
        device_groups: groupSelection.map((g) => ({
          id: g.id,
          revision: g.revision,
        })),
        change_set: text,
        acknowledge_before_fail: ackFail,
        before_fail_reason: ackFail ? failReason : "",
        before_fail_password: ackFail ? failPassword : "",
      });
      if (ticket !== generation.current) return;
      setCli(value.cli);
      if (!cliOnly) setPreview({ ...value, request_key: crypto.randomUUID() });
    } catch (e) {
      if (ticket === generation.current) setError((e as Error).message);
    } finally {
      if (ticket === generation.current) setBusy(false);
    }
  }
  async function execute() {
    setBusy(true);
    setError("");
    try {
      setJob(
        await request(base + "-jobs", {
          scope_id: scope,
          confirmation: preview.confirmation,
          request_key: preview.request_key,
        }),
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    let active = true;
    setPreparations([]);
    if (project && scope)
      void request(
        `projects/${project}/overlay-preparation-candidates?scope_id=${encodeURIComponent(scope)}`,
      )
        .then((v) => {
          if (active) setPreparations(v.items);
        })
        .catch((e) => {
          if (active) setError(e.message);
        });
    return () => {
      active = false;
    };
  }, [project, scope, refresh]);
  async function inheritPreparation() {
    const ticket = generation.current;
    setBusy(true);
    try {
      const value = await request(
        `projects/${project}/overlay-preparations/${preparationSource}?scope_id=${encodeURIComponent(scope)}`,
      );
      if (ticket !== generation.current) return;
      reset();
      setHandoff(value);
      setTargets(value.targets);
      setGroupSelection([]);
      setAllocation(null);
      setReferenceMode("before");
      setSource("");
      setCollectBefore(true);
    } catch (e) {
      if (ticket === generation.current) setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Card>
      <CardBody className="direct-change-form">
        <Title headingLevel="h1">Overlay 変更計画</Title>
        {initialReplan && (
          <Alert
            isInline
            variant="info"
            title="取り下げた計画の予約を引き継いで再計画"
          >
            <p>
              入力・設定対象と割当予約を保持しています。参照データを選び直して新しい計画を作成してください。承認と作業の変更予約は引き継ぎません。
            </p>
            <p>
              割当予約：{initialReplan.allocation_id} ／ 設定対象：
              {initialReplan.targets.join(", ")}
            </p>
            <details>
              <summary>引き継ぐ入力 YAML</summary>
              <pre>{yaml(initialReplan.change_set)}</pre>
            </details>
          </Alert>
        )}
        <p>
          設定対象と正常性確認の観測対象を分け、選択した参照データ
          を固定して計画・生成 Config
          を確認します。計画作成では機器へ接続しません。
        </p>
        <Alert
          isInline
          variant="info"
          title="計画・承認・投入・保存・rollback を利用できます"
        >
          計画の生成 Config
          を確認し、結果内または「承認・投入・rollback」から承認できます。 単一
          Fabric の before
          を新しく収集するか、保存済みの結果を選択します。inspection／inspection／after／rollback・機器別最新から事前承認用の計画を作成できます。
          新規収集では nxos-overlay
          を必須とし、設定対象とは別に観測対象を確認します。
        </Alert>
        {initialReference && (
          <Alert
            isInline
            variant="info"
            title="VNI-MAP から引き継いだ参照データ"
          >
            結果 ID: {initialReference.id} / phase: {initialReference.phase}。
            設定対象と追加するセグメントを選択してください。表示していた既存設定は複写していません。
          </Alert>
        )}
        {error && (
          <Alert role="alert" isInline variant="danger" title={error} />
        )}
        <section aria-label="準備計画から作業へ">
          <h2>準備計画から作業へ</h2>
          <p>
            入力引継ぎ用の比較基準を持つ、この Fabric の準備計画を表示します。
            旧形式の計画が表示されない場合は、保存済みデータから準備計画を作成し直してください。
          </p>
          <label htmlFor="overlay-preparation-source">引き継ぐ準備計画</label>
          <FormSelect
            id="overlay-preparation-source"
            value={preparationSource}
            onChange={(_, v) => setPreparationSource(v)}
            isDisabled={busy || !!handoff}
          >
            <FormSelectOption value="" label="準備計画を選択してください" />
            {preparations.map((p) => (
              <FormSelectOption
                key={p.id}
                value={p.id}
                label={`${p.change_id} / ${p.created_at}`}
              />
            ))}
          </FormSelect>
          <Button
            isDisabled={
              busy || !preparationSource || !!handoff || !!initialReplan
            }
            onClick={() => void inheritPreparation()}
          >
            入力を引き継いで before を収集
          </Button>
          {handoff && (
            <Alert
              isInline
              variant="info"
              title="準備計画の入力・対象を引継ぎ中"
            >
              <p>
                設定対象：{handoff.targets.join(", ")}。準備計画の作成後に
                before を新規収集し、再計画してください。生成 Config
                の差分は結果画面に表示します。
              </p>
              <details>
                <summary>引き継ぐ ChangeSet</summary>
                <pre>{yaml(handoff.change_set)}</pre>
              </details>
              <Button
                variant="link"
                onClick={() => {
                  reset();
                  setHandoff(null);
                  setTargets([]);
                  setGroupSelection([]);
                }}
              >
                引継ぎを解除して編集
              </Button>
            </Alert>
          )}
        </section>
        <Button
          variant="secondary"
          onClick={() => setCollectBefore(!collectBefore)}
        >
          {collectBefore
            ? "before 収集を折りたたむ"
            : "変更前の before を新規収集"}
        </Button>
        {
          <section hidden={!collectBefore} aria-label="Overlay 変更前の収集">
            <DeviceCollection
              projectId={project}
              scopeId={scope}
              request={request}
              administrator={administrator}
              access={access}
              overlayBefore
              onCollected={(id) => {
                collected.current = id;
                setRefresh((v) => v + 1);
              }}
            />
          </section>
        }
        <Button
          variant="link"
          onClick={() => {
            collected.current = "";
            setRefresh((v) => v + 1);
          }}
        >
          参照データの候補を更新
        </Button>
        <fieldset disabled={busy || !project}>
          <legend>1. 計画の参照データと設定対象</legend>
          <label htmlFor="overlay-reference-mode">計画の参照データ</label>
          <FormSelect
            id="overlay-reference-mode"
            value={referenceMode}
            isDisabled={!!handoff}
            onChange={(_, v) => {
              reset();
              setReferenceMode(v);
            }}
          >
            <FormSelectOption
              value="before"
              label="保存済み before（通常計画）"
            />
            <FormSelectOption
              value="saved"
              label="保存済み inspection／after／rollback（準備用計画）"
            />
            <FormSelectOption
              value="latest"
              label="機器別の最新収集データ（準備用計画）"
            />
          </FormSelect>
          {candidateLoading && (
            <p role="status">参照データの候補を確認しています…</p>
          )}
          {referenceMode === "before" &&
            candidateReady &&
            !candidateLoading &&
            (before.length === 0 || candidateReasons.length > 0) && (
              <Alert
                isInline
                variant="info"
                title={
                  before.length === 0
                    ? "利用できる before がありません"
                    : "候補から除外された before があります"
                }
              >
                <p>
                  同じ Project・機器範囲・台帳版の完了した before（直近 100
                  件）から、nxos-overlay
                  を含む結果を表示します。通常確認（inspection）は通常計画の
                  before には使いません。
                </p>
                {candidateReasons.length > 0 && (
                  <ul>
                    {candidateReasons.map((reason) => (
                      <li key={reason}>{reason}</li>
                    ))}
                  </ul>
                )}
                <p>
                  作業を進める場合は「変更前の before
                  を新規収集」を実行してください。事前に Config
                  を検討する場合は「機器別の最新収集データ（準備用計画）」を選択できます。
                </p>
                <Button
                  variant="link"
                  onClick={() => {
                    reset();
                    setReferenceMode("latest");
                  }}
                >
                  最新収集データで準備用計画を作成
                </Button>
              </Alert>
            )}
          {referenceMode !== "before" && (
            <Alert
              isInline
              variant="info"
              title="保存データから Config を検討する準備用計画です"
            >
              この計画は事前承認できます。投入には作業前チェックが必要です。投入前に新しい
              before
              で通常計画を作成します。機器別最新では正常性を判定せず、機器ごとの取得時刻を確認します。
            </Alert>
          )}
          <div hidden={referenceMode === "latest"}>
            <label htmlFor="overlay-before">
              {referenceMode === "before"
                ? "before（nxos-overlay を含む収集結果）"
                : "参照する inspection／after／rollback"}
            </label>
            <FormSelect
              id="overlay-before"
              value={source}
              onChange={(_, v) => {
                reset();
                setSource(v);
                if (!allocation && !handoff && !initialReplan) {
                  setTargets([]);
                  setGroupSelection([]);
                }
              }}
            >
              <FormSelectOption
                value=""
                label={
                  referenceMode === "before"
                    ? "before を選択してください"
                    : "参照する結果を選択してください"
                }
              />
              {before.map((i) => (
                <FormSelectOption
                  key={i.id}
                  value={i.id}
                  label={`${i.phase || "before"} / ${i.change_id} / ${i.completed_at} / ${i.assessment}`}
                />
              ))}
            </FormSelect>
          </div>
          {selected && (
            <>
              <p>観測対象：{selected.hosts.join(", ")}</p>
              <p>
                設定対象を選択してください。RR
                などの観測機器を設定対象へ自動追加しません。
              </p>
              <fieldset disabled={!!allocation || !!handoff || !!initialReplan}>
                <legend>設定対象の選択</legend>
                <OverlayTargetGroups
                  project={project}
                  scope={scope}
                  source={source}
                  hosts={selected.hosts}
                  request={request}
                  selection={groupSelection}
                  change={(v) => {
                    reset();
                    setGroupSelection(v);
                  }}
                  apply={(v) => {
                    reset();
                    setTargets(v);
                  }}
                />
                <p>設定対象：{targets.length} 台</p>
                {selected.hosts.map((h: string) => (
                  <Checkbox
                    key={h}
                    id={`overlay-target-${h}`}
                    label={h}
                    isChecked={targets.includes(h)}
                    onChange={(_, v) => {
                      reset();
                      setTargets(
                        v ? [...targets, h] : targets.filter((x) => x !== h),
                      );
                    }}
                  />
                ))}
              </fieldset>
            </>
          )}
          <Button
            variant="secondary"
            isDisabled={!!handoff || !!initialReplan}
            onClick={() => setAllocationOpen((v) => !v)}
          >
            {allocationOpen
              ? "自動アサインを折りたたむ"
              : "IP・VNI・VLAN を自動アサイン"}
          </Button>
          <div hidden={!allocationOpen || !!handoff || !!initialReplan}>
            <OverlayAllocation
              deviceGroup={
                groupSelection.length === 1 ? groupSelection[0].id : undefined
              }
              project={project}
              scope={scope}
              request={request}
              targets={targets}
              administrator={administrator}
              routing={routing}
              reservation={allocation}
              enabled={!!source}
              poolRequest={poolRequest}
              onBusy={setBusy}
              onSelected={(v) => {
                reset();
                setAllocation(v);
                setTargets(v.targets);
                setGroupSelection([]);
                setVlans(v.segments);
                setRouting(v.routing);
              }}
              onReleased={() => {
                reset();
                setAllocation(null);
              }}
            />
          </div>
          <fieldset hidden={!!handoff || !!initialReplan}>
            <legend>
              {allocation ? "予約済みの固定入力" : "追加する設定（手入力）"}
            </legend>
            <OverlayResources
              lockedResources={!!allocation}
              segments={vlans}
              routing={routing}
              changeSegments={(v) => {
                reset();
                setVlans(v);
              }}
              changeRouting={(v) => {
                reset();
                setRouting(v);
              }}
            />
          </fieldset>
          {!handoff && !initialReplan && routing.length > 0 && (
            <section aria-label="新規 VRF の任意 IP プール">
              <h3>IP 割当プール（任意）</h3>
              <p>
                VRF／L3VNI 作成にプール設定は必須ではありません。設定だけでは
                SVI／Gateway を作成しません。
                {administrator
                  ? "新規 VRF のレンジは共通の管理フォームで設定できます。"
                  : "レンジの登録・変更は admin が行います。許可された既存プールの予約は上の自動アサインを使用してください。"}
              </p>
              {administrator &&
                routing
                  .filter((r) => r.vrf.trim())
                  .map((r, i) => (
                    <Button
                      key={i}
                      variant="secondary"
                      isDisabled={!!allocation}
                      onClick={() => {
                        setAllocationOpen(true);
                        setPoolRequest({ vrf: r.vrf, nonce: Date.now() });
                      }}
                    >
                      {r.vrf} の IP 割当プールを設定
                    </Button>
                  ))}
            </section>
          )}
          {referenceMode === "before" && selected?.assessment === "FAIL" && (
            <section
              id="overlay-fail-confirmation"
              aria-label="FAIL before の確認"
            >
              <Title headingLevel="h2">FAIL before の確認</Title>
              <Alert
                isInline
                variant="warning"
                title="この before は FAIL です。以下の理由と受入チェックが必要です"
              >
                Checklist
                と根拠を確認してください。利用許可は計画作成のみで、投入・保存の条件は緩和しません。
              </Alert>
              <Button variant="link" onClick={() => setShowBefore((v) => !v)}>
                before の Checklist・根拠を確認
              </Button>
              {showBefore && (
                <InlineJob key={source} ident={source} request={request} />
              )}
              <label>
                FAIL before の利用理由（秘密情報は入力しない）
                <TextInput
                  aria-label="FAIL before の利用理由"
                  value={failReason}
                  onChange={(_, v) => {
                    reset();
                    setFailReason(v);
                  }}
                  maxLength={1000}
                />
              </label>
              <label>
                ログインパスワード（FAIL 受入の本人確認）
                <TextInput
                  type="password"
                  autoComplete="current-password"
                  aria-label="FAIL 受入のログインパスワード"
                  value={failPassword}
                  onChange={(_, value) => {
                    setFailPassword(value);
                    setPreview(null);
                  }}
                />
              </label>
              <Checkbox
                id="ack-before-fail"
                label="FAIL の内容を確認し、この before を計画に使用する"
                isChecked={ackFail}
                isDisabled={!failReason.trim()}
                onChange={(_, v) => {
                  reset();
                  setAckFail(v);
                }}
              />
            </section>
          )}
          <Button variant="link" onClick={() => setShowYaml((v) => !v)}>
            ChangeSet YAML を確認
          </Button>
          {showYaml && <pre>{text}</pre>}
          <Button
            isDisabled={!source || !targets.length}
            onClick={() => void prepare()}
          >
            入力・対象を確認
          </Button>
          <Button
            variant="secondary"
            isDisabled={!source || !targets.length}
            onClick={() => void prepare(true)}
          >
            同等の CLI
          </Button>
        </fieldset>
        {cli && <CliCode code={cli} label="同等の CLI" />}
        {preview && (
          <section aria-label="Overlay 計画の確認">
            <p>変更 ID：{preview.change_id}</p>
            {preview.maintenance_notice && <Alert isInline variant="warning" title={preview.maintenance_notice} />}
            {preview.preparation_only && (
              <Alert
                isInline
                variant="warning"
                title="計画済み：事前承認可能・投入前チェック必須"
              />
            )}
            {preview.provenance && (
              <table className="account-table">
                <thead>
                  <tr>
                    <th>機器</th>
                    <th>元データ</th>
                    <th>Config 取得日時</th>
                    <th>機種・OS 取得日時</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(preview.provenance).map(
                    ([host, p]: [string, any]) => (
                      <tr key={host}>
                        <td>{host}</td>
                        <td>
                          {p.phase} / {p.source}
                        </td>
                        <td>{p.collected_at}</td>
                        <td>{p.version_collected_at || p.collected_at}</td>
                      </tr>
                    ),
                  )}
                </tbody>
              </table>
            )}
            {preview.before_fail_ack && (
              <Alert isInline variant="warning" title="FAIL before の明示利用">
                理由：{preview.before_fail_ack.reason}
                。入力変更時は再確認が必要です。
              </Alert>
            )}
            <p>設定対象：{preview.targets.join(", ")}</p>
            <p>観測対象：{preview.observers.join(", ")}</p>
            <Button isDisabled={busy} onClick={() => void execute()}>
              変更計画を作成
            </Button>
          </section>
        )}
        {job && (
          <InlineJob
            key={job.id}
            ident={job.id}
            request={request}
            onFinished={() => setRefresh((v) => v + 1)}
          />
        )}
      </CardBody>
    </Card>
  );
}
