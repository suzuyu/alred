import { inspectTargets, type CollectionDraft } from "./CollectionAssist";
import { CollectionCommands } from "./CollectionCommands";
import { BastionConnection } from "./BastionConnection";
import { CollectionCLI } from "./CollectionCLI";
import { SSHKeyCheck } from "./SSHKeyCheck";
import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { healthProfiles, InlineJob, CliCode } from "./OfflineAnalysis";
type Request = (path: string, body?: object) => Promise<any>;

export function DeviceCollection({
  projectId,
  scopeId,
  request,
  onHistory,
  administrator,
  access: headerAccess,
  overlayBefore = false,
  onCollected,
  overlayWork,
  initialTargets,
  handoff,
  onAccepted,
  hideResult = false,
}: {
  administrator: boolean;
  access: string;
  projectId: string;
  scopeId: string;
  request: Request;
  onHistory?: () => void;
  overlayBefore?: boolean;
  onCollected?: (id: string) => void;
  overlayWork?: string;
  initialTargets?: string[];
  handoff?: CollectionDraft;
  onAccepted?: (id: string) => void;
  hideResult?: boolean;
}) {
  const access = headerAccess === "write" ? "read" : headerAccess;
  const resultTop = useRef<HTMLDivElement>(null);
  const [groups, setGroups] = useState<any[]>([]);
  const [groupIds, setGroupIds] = useState<string[]>([]);
  const [groupError, setGroupError] = useState("");
  const [groupWarnings, setGroupWarnings] = useState<string[]>([]);
  const [groupRefresh, setGroupRefresh] = useState(0);
  const [groupQuery, setGroupQuery] = useState("");
  useEffect(() => {
    let active = true;
    setGroups([]);
    setGroupIds([]);
    setGroupError("");
    setGroupWarnings([]);
    if (projectId && scopeId)
      void request(
        `projects/${projectId}/device-groups?scope_id=${encodeURIComponent(scopeId)}`,
      )
        .then((value) => {
          if (active) {
            setGroups(value.items);
            setGroupWarnings(value.warnings);
          }
        })
        .catch((e) => {
          if (active) setGroupError(e.message);
        });
    return () => {
      active = false;
    };
  }, [projectId, scopeId, groupRefresh]);
  const chosenGroups = groups.filter((g) => groupIds.includes(g.id));
  const groupHosts = new Set<string>(chosenGroups.flatMap((g) => g.hosts));
  const [keyBusy, setKeyBusy] = useState(false);
  const [fabrics, setFabrics] = useState<any[]>([]);
  const [fabricFilter, setFabricFilter] = useState<string[]>([]);
  const [collectionPolicy, setCollectionPolicy] = useState<string[] | null>(
    null,
  );
  const [policyError, setPolicyError] = useState("");
  const [policyRefresh, setPolicyRefresh] = useState(0);
  const [policyLoading, setPolicyLoading] = useState(false);
  const [received, setReceived] = useState(false);
  const [discarded, setDiscarded] = useState(false);
  const [rows, setRows] = useState<any[]>([]),
    [targets, setTargets] = useState<string[]>([]);
  const [query, setQuery] = useState(""),
    [purpose, setPurpose] = useState(overlayBefore ? "before" : "inspection");
  const [profiles, setProfiles] = useState(
    overlayBefore
      ? ["network-baseline-nxos", "nxos-overlay"]
      : ["network-baseline-nxos"],
  );
  const [extraCommands, setExtraCommands] = useState("");
  const extraShowCommands =
    purpose === "after"
      ? null
      : extraCommands
          .split("\n")
          .map((v) => v.trim())
          .filter(Boolean);
  const [bastion, setBastion] = useState<any>(null);
  const [username, setUsername] = useState(""),
    [password, setPassword] = useState(""),
    [enable, setEnable] = useState("");
  const [workers, setWorkers] = useState("5"),
    [port, setPort] = useState("22");
  const [candidates, setCandidates] = useState<any[]>([]),
    [before, setBefore] = useState("");
  const [preview, setPreview] = useState<any>(null),
    [job, setJob] = useState<any>(null);
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [ack, setAck] = useState(false),
    [cli, setCli] = useState(false);
  const generation = useRef(0),
    key = useRef("");
  function reset() {
    generation.current++;
    setPreview(null);
    setJob(null);
    setAck(false);
    setCli(false);
    setError("");
    key.current = "";
  }
  useEffect(() => {
    generation.current++;
    let active = true;
    setRows([]);
    setReceived(false);
    setFabrics([]);
    setFabricFilter([]);
    setTargets([]);
    setPreview(null);
    setJob(null);
    setPassword("");
    setEnable("");
    setExtraCommands("");
    setPurpose(overlayBefore ? "before" : "inspection");
    setError("");
    setQuery("");
    setAck(false);
    setCli(false);
    setBusy(false);
    if (projectId && scopeId)
      void request(
        `projects/${projectId}/inventory?scope_id=${encodeURIComponent(scopeId)}`,
      )
        .then(async (value) => {
          if (!active) return;
          if (handoff && !discarded) {
            const verified = await inspectTargets(
              request, projectId, scopeId, value, handoff, handoff,
            );
            if (!active) return;
            setRows(value.rows);
            setFabrics(value.fabrics);
            setProfiles(verified.profiles);
            setFabricFilter(verified.groups.map((group) => group.id));
            setTargets(verified.targets);
            setReceived(true);
            return;
          }
          setRows(value.rows);
          setFabrics(value.fabrics);
          setFabricFilter(value.fabrics.map((f: any) => f.id));
          setTargets(
            discarded ? [] : initialTargets ||
              (value.fabrics.length === 1
                ? value.rows.map((r: any) => r.hostname)
                : []),
          );
        })
        .catch((e) => {
          if (active) setError(e.message);
        });
    return () => {
      active = false;
      generation.current++;
    };
  }, [projectId, scopeId, discarded]);
  useEffect(() => {
    let active = true;
    setCollectionPolicy(null);
    setPolicyError("");
    setPolicyLoading(!!projectId);
    if (projectId)
      void request(`projects/${projectId}/collection-policy`)
        .then((value) => {
          if (active) setCollectionPolicy(value.allowed_fabric_ids);
        })
        .catch((e) => {
          if (active) setPolicyError(e.message);
        })
        .finally(() => {
          if (active) setPolicyLoading(false);
        });
    return () => {
      active = false;
    };
  }, [projectId, scopeId, policyRefresh]);
  useEffect(() => {
    setPreview(null);
    setAck(false);
    setCli(false);
    key.current = "";
  }, [access]);
  useEffect(() => {
    if (job?.id) resultTop.current?.scrollIntoView({ block: "start" });
  }, [job?.id]);
  function chooseBefore(item: any) {
    setGroupIds([]);
    setBefore(item?.id || "");
    setExtraCommands("");
    if (item) {
      setTargets(item.hosts);
      setProfiles(item.profiles);
      setWorkers(String(item.workers));
      setPort(String(item.ssh_port));
      setQuery("");
    }
    reset();
  }
  useEffect(() => {
    if (purpose !== "after" || !projectId || !scopeId) return;
    let active = true;
    setCandidates([]);
    setBefore("");
    void request(
      `projects/${projectId}/health-before-candidates?scope_id=${encodeURIComponent(scopeId)}`,
    )
      .then((value) => {
        if (!active) return;
        const items = value.items.filter((item: any) =>
          ["device", "cli"].includes(item.input_source),
        );
        setCandidates(items);
        chooseBefore(items[0]);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [purpose, projectId, scopeId]);
  const [observationAuto, setObservationAuto] = useState(true);
  const [observationMode, setObservationMode] = useState("related");
  const [observationExtra, setObservationExtra] = useState<string[]>([]);
  const [observationExcluded, setObservationExcluded] = useState<string[]>([]);
  const [observationReply, setObservationReply] = useState<any>(null);
  const [observationError, setObservationError] = useState("");
  const [observationRefresh, setObservationRefresh] = useState(0);
  const observationBaseSignature = JSON.stringify({ targets, profiles });
  useEffect(() => {
    setObservationExtra([]);
    setObservationExcluded([]);
  }, [observationBaseSignature]);
  const observationOptions = {
    auto: observationAuto,
    mode: observationMode,
    extra: observationExtra,
    excluded: observationExcluded,
  };
  const observationSignature = JSON.stringify({
    projectId,
    scopeId,
    targets,
    profiles,
    purpose,
    observationOptions,
    overlayWork,
    observationRefresh,
  });
  const observation =
    observationReply?.signature === observationSignature
      ? observationReply.value
      : null;
  useEffect(() => {
    setObservationExtra([]);
    setObservationExcluded([]);
    setObservationAuto(!handoff);
    setObservationMode("related");
  }, [projectId, scopeId]);
  useEffect(() => {
    let active = true;
    setObservationError("");
    if (
      projectId &&
      scopeId &&
      targets.length &&
      profiles.length &&
      purpose !== "after"
    ) {
      void request(`projects/${projectId}/health-observation`, {
        inspection: purpose === "inspection" && !overlayWork,
        scope_id: scopeId,
        targets,
        profiles,
        observation: observationOptions,
      })
        .then((value) => {
          if (active)
            setObservationReply({ signature: observationSignature, value });
        })
        .catch((e) => {
          if (active) setObservationError(e.message);
        });
    }
    return () => {
      active = false;
    };
  }, [observationSignature]);
  const finalTargets: string[] =
    purpose === "after" ? targets : (observation?.targets ?? []);
  const observationReady = purpose === "after" || !!observation;
  const matching = rows.filter(
    (r) =>
      r.fabric_ids.some((id: string) => fabricFilter.includes(id)) &&
      (!query.trim() ||
        query
          .split(",")
          .map((v) => v.trim())
          .filter(Boolean)
          .some((v) => r.hostname.includes(v))),
  );
  const targetFabrics = fabrics.filter((f) =>
    rows.some(
      (r) => finalTargets.includes(r.hostname) && r.fabric_ids.includes(f.id),
    ),
  );
  const policyBlocked =
    targetFabrics.length > 1 &&
    (collectionPolicy === null ||
      !targetFabrics.every((f) => collectionPolicy.includes(f.id)));
  const hiddenTargets = targets.filter(
    (host) => !matching.some((r) => r.hostname === host),
  ).length;
  const body = {
    ...(overlayWork ? { overlay_work: overlayWork } : {}),
    ...(handoff?.labBinding && !discarded ? {lab_binding_id: handoff.labBinding} : {}),
    extra_show_commands: extraShowCommands,
    bastion,
    scope_id: scopeId,
    device_groups:
      purpose === "after"
        ? []
        : chosenGroups.map((g) => ({ id: g.id, revision: g.revision })),
    purpose,
    before_job: purpose === "after" ? before : null,
    targets,
    profiles,
    observation: observationOptions,
    observation_revision: purpose === "after" ? null : observation?.revision,
    username,
    use_enable: !!enable,
    workers: Number(workers),
    ssh_port: Number(port),
    access_mode: access,
  };
  const fixedLab = !!handoff?.labBinding && !discarded;
  const labMatches = !fixedLab || (purpose==="inspection" && observation?.inventory_revision===handoff?.inventory && JSON.stringify([...finalTargets].sort())===JSON.stringify(handoff?.targets));
  const valid =
    labMatches &&
    !!projectId &&
    !!scopeId &&
    observationReady &&
    finalTargets.length > (observation?.inspection_skipped?.length ?? 0) &&
    finalTargets.length <= 1000 &&
    profiles.length > 0 &&
    !policyBlocked &&
    username.trim().length > 0 &&
    access === "read" &&
    Number.isInteger(+workers) &&
    +workers >= 1 &&
    +workers <= 32 &&
    Number.isInteger(+port) &&
    +port >= 1 &&
    +port <= 65535 &&
    (purpose !== "after" || !!before);
  async function act(submit = false) {
    const ticket = generation.current;
    setBusy(true);
    setError("");
    try {
      if (submit) {
        key.current ||= crypto.randomUUID();
        const result = await request(`projects/${projectId}/collection-jobs`, {
          ...body,
          confirmation: preview.confirmation,
          request_key: key.current,
          password,
          enable_secret: enable,
        });
        if (ticket === generation.current) {
          setJob(result);
          onAccepted?.(result.id);
          setPreview(null);
          setPassword("");
          setBastion((v: any) =>
            v ? { ...v, password: "", key_passphrase: "" } : null,
          );
          setEnable("");
          setCli(false);
        }
      } else {
        const result = await request(
          `projects/${projectId}/collection-preview`,
          body,
        );
        if (ticket === generation.current) {
          setPreview(result);
          setAck(false);
          setCli(false);
          key.current = "";
        }
      }
    } catch (e) {
      if (ticket === generation.current) setError((e as Error).message);
    } finally {
      if (ticket === generation.current) setBusy(false);
    }
  }
  if (handoff && !received && !discarded) {
    return (
      <section aria-label="機器からの収集">
        {error ? (
          <>
            <Alert isInline variant="danger" title={error} />
            <Button variant="secondary" onClick={() => setDiscarded(true)}>
              引き継ぎを破棄して対象を選び直す
            </Button>
          </>
        ) : (
          <p role="status">台帳と収集権限を再確認しています…</p>
        )}
      </section>
    );
  }
  return (
    <section aria-label="機器からの収集">
      {received && handoff && (
        <Alert
          isInline
          variant="info"
          title={fixedLab?"仮想ラボから通常点検の対象を引き継ぎました。":"AI Chat から通常点検の対象を引き継ぎました。"}
        >
          {fixedLab&&!labMatches&&observationReady&&<p>対象が変更されました。ラボ一覧で選択し直してください。</p>}
          引き継ぎ時の対象は {handoff.groups.length} Fabric、{handoff.targets.length} 台です。
          機器アクセス、対象、Profile、接続条件を確認してください。関連機器の自動追加は初期 OFF です。
        </Alert>
      )}
      <p>
        選択した Fabric の NX-OS・EOS へ SSH 接続し、Fabric ごとに既存の Health
        collector で収集・判定します。
      </p>
      {!projectId && (
        <Alert isInline variant="info" title="Project を選択してください。" />
      )}
      {error && <Alert isInline variant="danger" title={error} />}
      {fabrics.length > 1 && (
        <section aria-label="収集対象の Fabric を絞り込み">
          <details>
            <summary>
              収集対象の Fabric を絞り込み（複数選択・{fabricFilter.length} /{" "}
              {fabrics.length} 件）
            </summary>
            <Checkbox
              id="collection-fabrics-all"
              label="すべての Fabric を表示"
              isChecked={fabricFilter.length === fabrics.length}
              onChange={(_, checked) =>
                setFabricFilter(checked ? fabrics.map((f) => f.id) : [])
              }
            />
            <div style={{ maxHeight: "16rem", overflowY: "auto" }}>
              {fabrics.map((f) => (
                <Checkbox
                  key={f.id}
                  id={`collection-fabric-${f.id}`}
                  label={`${f.name} を表示`}
                  isChecked={fabricFilter.includes(f.id)}
                  onChange={(_, checked) =>
                    setFabricFilter((current) =>
                      checked
                        ? [...current, f.id]
                        : current.filter((id) => id !== f.id),
                    )
                  }
                />
              ))}
            </div>
          </details>
          <p>
            表示する Fabric
            を複数選べます。絞り込みだけでは収集対象を変更しません。「全て選択（フィルタ一致）」で表示中の機器を追加選択します。
          </p>
          <p>
            複数 Fabric の一括収集：
            {collectionPolicy === null
              ? "確認できていません"
              : collectionPolicy.length
                ? "許可された Fabric あり（対象ごとに確認）"
                : "未許可"}
          </p>
          {collectionPolicy !== null && collectionPolicy.length === 0 && (
            <p>
              Project オーナーが「IAM と管理 → 基本ロール」の「複数 Fabric
              への収集」で許可できます。単一 Fabric
              の収集はこの設定を変更せず利用できます。
            </p>
          )}
          {policyError && (
            <Alert isInline variant="warning" title={policyError} />
          )}
          <Button
            variant="link"
            isDisabled={policyLoading || busy || keyBusy}
            onClick={() => {
              reset();
              setCollectionPolicy(null);
              setPolicyRefresh((v) => v + 1);
            }}
          >
            収集ポリシーを再確認
          </Button>
          {policyBlocked && (
            <Alert
              isInline
              variant="warning"
              title={
                collectionPolicy !== null
                  ? "複数 Fabric の一括収集が未許可です。ポリシーを有効化するか、対象を単一 Fabric にしてください。"
                  : "収集ポリシーを確認できるまで、複数 Fabric への接続を保留します。"
              }
            />
          )}
        </section>
      )}
      {!!targets.length && (
        <p>
          今回の対象:{" "}
          {fabrics
            .filter((f) =>
              rows.some(
                (r) =>
                  targets.includes(r.hostname) && r.fabric_ids.includes(f.id),
              ),
            )
            .map(
              (f) =>
                `${f.name}: ${rows.filter((r) => targets.includes(r.hostname) && r.fabric_ids.includes(f.id)).length} 台`,
            )
            .join(" / ")}
        </p>
      )}

      {job && !hideResult && (
        <div ref={resultTop}>
          <InlineJob
            ident={job.id}
            request={request}
            onFinished={() => {
              if (onCollected)
                void request(`jobs/${job.id}`)
                  .then((value) => {
                    if (value.state === "succeeded") onCollected(job.id);
                  })
                  .catch((e) => setError(e.message));
            }}
          />
          {onHistory && <Button onClick={onHistory}>実行履歴を開く</Button>}
        </div>
      )}
      <details className="collection-input" open={!job}>
        <summary>目的・対象機器・接続設定</summary>
        <fieldset
          disabled={busy}
          style={{ border: 0, padding: 0, minWidth: 0 }}
        >
          <FormGroup label="確認の目的" fieldId="collection-purpose">
            <FormSelect
              id="collection-purpose"
              isDisabled={overlayBefore}
              value={purpose}
              onChange={(_, v) => {
                setPurpose(v);
                reset();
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
          </FormGroup>
          {purpose === "after" && (
            <FormGroup label="比較元 before" fieldId="collection-before">
              <FormSelect
                id="collection-before"
                value={before}
                onChange={(_, v) =>
                  chooseBefore(candidates.find((item) => item.id === v))
                }
              >
                {!candidates.length && (
                  <FormSelectOption
                    value=""
                    label="比較可能な機器収集 before がありません"
                  />
                )}
                {candidates.map((item) => (
                  <FormSelectOption
                    key={item.id}
                    value={item.id}
                    label={`${item.input_source === "cli" ? "CLI / " : ""}${item.completed_at} / ${item.id} / ${item.assessment}`}
                  />
                ))}
              </FormSelect>
              <p>
                同じ機器範囲・台帳版の最新 before
                を初期選択します。対象・profile・並列数・SSH port は継承します。
              </p>
            </FormGroup>
          )}
          <section className="offline-options" aria-label="対象機器">
            <Title headingLevel="h2">対象機器</Title>
            {purpose !== "after" && (
              <details>
                <summary>デバイスグループから選択</summary>
                <p>
                  グループは複数選択できます。「対象に反映」で、Fabric・ホスト名フィルタと一致する機器へ対象を置き換えます。その後、個別に調整できます。
                </p>
                <p>
                  権限と現在の機器範囲に全機器が含まれるグループだけを表示します。定義の編集は
                  admin が「alred 設定 → 定義ファイルの編集」で行います。
                </p>
                {groupError && (
                  <Alert isInline variant="danger" title={groupError} />
                )}
                {groupWarnings.map((w) => (
                  <Alert key={w} isInline variant="warning" title={w} />
                ))}
                <FormGroup
                  label="グループ名・保存先で検索"
                  fieldId="group-search"
                >
                  <TextInput
                    id="group-search"
                    aria-label="グループ名・保存先で検索"
                    value={groupQuery}
                    onChange={(_, v) => setGroupQuery(v)}
                  />
                </FormGroup>
                {!groups.length && (
                  <p>選択可能なデバイスグループはありません。</p>
                )}
                {groups
                  .filter((g) => `${g.name} ${g.source}`.includes(groupQuery))
                  .map((g) => (
                    <div key={g.id}>
                      <Checkbox
                        id={`group-${g.id}`}
                        label={`${g.name}（${g.hosts.length} 台） / ${g.source}`}
                        isChecked={groupIds.includes(g.id)}
                        onChange={(_, checked) => {
                          setGroupIds((current) =>
                            checked
                              ? [...current, g.id]
                              : current.filter((id) => id !== g.id),
                          );
                          reset();
                        }}
                      />
                      <details>
                        <summary>展開された機器・定義の版</summary>
                        <p>{g.hosts.join(", ")}</p>
                        <code style={{ overflowWrap: "anywhere" }}>
                          {g.revision}
                        </code>
                      </details>
                    </div>
                  ))}
                <Button
                  isDisabled={
                    !groupIds.length ||
                    !matching.some((r) => groupHosts.has(r.hostname))
                  }
                  onClick={() => {
                    setTargets(
                      matching
                        .filter((r) => groupHosts.has(r.hostname))
                        .map((r) => r.hostname),
                    );
                    reset();
                  }}
                >
                  グループの機器を対象に反映
                </Button>{" "}
                <Button
                  variant="secondary"
                  onClick={() => {
                    setGroupIds([]);
                    reset();
                  }}
                >
                  グループ選択を解除
                </Button>{" "}
                <Button
                  variant="link"
                  onClick={() => {
                    setGroupRefresh((v) => v + 1);
                    reset();
                  }}
                >
                  候補を再取得
                </Button>
                <p>
                  解除・再取得では現在の対象機器を維持します。グループ選択だけでは対象は変更しません。
                </p>
                {!!groupIds.length && (
                  <p role="status">
                    グループ展開 {groupHosts.size} 台 / フィルタ一致{" "}
                    {matching.length} 台 / 最終対象 {targets.length}{" "}
                    台。展開から除外{" "}
                    {
                      Array.from(groupHosts).filter((h) => !targets.includes(h))
                        .length
                    }{" "}
                    台、個別追加{" "}
                    {targets.filter((h) => !groupHosts.has(h)).length} 台。
                  </p>
                )}
              </details>
            )}
            {purpose === "after" && (
              <p>
                グループの最新定義で再展開せず、before の対象機器を継承します。
              </p>
            )}
            <FormGroup
              label="対象機器フィルタ（ホスト名の部分一致）"
              fieldId="collection-filter"
            >
              <TextInput
                id="collection-filter"
                value={query}
                isDisabled={purpose === "after"}
                onChange={(_, v) => {
                  setQuery(v);
                  const tokens = v
                    .split(",")
                    .map((t) => t.trim())
                    .filter(Boolean);
                  setTargets(
                    rows
                      .filter(
                        (r) =>
                          (!groupIds.length || groupHosts.has(r.hostname)) &&
                          r.fabric_ids.some((id: string) =>
                            fabricFilter.includes(id),
                          ) &&
                          (!v.trim() ||
                            tokens.some((t) => r.hostname.includes(t))),
                      )
                      .map((r) => r.hostname),
                  );
                  reset();
                }}
              />
            </FormGroup>
            <p>
              カンマ区切りの OR
              検索です。大文字・小文字を区別します。入力すると一致した機器を全て選択します。
            </p>
            <Checkbox
              id="collection-all"
              label="全て選択（フィルタ一致）"
              isDisabled={purpose === "after" || !matching.length}
              isChecked={
                !!matching.length &&
                matching.every((r) => targets.includes(r.hostname))
              }
              onChange={(_, checked) => {
                setTargets((current) =>
                  checked
                    ? [
                        ...new Set([
                          ...current,
                          ...matching.map((r) => r.hostname),
                        ]),
                      ]
                    : current.filter(
                        (host) => !matching.some((r) => r.hostname === host),
                      ),
                );
                reset();
              }}
            />
            <p role="status">
              対象 {targets.length} 台 / 表示 {matching.length} 台
              {hiddenTargets > 0 &&
                `（非表示の選択済み機器 ${hiddenTargets} 台を含みます）`}
            </p>
            <div className="account-table-scroll">
              <table className="account-table" aria-label="収集対象機器">
                <thead>
                  <tr>
                    <th>選択</th>
                    <th>ホスト名</th>
                    <th>管理 IP</th>
                    <th>Role</th>
                  </tr>
                </thead>
                <tbody>
                  {matching.map((r) => (
                    <tr key={r.hostname}>
                      <td>
                        <Checkbox
                          id={`target-${r.hostname}`}
                          aria-label={`対象 ${r.hostname}`}
                          isDisabled={purpose === "after"}
                          isChecked={targets.includes(r.hostname)}
                          onChange={(_, checked) => {
                            setTargets(
                              checked
                                ? [...targets, r.hostname]
                                : targets.filter((h) => h !== r.hostname),
                            );
                            reset();
                          }}
                        />
                      </td>
                      <td>{r.hostname}</td>
                      <td>{r.ip}</td>
                      <td>{r.role || "UNKNOWN"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
          <section className="offline-options" aria-label="確認する profile">
            <Title headingLevel="h2">確認する profile</Title>
            {healthProfiles.map((p) => (
              <Checkbox
                key={p.id}
                id={`collect-profile-${p.id}`}
                label={p.id}
                description={`${p.title}：${p.description}`}
                isDisabled={
                  purpose === "after" ||
                  (overlayBefore && p.id === "nxos-overlay")
                }
                isChecked={profiles.includes(p.id)}
                onChange={(_, checked) => {
                  const next = checked
                    ? [...profiles, p.id]
                    : profiles.filter((v) => v !== p.id);
                  setProfiles(
                    healthProfiles
                      .map((v) => v.id)
                      .filter((id) => next.includes(id)),
                  );
                  reset();
                }}
              />
            ))}
            <CollectionCommands
              project={projectId}
              request={request}
              input={{
                scope_id: scopeId,
                targets,
                profiles,
                observation: observationOptions,
                before_job: purpose === "after" ? before || null : null,
                extra_show_commands: extraShowCommands,
              }}
              extra={extraCommands}
              disabled={busy || purpose === "after"}
              onExtra={(value) => {
                setExtraCommands(value);
                reset();
              }}
            />
            <section aria-label="正常性確認対象">
              <Title headingLevel="h3">正常性確認対象</Title>
              <p>
                診断対象を起点に、profile
                に必要な観測機器を補完します。この操作では機器へ接続しません。
              </p>
              {purpose === "after" ? (
                <p>
                  before の正常性確認対象を継承します。差し替える場合は before
                  から準備してください。
                </p>
              ) : (
                <>
                  <Checkbox
                    id="observation-auto"
                    label="必要な機器を自動追加"
                    isChecked={observationAuto}
                    onChange={(_, value) => {
                      setObservationAuto(value);
                      reset();
                    }}
                  />
                  <FormGroup label="確認範囲" fieldId="observation-mode">
                    <FormSelect
                      id="observation-mode"
                      value={observationMode}
                      onChange={(_, value) => {
                        setObservationMode(value);
                        reset();
                      }}
                    >
                      <FormSelectOption
                        value="related"
                        label="作業対象・関連機器"
                      />
                      <FormSelectOption value="full" label="Fabric 全体" />
                    </FormSelect>
                  </FormGroup>
                  {observationError && (
                    <Alert
                      isInline
                      variant="warning"
                      title={observationError}
                    />
                  )}
                  {targets.length > 0 && !observation && !observationError && (
                    <p role="status">正常性確認対象を確認中…</p>
                  )}
                  <Button
                    variant="link"
                    onClick={() => {
                      setObservationRefresh((v) => v + 1);
                      reset();
                    }}
                  >
                    観測関係・候補を再取得
                  </Button>
                  {observation && (
                    <>
                      <p>
                        診断対象 {targets.length} 台 ／ 正常性確認{" "}
                        {finalTargets.length} 台
                      </p>
                      {profiles.includes("nxos-overlay") && (
                        <>
                          <p>
                            標準ルール：同じ Fabric の冗長 peer・別 origin の
                            VTEP・関連 RR を補完します。RR は function
                            定義から追加します。 Config は冗長 peer・別
                            origin・サービスの確認に利用します。
                            観測関係の手動定義は任意です。
                          </p>
                          {observation.warnings.length > 0 && (
                            <Button
                              variant="secondary"
                              onClick={() => {
                                setObservationAuto(true);
                                setObservationMode("full");
                                setObservationExcluded([]);
                                reset();
                              }}
                            >
                              Fabric 全体を収集して関係を確認
                            </Button>
                          )}
                          <p>
                            この操作は対象の選択だけを変更します。接続は「収集を実行」で開始します。
                          </p>
                          {observation.derived_hosts?.length > 0 && (
                            <p>
                              保存済み Config から関係を確認：
                              {observation.derived_hosts.join("、")}
                            </p>
                          )}
                        </>
                      )}
                      {observation.warnings.map((w: string) => (
                        <Alert key={w} isInline variant="warning" title={w} />
                      ))}
                      <p>
                        不足があっても選択範囲で診断できます。警告は観測条件の不足を示し、各
                        check の判定とは別に記録します。
                      </p>
                      <table>
                        <thead>
                          <tr>
                            <th>機器</th>
                            <th>role / function</th>
                            <th>選択理由</th>
                          </tr>
                        </thead>
                        <tbody>
                          {observation.items.map((item: any) => (
                            <tr key={item.hostname}>
                              <td>{item.hostname}</td>
                              <td>
                                {item.role || "未確定"}
                                <br />
                                {Object.entries(item.functions || {})
                                  .map(
                                    ([name, v]: [string, any]) =>
                                      `${name} (${v.expectation})`,
                                  )
                                  .join("、")}
                              </td>
                              <td>
                                {item.automatic ? "自動追加：" : ""}
                                {item.reasons.join("、")}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                      <details>
                        <summary>追加機器の変更・手動選択</summary>
                        <p>
                          別 VTEP
                          は追加してから元の候補を解除できます。条件不足は上に表示されます。
                        </p>
                        {rows
                          .filter(
                            (r) =>
                              !targets.includes(r.hostname) &&
                              observation.available.includes(r.hostname) &&
                              r.device_type === "nxos" &&
                              r.fabric_ids.some((f: string) =>
                                rows.some(
                                  (base) =>
                                    targets.includes(base.hostname) &&
                                    base.fabric_ids.includes(f),
                                ),
                              ),
                          )
                          .map((r) => (
                            <Checkbox
                              key={r.hostname}
                              id={`observation-${r.hostname}`}
                              label={r.hostname}
                              description={observation.suggestions
                                ?.filter((s: any) => s.hostname === r.hostname)
                                .map(
                                  (s: any) =>
                                    `${s.reason}（${s.verified ? "関係確認済み" : "関係未確認"}）`,
                                )
                                .join("、")}
                              isChecked={finalTargets.includes(r.hostname)}
                              onChange={(_, checked) => {
                                setObservationExtra((v) =>
                                  checked
                                    ? [...new Set([...v, r.hostname])]
                                    : v.filter((h) => h !== r.hostname),
                                );
                                setObservationExcluded((v) =>
                                  checked
                                    ? v.filter((h) => h !== r.hostname)
                                    : [...new Set([...v, r.hostname])],
                                );
                                reset();
                              }}
                            />
                          ))}
                      </details>
                      <details>
                        <summary>表示ソースデータ</summary>
                        <p>
                          Config は Project 共通の保存済み原本を参照します。 Web
                          の機器収集で登録され、CLI の collection-index sync
                          で登録した Config も同じ参照先になります。 機器 ID
                          未導入の旧台帳では、従来の Web 収集原本を参照します。
                        </p>
                        <p>
                          {observation.source} ／ {observation.role_source} ／
                          確認日時：
                          {observation.reviewed_at ||
                            "手動定義なし（標準ルールを使用）"}
                          {observation.rule_version &&
                            ` ／ ${observation.rule_version}`}
                        </p>
                        {Object.entries(observation.config_sources || {}).map(
                          ([host, source]: [string, any]) => (
                            <p key={host} style={{ overflowWrap: "anywhere" }}>
                              {host}：Config 取得日時 {source.collected_at}
                              （収集対象選択の参考情報）
                              <br />
                              収集 job：{source.job_id}
                              <br />
                              読み込み元：
                              <code>
                                {source.path || "過去の証跡にパス情報なし"}
                              </code>
                            </p>
                          ),
                        )}
                      </details>
                    </>
                  )}
                </>
              )}
            </section>
          </section>
          <section className="offline-options" aria-label="機器への接続">
            <Title headingLevel="h2">機器への接続</Title>
            <BastionConnection
              project={projectId}
              scope={scopeId}
              request={request}
              value={bastion}
              onChange={(v) => {
                setBastion(v);
                reset();
              }}
            />
            <p>
              今回の収集：
              {access === "read"
                ? "読み取りのみ（許可済み show）"
                : "収集済みデータのみ（接続しない）"}
              。{headerAccess === "write" ? "変更予約を保持したまま収集できます。" : "ヘッダーから変更できます。"}
            </p>
            <p>
              今回だけ入力します。WebUI
              のログインとは別の情報です。保存済み認証・SSH 踏み台は未対応です。
            </p>
            <FormGroup label="機器ユーザー名" fieldId="collection-user">
              <TextInput
                id="collection-user"
                autoComplete="off"
                value={username}
                onChange={(_, v) => {
                  setUsername(v);
                  reset();
                }}
              />
            </FormGroup>
            <FormGroup label="機器パスワード" fieldId="collection-password">
              <TextInput
                id="collection-password"
                type="password"
                autoComplete="new-password"
                value={password}
                onChange={(_, v) => setPassword(v)}
              />
            </FormGroup>
            <FormGroup
              label="enable secret（必要な場合）"
              fieldId="collection-enable"
            >
              <TextInput
                id="collection-enable"
                type="password"
                autoComplete="new-password"
                value={enable}
                onChange={(_, v) => {
                  if (!!v !== !!enable) reset();
                  setEnable(v);
                }}
              />
            </FormGroup>
            <FormGroup
              label="並列実行数（--workers）"
              fieldId="collection-workers"
            >
              <TextInput
                id="collection-workers"
                type="number"
                min={1}
                max={32}
                value={workers}
                isDisabled={purpose === "after"}
                onChange={(_, v) => {
                  setWorkers(v);
                  reset();
                }}
              />
            </FormGroup>
            <FormGroup label="SSH port" fieldId="collection-port">
              <TextInput
                id="collection-port"
                type="number"
                min={1}
                max={65535}
                value={port}
                isDisabled={purpose === "after"}
                onChange={(_, v) => {
                  setPort(v);
                  reset();
                }}
              />
            </FormGroup>
            <p>
              ZIP はディスクへ生成し、既定 1 GiB
              以上で取得前に警告します。容量不足時は ZIP
              を作成せず、収集結果・個別取得を残します。
            </p>
            <p>
              並列数は全体で既定 5、1〜32。Fabric
              は順に処理します。初回は下の「SSH
              ホスト鍵の確認」で対象全台を確認・登録できます。登録した鍵と異なる機器には接続しません。
            </p>
          </section>
        </fieldset>
        <fieldset
          disabled={busy || policyBlocked}
          style={{ border: 0, padding: 0, minWidth: 0 }}
        >
          <SSHKeyCheck
            key={JSON.stringify([
              projectId,
              scopeId,
              finalTargets, observation?.inspection_skipped, purpose, overlayWork,
              port,
              workers,
              access,
              bastion?.route_id,
              bastion?.method,
              bastion?.username,
            ])}
            projectId={projectId}
            scopeId={scopeId}
            bastion={bastion}
            targets={finalTargets}
            inspection={purpose === "inspection" && !overlayWork}
            skipped={observation?.inspection_skipped ?? []}
            port={Number(port)}
            workers={Number(workers)}
            access={access}
            administrator={administrator}
            request={request}
            onStart={reset}
            onBusy={setKeyBusy}
          />
        </fieldset>
        <Button
          isDisabled={busy || keyBusy || !valid}
          onClick={() => void act()}
        >
          入力と対象を確認
        </Button>
        {preview && (
          <section aria-label="収集実行の確認" className="offline-options">
            <Title headingLevel="h2">収集実行の確認</Title>
            {preview.group_selection?.length > 0 && (
              <details>
                <summary>使用したデバイスグループ</summary>
                {preview.group_selection.map((g: any) => (
                  <div key={g.id}>
                    <p>
                      {g.name} / {g.source}
                    </p>
                    <p>{g.hosts.join(", ")}</p>
                    <code style={{ overflowWrap: "anywhere" }}>
                      {g.revision}
                    </code>
                  </div>
                ))}
                <p>
                  実行するのは下記の最終対象です。同等 CLI
                  も最終対象のホスト名を指定します。
                </p>
              </details>
            )}
            {preview.fabric_groups?.length > 0 && (
              <ul>
                {preview.fabric_groups.map((group: any) => (
                  <li key={group.id}>
                    {group.name}:{" "}
                    {group.rows.map((r: any) => r.hostname).join(", ")}
                    {preview.before?.fabrics?.[group.id]
                      ? ` / before: ${preview.before.fabrics[group.id].change_id}`
                      : ""}
                  </li>
                ))}
              </ul>
            )}
            <p>
              対象：{preview.hosts.join(", ")} / profile：
              {preview.profiles.join(", ")} / 並列数：{workers}
            </p>
            <p>
              固定入力：{preview.cli_input_directory}。保存先：単一 Fabric は
              Fabric 配下、複数 Fabric は Project 配下の operations/webui 配下。
            </p>
            {preview.command_plan && (
              <details>
                <summary>実行する取得コマンド（固定済み）</summary>
                {preview.command_plan.items.map((item: any) => (
                  <details key={item.hostname}>
                    <summary>
                      {item.hostname} /{" "}
                      {item.functions.join(", ") || "Overlay function なし"} /{" "}
                      {item.commands.length} コマンド
                    </summary>
                    <pre>{item.commands.join("\n")}</pre>
                  </details>
                ))}
              </details>
            )}
            <Alert isInline variant="warning" title="読み取り収集を実行します">
              {preview.observation_warning}{" "}
              原本には機密情報を含みます。中断は新しいコマンドの開始を止め、送信中の応答またはタイムアウトを待ちます。
            </Alert>
            <Checkbox
              id="collection-ack"
              label="接続先・対象・profile・読み取り収集を確認しました"
              isChecked={ack}
              onChange={(_, v) => setAck(v)}
            />
            <Button
              isDisabled={busy || keyBusy || !ack || !password}
              onClick={() => void act(true)}
            >
              収集・正常性確認を実行
            </Button>
            <div>
              <Button variant="link" onClick={() => setCli(!cli)}>
                Web 実行の固定入力を再現
              </Button>
            </div>
            {cli && preview.cli_message && <p>{preview.cli_message}</p>}
            {cli && preview.cli && (
              <>
                <p>
                  実行サーバーの固定入力を使用し、機器へ接続するコマンドです。機器パスワードは対話入力します。別の
                  CLI も同じ runtime 設定を使うことで排他が有効になります。
                </p>
                <CliCode code={preview.cli} label="実行前 CLI コマンド" />
              </>
            )}
          </section>
        )}
        <CollectionCLI
          project={projectId}
          request={request}
          input={{
            extra_show_commands: extraShowCommands,
            bastion: bastion
              ? {
                  route_id: bastion.route_id,
                  method: bastion.method,
                  username: bastion.username,
                }
              : null,
            scope_id: scopeId,
            purpose,
            targets: finalTargets,
            profiles,
            username,
            use_enable: !!enable,
            workers: Number(workers),
            ssh_port: Number(port),
          }}
        />
      </details>
    </section>
  );
}
