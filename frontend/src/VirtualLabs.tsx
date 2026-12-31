import { LabReset, ResumeLabReset } from "./LabReset";
import React, { useEffect, useState } from "react";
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
import type { APIError } from "./api-response";
import { CliCode, InlineJob } from "./OfflineAnalysis";
import { CompareInput, CompareLabs } from "./LabMaterialDiff";
import { ConfigDiff } from "./ConfigDiff";
import { LabConfigChanges } from "./LabReview";
import { GeneratedDiagram } from "./LabSizing";
import { LabInspection } from "./LabInspection";
import type { CollectionDraft } from "./CollectionAssist";
import {
  LabProgress,
  LabReceiver,
  LabUpdateTarget,
  labBackend,
  labJob,
  LabSetup,
  useLabNavigation,
  labBackends,
} from "./LabNavigation";
import { withProgress, type ResumeLaunch } from "./LabLaunchProgress";
import { type Placement, LineageMap, LabStages, planProgress, type OriginNode, type MaterialCheck } from "./LabLineage";
import { useJobState } from "./useJobState";

type Request = (path: string, body?: object) => Promise<any>;
export type Lab = {
  policy?: LabPolicy | null;
  origin: string | null;
  lab_id: string | null;
  ancestry: OriginNode[];
  material_check: MaterialCheck | null;
  published_hosts: string[];
  source_project: string | null;
  source_name: string | null;
  material_sha256: string | null;
  cloned_generation: string | null;
  current: string | null;
  generation: string | null;
  binding: string;
  checked_at: string | null;
  update_reason: string;
  inspection: {
    available: boolean;
    at: string;
    assessment: string | null;
    state: string;
    matches: boolean;
    plan: string;
  } | null;
  backend: string;
  id: string;
  name: string;
  revision: number;
  published: boolean;
  pending: boolean;
  can_import: boolean;
  can_export: boolean;
};
export type Plan = {
  plan_id: string;
  generation_id: string;
  lab_id: string;
  created: number;
  devices: number;
  status: string;
  reason: string;
  publishable: boolean;
};
const labels: Record<string, string> = {
  candidate: "公開候補",
  pending: "公開途中",
  current: "現行台帳",
  published: "過去の台帳",
  stale: "基準変更済み",
};

export function useLabs(request: Request) {
  const [warning, setWarning] = useState("");
  const [revision, refresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [items, setItems] = useState<Lab[]>([]),
    [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    setLoading(true);
    setItems([]);
    setWarning("");
    setError("");
    request("virtual-labs")
      .then((v) => {
        if (!live) return;
        const supported = v.items.filter((item: Lab) =>
          labBackends.some((backend) => backend.id === item.backend),
        );
        setItems(supported);
        if (supported.length !== v.items.length)
          setWarning("未対応の仮想ラボ基盤は選択できません。");
        else if (v.incomplete)
          setWarning(
            "一部の Project を照合できません。台帳と登録状態を確認してください。",
          );
      })
      .catch((e) => {
        if (live) {
          setError(e.message);
          setItems([]);
        }
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [revision]);
  return {
    items,
    error,
    warning,
    loading,
    reload: () => refresh((n) => n + 1),
  };
}

export function Destination({
  items,
  target,
  change,
  updating = false,
}: {
  updating?: boolean;
  items: Lab[];
  target: string;
  change: (v: string) => void;
}) {
  return (
    <FormGroup label="受取先の専用 Project" fieldId="lab-destination">
      <FormSelect
        id="lab-destination"
        value={target}
        onChange={(_, v) => change(v)}
      >
        <FormSelectOption value="" label="受取先を選択" />
        {items.map((v) => (
          <FormSelectOption
            key={v.id}
            value={v.id}
            label={
              v.name +
              " / " +
              v.id +
              (v.published ? "（更新候補）" : "（新規）")
            }
          />
        ))}
      </FormSelect>
      {!items.length && (
        <p>
          {updating
            ? "更新できるラボがありません。台帳が公開済みで、取込権限があることを確認してください。"
            : "空の受取先がありません。環境 lab の Project を作成し、Containerlab 用に初期化してください。取込権限も必要です。"}
        </p>
      )}
    </FormGroup>
  );
}

export function PackageCopy({
  request,
  ident,
  file,
  mixed,
  sourceProject,
  reference = false,
}: {
  reference?: boolean;
  mixed: boolean;
  sourceProject?: string;
  request: Request;
  ident: string;
  file: { sha256: string };
}) {
  const { items, error, warning, loading, reload } = useLabs(request);
  const { project, projects } = useLabNavigation();
  const sourceName = projects.find(
    (p) => p.id === (sourceProject || project),
  )?.name;
  const progress = React.useContext(LabProgress);
  const preferred = React.useContext(LabUpdateTarget);
  useEffect(() => {
    progress?.(2);
    return () => progress?.(1);
  }, [progress]);
  const [reviewed, review] = useState(false),
    [updating, update] = useState(!!preferred),
    [setup, prepare] = useState(false);
  const candidates = items.filter(
    (v) =>
      v.can_import &&
      !!labBackend(v.backend, "import") &&
      v.id !== (sourceProject || project) &&
      v.published === updating,
  );
  const [target, setTarget] = useState(preferred),
    [confirmed, confirm] = useState(false),
    [busy, setBusy] = useState(false),
    [failure, setFailure] = useState(""),
    [job, setJob] = useState("");
  const dest = candidates.find((v) => v.id === target);
  function choose(id: string) {
    setTarget(id);
    confirm(false);
    review(false);
    setKey(crypto.randomUUID());
    setFailure("");
  }
  const [key, setKey] = useState(crypto.randomUUID());
  async function transfer() {
    if (!dest || dest.update_reason || !confirmed || (mixed && !reviewed))
      return;
    setBusy(true);
    setFailure("");
    try {
      const value = await labJob(
        request,
        "projects/" +
          target +
          (reference ? "/source-use-jobs" : "/lab-copy-jobs"),
        {
          ...(reference
            ? {
                material_id: ident,
                source_project: sourceProject,
                expected_base: dest.current,
              }
            : {
                source_job: ident,
                sha256: file.sha256,
                confirm_sources: mixed && reviewed,
              }),
          backend: dest.backend,
          revision: dest.revision,
          request_key: key,
          confirm_disclosure: confirmed,
          destination_mode: updating ? "update" : "new",
        },
      );
      setJob(value.id);
    } catch (e) {
      setFailure((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section
      aria-label="仮想ラボへの受渡し"
      style={{ overflowWrap: "anywhere" }}
    >
      <Title headingLevel="h3">仮想ラボを構築する</Title>
      {sourceName && <p>資料の作成元　{sourceName}</p>}
      <p>
        この資料を使い、別の専用 Project
        で生成条件を確認します。ダウンロードは不要です。
      </p>
      {!reference && (
        <p>
          作成結果 {ident} ／ SHA-256 {file.sha256}。別環境では下の archive
          と照合値を取得し、受取先で検証・取込してください。
        </p>
      )}
      {warning && <Alert isInline variant="warning" title={warning} />}
      {(failure || error) && (
        <Alert isInline variant="danger" title={failure || error} />
      )}
      {!job && (
        <fieldset disabled={busy} className="lab-destination">
          <FormGroup fieldId="lab-mode" label="作成方法">
            <FormSelect
              id="lab-mode"
              value={updating ? "update" : "new"}
              onChange={(_, v) => {
                update(v === "update");
                choose("");
                prepare(false);
              }}
            >
              <FormSelectOption value="new" label="新しいラボを作成" />
              <FormSelectOption value="update" label="既存の仮想ラボを更新" />
            </FormSelect>
          </FormGroup>
          {setup ? null : loading ? (
            <p role="status">受取先を確認中…</p>
          ) : (
            !error && (
              <Destination
                updating={updating}
                items={candidates}
                target={target}
                change={(id) => {
                  choose(id);
                  prepare(false);
                }}
              />
            )
          )}
          {!updating && (
            <Button
              variant="secondary"
              onClick={() => {
                prepare(!setup);
                choose("");
              }}
            >
              {setup ? "準備を閉じる" : "専用 Project を作成・初期化"}
            </Button>
          )}
          {setup && (
            <LabSetup
              ready={(id) => {
                prepare(false);
                reload();
                choose(id);
              }}
            />
          )}
          <p>
            {dest && <strong>取込先・台帳の公開先　{dest.name} ／ </strong>}
            {dest?.published
              ? "このラボの更新用に取り込みます。別ラボにする場合は空の Project を選択してください。"
              : "台帳公開・起動は別操作です。"}
          </p>
          {dest?.current && (
            <CompareInput
              key={dest.id + dest.current + ident}
              lab={dest}
              kind={reference ? "reference" : "package"}
              source={sourceProject || project}
              generation={ident}
            />
          )}
          {dest?.update_reason && (
            <Alert variant="warning" isInline title={dest.update_reason} />
          )}
          {mixed && (
            <Checkbox
              id="lab-confirm-sources"
              label="機器別の取得日時と採用元（最新・補完）を確認した"
              isChecked={reviewed}
              onChange={(_, v) => review(v)}
            />
          )}
          <Checkbox
            id="transfer-disclosure"
            isDisabled={!dest || setup || loading || !!dest.update_reason}
            isChecked={confirmed}
            onChange={(_, v) => confirm(v)}
            label="機器名・IP・変換前の機器設定を受取先の利用者に開示できることを確認した"
          />
          <Button
            isDisabled={
              !dest ||
              !!dest.update_reason ||
              !confirmed ||
              busy ||
              loading ||
              setup ||
              (mixed && !reviewed)
            }
            onClick={transfer}
          >
            検証してラボに取り込む
          </Button>{" "}
          <Button
            variant="link"
            onClick={() => {
              choose("");
              prepare(false);
            }}
          >
            中止
          </Button>
        </fieldset>
      )}
      {job && (
        <>
          <p>
            受取先：{dest?.name} ／ 取込 ID：{job}
          </p>
          <LabReceiver.Provider value={dest || null}>
            <InlineJob key={job} ident={job} request={request} />
          </LabReceiver.Provider>
        </>
      )}
    </section>
  );
}

function CloneResult({
  request,
  job,
  target,
  select,
}: {
  request: Request;
  job: string;
  target: string;
  select: (id: string) => void;
}) {
  const { job: state, error } = useJobState(job, request);
  return (
    <>
      <p>
        複製 job {job} ／ {state?.state || "受付済み"}
      </p>
      {(error || state?.error) && (
        <Alert variant="danger" isInline title={error || state.error} />
      )}
      {state?.state === "succeeded" && (
        <Button onClick={() => select(target)}>複製先の公開候補へ</Button>
      )}
      {["running", "queued"].includes(state?.state) && (
        <Button
          onClick={() =>
            request("jobs/" + job + "/cancel", { reason: "ラボ複製を中断" })
          }
        >
          複製を中断
        </Button>
      )}
    </>
  );
}

function Clone({
  reload,
  request,
  items,
  source,
  plan,
  select,
}: {
  request: Request;
  items: Lab[];
  reload: () => void;
  source: Lab;
  plan: Plan;
  select: (id: string) => void;
}) {
  const [target, setTarget] = useState(""),
    [lab, setLab] = useState(""),
    [subnet, setSubnet] = useState("");
  const [confirmed, confirm] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [job, setJob] = useState(""),
    [cli, setCli] = useState("");
  const [key, setKey] = useState(crypto.randomUUID());
  const [names, setNames] = useState<string[]>([]);
  const [chosen, choose] = useState<string[]>([]);
  useEffect(() => {
    let live = true;
    setNames([]);
    choose([]);
    reset();
    request("projects/" + source.id + "/lab-plan?plan_id=" + plan.plan_id)
      .then((v) => {
        if (live && v.data.generation_id === plan.generation_id) {
          const hosts = v.data.rows.map((r: any) => r.hostname);
          setNames(hosts);
          choose(hosts);
        }
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [source.id, plan.plan_id]);
  function reset() {
    setCli("");
    setError("");
    confirm(false);
    setKey(crypto.randomUUID());
  }
  async function submit(preview: boolean) {
    const dest = items.find((v) => v.id === target);
    if (!dest) return;
    setBusy(true);
    setError("");
    try {
      const path =
        "projects/" + target + (preview ? "/lab-clone-cli" : "/lab-clone-jobs");
      const payload = {
        backend: dest.backend,
        source_project: source.id,
        source_revision: source.revision,
        source_plan: plan.plan_id,
        generation_id: plan.generation_id,
        lab_id: lab,
        management_subnet: subnet,
        ...(chosen.length !== names.length ? { target_hosts: chosen } : {}),
        revision: dest.revision,
        request_key: key,
        confirm_disclosure: confirmed,
      };
      const result = preview
        ? await request(path, payload)
        : await labJob(request, path, payload);
      if (preview) setCli(result.cli);
      else setJob(result.id);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section aria-label="選択世代の複製">
      <Title headingLevel="h3">別ラボの計画を作成</Title>
      <p>
        元は {source.name} ／ {plan.lab_id} ／ {plan.generation_id}
        。固定した入力と追加定義を再利用します。権限・認証・稼働先・点検結果は引き継ぎません。
      </p>
      <fieldset disabled={busy || !!job}>
        <Destination
          items={items.filter(
            (v) =>
              v.can_import && !v.pending && !v.published && v.id !== source.id,
          )}
          target={target}
          change={(v) => {
            reset();
            setTarget(v);
          }}
        />
        <details>
          <summary>複製先の専用 Project を準備</summary>
          <LabSetup
            ready={(id) => {
              reset();
              reload();
              setTarget(id);
            }}
          />
        </details>
        <FormGroup label="新しい Lab ID" fieldId="clone-id">
          <TextInput
            id="clone-id"
            value={lab}
            onChange={(_, v) => {
              reset();
              setLab(v);
            }}
          />
        </FormGroup>
        <FormGroup label="複製先の管理 IPv4 subnet" fieldId="clone-net">
          <TextInput
            id="clone-net"
            placeholder="198.51.100.0/24"
            value={subnet}
            onChange={(_, v) => {
              reset();
              setSubnet(v);
            }}
          />
        </FormGroup>
        <details>
          <summary>
            複製する機器　{chosen.length} / {names.length} 台
          </summary>
          <p>
            複製先には元の Package 全体が保存されます。追加済み Linux・kind
            の接続先は除外できません。
          </p>
          {names.map((h) => (
            <div key={h}>
              <label>
                <input
                  type="checkbox"
                  checked={chosen.includes(h)}
                  onChange={(e) => {
                    reset();
                    choose(
                      e.target.checked
                        ? [...chosen, h]
                        : chosen.filter((x) => x !== h),
                    );
                  }}
                />{" "}
                {h}
              </label>
            </div>
          ))}
        </details>
        <Checkbox
          id="clone-confirm"
          isChecked={confirmed}
          onChange={(_, v) => confirm(v)}
          label="別の管理網を指定し、機器名・IP・設定を受取先に開示できることを確認した"
        />
        <Button
          variant="secondary"
          isDisabled={!chosen.length || busy || !target || !lab || !subnet}
          onClick={() => submit(true)}
        >
          複製の同等 CLI
        </Button>{" "}
        <Button
          isDisabled={
            !chosen.length || !confirmed || busy || !target || !lab || !subnet
          }
          onClick={() => submit(false)}
        >
          選択世代から複製
        </Button>
      </fieldset>
      {cli && (
        <>
          <p>
            両 Project を読める管理サーバーで実行します。OS の権限が必要です。
          </p>
          <CliCode label="複製の CLI" code={cli} />
        </>
      )}
      {error && <Alert variant="danger" isInline title={error} />}
      {job && (
        <CloneResult
          request={request}
          job={job}
          select={select}
          target={target}
        />
      )}
    </section>
  );
}

function LabActivity({ lab }: { lab: Lab }) {
  const { request, open } = useLabNavigation();
  const [shown, show] = useState(false);
  const [entries, setEntries] = useState<any[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [issue, setIssue] = useState("");
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [focus, setFocus] = useState("");
  const [receipt, setReceipt] = useState<any>(null);
  async function load(before: string | null = null, lookup = false) {
    setBusy(true);
    setIssue("");
    setFocus("");
    setReceipt(null);
    const path = `projects/${lab.id}`;
    try {
      if (lookup) {
        const value = await request(path + "/lab-receipt", {
          request_key: key.trim(),
        });
        setReceipt(value);
      } else {
        const reply = await request(
          path + "/lab-activity" + (before ? "?before=" + before : ""),
        );
        setEntries((old) => (before ? [...old, ...reply.items] : reply.items));
        setCursor(reply.next_before);
      }
    } catch (e: any) {
      setEntries([]);
      setCursor(null);
      setIssue(e.message);
    } finally {
      setBusy(false);
    }
  }
  const backend = labBackend(lab.backend, "generate");
  return (
    <section aria-label="実行履歴・再開">
      <Button
        variant="link"
        onClick={() => {
          show(!shown);
          if (!shown) void load();
        }}
      >
        実行履歴・再開
      </Button>
      {shown && (
        <>
          <p>
            結果が不明なときは再送せず、受付キーかジョブ ID
            で確認してください。失敗・中断した試行も残ります。
          </p>
          <label htmlFor="lab-receipt">受付キー</label>
          <input
            id="lab-receipt"
            disabled={busy}
            value={key}
            onChange={(e) => {
              setKey(e.target.value);
              setReceipt(null);
            }}
          />
          <Button
            isDisabled={busy || !key.trim()}
            onClick={() => load(null, true)}
          >
            受付を照合
          </Button>
          <Button variant="secondary" isDisabled={busy} onClick={() => load()}>
            状態を更新
          </Button>
          {issue && <Alert isInline variant="warning" title={issue} />}
          {busy && <p role="status">履歴を確認中…</p>}
          {receipt && (
            <p role="status">
              {receipt.id} ／ {receipt.kind} ／ {receipt.state}
            </p>
          )}
          {!busy && !issue && !entries.length && (
            <p>参照できる実行履歴はありません。</p>
          )}
          <ul>
            {entries.map((j) => (
              <li key={j.id}>
                {j.created} ／ {j.mode} ／ {j.id} ／ {j.state}
                {j.plan_id && " ／ 計画 " + j.plan_id}
                {j.state === "succeeded" && j.issue && <p>{j.issue}</p>}
                {j.state !== "succeeded" && (
                  <Button variant="link" onClick={() => setFocus(j.id)}>
                    状態・失敗理由を確認
                  </Button>
                )}
                {backend && !j.issue && j.kind === "evidence-import" && (
                  <Button
                    variant="link"
                    onClick={() =>
                      open({
                        page: backend.inputs,
                        project: lab.id,
                        imported: j.id,
                      })
                    }
                  >
                    この取込から再開
                  </Button>
                )}
                {["failed", "cancelled"].includes(j.state) &&
                  (j.source_job && backend ? (
                    <Button
                      variant="link"
                      onClick={() =>
                        open({
                          page: backend.inputs,
                          project: lab.id,
                          imported: j.source_job,
                        })
                      }
                    >
                      取込結果から再計画
                    </Button>
                  ) : (
                    <Button
                      variant="link"
                      onClick={() =>
                        open({
                          page: j.mode === "複製" ? "lab-list" : "lab-create",
                          project: j.source_project || lab.id,
                          update:
                            j.mode === "直接受渡し" && lab.published
                              ? lab.id
                              : undefined,
                          source:
                            j.mode === "直接受渡し"
                              ? "saved"
                              : j.mode === "生成"
                                ? "imported"
                                : "external",
                        })
                      }
                    >
                      {j.mode === "複製"
                        ? "複製元を選び直す"
                        : "受取先・資料を再確認"}
                    </Button>
                  ))}
                {j.state === "unknown" && (
                  <p>実行結果が不明です。公開履歴と照合してください。</p>
                )}
              </li>
            ))}
          </ul>
          {cursor && (
            <Button
              isDisabled={busy}
              variant="link"
              onClick={() => load(cursor)}
            >
              以前の履歴を表示
            </Button>
          )}
          {focus && (
            <InlineJob
              key={focus}
              ident={focus}
              request={request}
              showResult={false}
            />
          )}
        </>
      )}
    </section>
  );
}

function GenerationComparison({ project, before, after, request, close }: {
  project: string; before: Plan; after: Plan; request: Request; close: () => void;
}) {
  const base = "projects/" + project;
  const [result, setResult] = useState<any>();
  const [error, fail] = useState("");
  const [diagram, show] = useState<Plan>();
  const panel = React.useRef<HTMLElement>(null);
  useEffect(() => {
    let live = true;
    panel.current?.focus();
    request(base + "/lab-generation-comparison?" + new URLSearchParams({
      before: before.plan_id, after: after.plan_id,
    })).then(v => {
      if (!live) return;
      if (v.diff.before !== before.generation_id || v.diff.after !== after.generation_id)
        throw Error("比較する世代を選び直してください。");
      setResult(v);
    }).catch(e => { if (live) fail(e.message); });
    return () => { live = false; };
  }, [base, before, after]);
  return <section aria-label="世代の比較" ref={panel} tabIndex={-1} style={{overflowWrap:"anywhere"}}>
    <h3>{after.lab_id} の世代比較</h3>
    <p>比較元 {before.generation_id} → 比較先 {after.generation_id}</p>
    <p>閲覧専用です。台帳公開の基準は変わりません。</p>
    <Button variant="link" onClick={close}>比較を閉じる</Button>
    {error ? <Alert isInline variant="danger" title={error}/> : !result ?
      <p role="status">両方の世代を照合しています…</p> : <>
      <p>結線の追加 {result.diff.links.added.length} 件 ／ 削除 {result.diff.links.removed.length} 件　
        管理 IP の変更 {result.addresses.length} 件</p>
      {result.addresses.map((r:any) => <p key={r.host}>{r.host}　{r.before || "なし"} → {r.after || "なし"}</p>)}
      <div className="lab-actions">
        <Button variant="secondary" onClick={()=>show(before)}>比較元の構成図</Button>
        <Button variant="secondary" onClick={()=>show(after)}>比較先の構成図</Button>
      </div>
      {diagram && <GeneratedDiagram key={diagram.plan_id} auto base={base}
        data={{ ...diagram, rows: result.rows[diagram.plan_id] }} request={request} />}
      <h4>Containerlab YAML</h4>
      <ConfigDiff diff={result.yaml_diff} leftLabel="比較元" rightLabel="比較先" shortLabels={["元","先"]}
        emptyMessage="生成 YAML は同じです。"/>
      <LabConfigChanges plan={{...after, request, base}} configs={result.diff.configs} hasPrevious comparison />
    </>}
  </section>;
}

function RelatedContent({project}: {project:string}) {
  const {request} = useLabNavigation();
  const {items, loading, error, warning, reload} = useLabs(request);
  return <>
    {warning && <Alert isInline variant="warning" title={warning}/>}
    {error ? <Alert isInline variant="danger" title={error}/> :
     loading ? <p role="status">公開中の関係を照合中…</p> : <LineageMap items={items} project={project}/>}
    <Button variant="link" isDisabled={loading} onClick={reload}>関係を再取得</Button>
  </>;
}

export function RelatedLabs({project}: {project:string}) {
  const [shown,show] = useState(false);
  return <details onToggle={e=>show(e.currentTarget.open)}>
    <summary>関連ラボと作成元を確認</summary>
    {shown && <RelatedContent project={project}/>}
  </details>;
}

export function VirtualLabs({
  resetEditor,
  draftPanel,
  project,
  request,
  select,
  openPlan: showPlan,
  progressVersion,
  closePlan,
  activePlan,
  locked,
  create,
  inputs,
  createLab,
  inspect,
  revision,
}: {
  project: string;
  request: Request;
  select: (id: string) => void;
  resetEditor: () => void;
  draftPanel?: React.ReactNode;
  progressVersion: number;
  openPlan: (p: Plan, runtime?: boolean, resume?: ResumeLaunch) => void;
  closePlan: () => void;
  activePlan?: string;
  locked: boolean;
  create: () => void;
  inputs: () => void;
  createLab: () => void;
  inspect: (draft: CollectionDraft) => void;
  revision: string;
}) {
  const { items, error, warning, loading, reload } = useLabs(request);
  const { admin, open } = useLabNavigation();
  const chosen = items.find((v) => v.id === project);
  const [display, setDisplay] = useState<"lab" | "source" | "map">("lab");
  const bySource = display==="source";
  const grouped = bySource
    ? [...items].sort(
        (a, b) =>
          (a.source_name || "").localeCompare(b.source_name || "", "ja") ||
          (a.source_project || "").localeCompare(b.source_project || ""),
      )
    : items;
  const [selectedPlan, selectPlan] = useState("");
  function openPlan(plan: Plan, runtime?: boolean, resume?: ResumeLaunch) {
    selectPlan(plan.plan_id);
    showPlan(plan, runtime, resume);
  }
  const [page, move] = useState(0),
    [history, setHistory] = useState<any>(null),
    [failure, setFailure] = useState(""),
    [clone, setClone] = useState<Plan | null>(null);
  const [before, compareFrom] = useState<Plan>();
  const [after, compareTo] = useState<Plan>();
  function clearComparison() { compareFrom(undefined); compareTo(undefined); }
  useEffect(clearComparison, [project, revision]);
  const [historyBusy, waiting] = useState(false);
  const [resetMessage,notifyReset]=useState("");
  useEffect(()=>notifyReset(""),[project]);
  const historyRevision = revision || chosen?.current || "";
  const [destinations, setDestinations] = useState<any[]>([]);
  const [placements, placed] = useState<Placement[] | null>();
  useEffect(() => {
    const requestedAt = performance.now();
    let active = true;
    placed(undefined);
    if (chosen?.backend === "containerlab" && history?.plans.length)
      request("projects/" + project + "/lab-transfer-servers?progress=true")
        .then(v=>{if(active){setDestinations(v.items);placed([...withProgress(v, requestedAt), ...(v.previous_placements ?? [])])}})
        .catch(()=>{if(active)placed(null)});
    return ()=>{active=false};
  },[project,chosen,history,progressVersion]);
  useEffect(() => {
    let live = true;
    setHistory(null);
    setClone(null);
    setFailure("");
    waiting(false);
    let timer: number | undefined;
    function readHistory(retry: boolean) {
      request("projects/" + project + "/lab-history?limit=10&offset=" + page)
        .then((v) => {
          if (!live) return;
          if (chosen && (v.project_id !== project || v.current !== chosen.current || v.revision !== chosen.revision || !!v.pending !== chosen.pending)) {
            setFailure("台帳または登録情報が変わりました。「一覧を更新」してから世代を選び直してください。");
            return;
          }
          setHistory(v);
        })
        .catch((e: APIError) => {
          if (!live) return;
          if (retry && e.status === 503 && e.code === "WEBUI_STORAGE_UNAVAILABLE" &&
              e.retryAfter === "1") {
            waiting(true);
            timer = window.setTimeout(() => readHistory(false), 1000);
          } else setFailure(e.message);
        });
    }
    if (chosen) readHistory(true);
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [project, chosen, page, historyRevision]);
  return (
    <section style={{ overflowWrap: "anywhere" }}>
      <Title headingLevel="h1">仮想ラボ一覧</Title>
      {resetMessage && <Alert variant="success" isInline title={resetMessage}>
        <Button variant="link" onClick={()=>open({page:"lab-project",project})}>新しいラボを作成</Button>
      </Alert>}
      <p>
        Containerlab の専用 Project
        を選びます。登録には管理者、初期化と生成にはオーナーの権限が必要です。
      </p>
      <div className="lab-actions">
        <Button onClick={createLab}>ラボを作成</Button>
        <Button
          variant="secondary"
          onClick={() => open({ page: "lab-create", source: "reference" })}
        >
          作成元の資料を管理
        </Button>
        <Button variant="secondary" isDisabled={loading} onClick={reload}>
          一覧を更新
        </Button>
        <Button variant="secondary" onClick={inputs}>
          Containerlab の設定を開く
        </Button>
        {admin && (
          <Button variant="link" onClick={create}>
            Project 管理を開く
          </Button>
        )}
      </div>
      <p>
        収集済みデータや Package
        は「ラボを作成」から利用できます。複製は元のラボを選び、履歴の「別ラボへ複製」へ進みます。
      </p>
      <p>
        外部管理のラボは IP
        重複、経路、所有を確認できない場合、機器アクセスを無効にして「収集・正常性確認」で取得済みログをアップロードしてください。
        通常の lab 台帳での点検は接続先の非重複を確認できた場合に限ります。
      </p>
      {warning && <Alert isInline variant="warning" title={warning} />}
      {admin && warning && !chosen && project && <ResumeLabReset key={project} project={project} reload={()=>{resetEditor();reload();}}/>}
      {(error || failure) && (
        <Alert isInline variant="warning" title={error || failure} />
      )}
      {loading && <p role="status">ラボ一覧を取得中…</p>}
      {!loading && !error && !warning && !items.length && (
        <p>
          管理できる専用 Project
          はありません。登録・初期化と台帳変更・機密参照権限を確認してください。
        </p>
      )}
      {items.length > 0 && (
        <div className="lab-actions" role="group" aria-label="一覧の表示順">
          <Button
            variant={display==="lab" ? "primary" : "secondary"}
            aria-pressed={display==="lab"}
            onClick={() => setDisplay("lab")}
          >
            ラボ別
          </Button>
          <Button
            variant={bySource ? "primary" : "secondary"}
            aria-pressed={bySource}
            onClick={() => setDisplay("source")}
          >
            作成元別
          </Button>
          <Button variant={display==="map" ? "primary":"secondary"} aria-pressed={display==="map"}
            onClick={()=>setDisplay("map")}>関係図</Button>
        </div>
      )}
      {display==="map" ? <LineageMap items={grouped} onHistory={id=>{setDisplay("lab");select(id);}}/> : grouped.map((v, i) => (
        <div key={v.id} className="lab-summary lab-project-summary">
          {bySource &&
            v.source_project &&
            v.source_project !== grouped[i - 1]?.source_project && (
              <Title headingLevel="h2">
                {v.source_name}（{v.source_project}）
              </Title>
            )}
          <Button
            key={v.id}
            variant={v.id === project ? "primary" : "secondary"}
            onClick={() => select(v.id)}
          >
            {v.name} ／ {labBackends.find((b) => b.id === v.backend)?.title} ／{" "}
            {v.pending ? "公開途中" : v.published ? "台帳公開済み" : "未公開"}
          </Button>
          <p>
            作成元　{v.origin || (v.published ? "確認不可" : "未作成")} ／
            稼働先　{v.binding}
            {v.checked_at &&
              " ／ 最終照合 " + new Date(v.checked_at).toLocaleString()}
          </p>
          {v.policy && (
            <p>
              用途　{purposes[v.policy.purpose]} ／{" "}
              {v.policy.pinned ? "採用世代を固定中" : "固定なし"}
              {v.policy.observed_from &&
                " ／ 観測期間 " +
                  v.policy.observed_from +
                  " ～ " +
                  v.policy.observed_until}
            </p>
          )}
          {v.material_sha256 && (
            <details>
              <summary>資料世代　{v.material_sha256.slice(0, 12)}…</summary>
              <p>資料の SHA-256　{v.material_sha256}</p>
              {v.cloned_generation && (
                <p>複製元の生成世代　{v.cloned_generation}</p>
              )}
              <p>ラボの生成世代　{v.generation}</p>
            </details>
          )}
          <p>
            最終点検{"　"}
            {v.inspection ? (
              <>
                {new Date(v.inspection.at).toLocaleString()} ／{" "}
                {v.inspection.assessment ||
                  (v.inspection.state === "succeeded"
                    ? v.inspection.available
                      ? "判定不能"
                      : "結果取得不可"
                    : v.inspection.state)}
                {v.inspection.matches
                  ? "（現行）"
                  : "（別世代・稼働先または照合不能）"}{" "}
                ／ 台帳 {v.inspection.plan}
              </>
            ) : v.published && !v.generation ? (
              "判定不能"
            ) : (
              "未点検"
            )}
          </p>
          {chosen?.id !== v.id || !history?.plans.length ? <p>
            次の操作{"　"}
            {v.update_reason ||
              (v.published
                ? "詳細で更新、複製または点検を選択"
                : "資料の取込または公開候補の確認")}
          </p> : null}
        </div>
      ))}
      {chosen && !history && !failure && (
        <p role="status">{chosen.name} の計画履歴を取得中…{historyBusy && " 管理データが使用中のため、履歴を 1 回だけ再取得します。"}</p>
      )}
      {history && chosen && history.project_id === chosen.id && (
        <>
          <Title headingLevel="h2">{chosen.name} の履歴</Title>
          {!!history.plans.length && <LabStages
            key={[project, page, history.current, history.revision].join("-")}
            lab={chosen} plans={history.plans} destinations={destinations} placements={placements} binding={history.binding}
            selected={selectedPlan || activePlan} locked={locked}
            select={id => { closePlan(); selectPlan(id); setClone(null); }}
            openPlan={(plan, runtime, resume) => { setClone(null); openPlan(plan, runtime, resume); }}
            reload={reload}
          />}
          {admin && chosen.backend==="containerlab" && !history.pending && <LabReset
            key={[project,history.revision,page].join("-")} project={project}
            labs={Array.from(new Set<string>(history.plans.map((v:Plan)=>v.lab_id)))}
            done={message=>{
              resetEditor();
              notifyReset(message);
              setHistory(null);
              setClone(null);
              clearComparison();
              move(0);
              reload();
            }}
          />}
          {draftPanel}
          {history.plans.length > 0 && <p>編集・再生成の元にする行を選んでください。再開しても転送や起動は行いません。転送履歴は自分が実行用に配置した直近 100 件のうち、現在の登録と一致する記録です。</p>}
          {chosen.policy && (
            <PolicyEditor
              key={[chosen.id, chosen.current, chosen.policy.revision].join(
                "-",
              )}
              lab={chosen}
              policy={chosen.policy}
              reload={reload}
            />
          )}
          {chosen.current && <p>撤去は現行台帳の「稼働状況・操作」から行います。固定 IP は撤去後も予約されます。</p>}
          {chosen.current && (
            <CompareLabs
              key={chosen.id + chosen.current}
              current={chosen}
              items={items}
            />
          )}
          <LabActivity key={chosen.id} lab={chosen} />
          {chosen.generation && (
            <p>
              現行世代　{chosen.generation} ／ 台帳　{chosen.current}
            </p>
          )}
          {chosen.current &&
            !chosen.update_reason &&
            chosen.can_import &&
            labBackend(chosen.backend, "import") && (
              <Button
                variant="secondary"
                onClick={() => open({ page: "lab-create", update: chosen.id })}
              >
                収集資料を更新
              </Button>
            )}
          <p>
            稼働先　
            {chosen.binding === "照合不能" || history.pending
              ? chosen.binding
              : history.binding
                ? history.binding.server_id +
                  " / " +
                  history.binding.instance_id +
                  "　最終照合 " +
                  history.binding.observed_at +
                  "（現在の稼働は未確認）"
                : "未登録。起動後に照合・公開するまで機器点検はできません。"}
          </p>
          {history.current &&
            !history.pending &&
            chosen.binding !== "照合不能" &&
            labBackend(chosen.backend, "inspect") && (
              <LabInspection
                key={JSON.stringify([
                  project,
                  history.current,
                  history.binding?.id,
                  history.binding?.registration_matches,
                ])}
                project={project}
                request={request}
                history={history}
                inspect={inspect}
              />
            )}
          <details>
            <summary>履歴の同等 CLI</summary>
            <CliCode label="履歴 CLI" code={history.cli} />
          </details>
          {before && <div>
            <p>比較元　{before.lab_id} ／ {before.generation_id}　同じラボの行で「この世代と比較」を選択してください。</p>
            {!after && <Button variant="link" onClick={clearComparison}>比較をキャンセル</Button>}
            {after && <GenerationComparison key={before.plan_id+after.plan_id} project={project}
              before={before} after={after} request={request} close={clearComparison}/>}
          </div>}
          {!history.plans.length && <p>保存した計画はありません。</p>}
          <div style={{ overflowX: "auto" }}>
            <table
              className="pf-v6-c-table pf-m-compact"
              aria-label="ラボの計画履歴"
            >
              <thead>
                <tr>
                  <th>ラボ・作成時刻</th>
                  <th>計画 ID ／生成世代</th>
                  <th>台帳</th>
                  <th>保存済みの進捗</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {history.plans.map((v: Plan) => {
                  const { servers, bound, canCheck, previous } = planProgress(v, chosen, placements, history.binding);
                  return (
                  <tr key={v.plan_id}>
                    <td>
                      {v.lab_id}（{v.devices} 台）
                      <br />
                      {new Date(v.created * 1000).toLocaleString()}
                    </td>
                    <td>
                      {v.plan_id}
                      <br />
                      {v.generation_id}
                    </td>
                    <td>
                      {labels[v.status]}
                      <br />
                      {v.reason}
                    </td>
                    <td>
                      生成済み<br/>
                      {bound ? (canCheck ? "稼働先の記録あり（再照合が必要）" : "稼働先の記録あり（登録・転送履歴を確認）") :
                        servers.length ? "転送済み（履歴） "+servers.join("、") :
                        previous ? "旧版に転送済み（"+previous.server_id+" ／ revision "+previous.server_revision+"）" :
                        placements===null ? "転送状況は未確認" :
                        placements ? "自分の直近の転送記録なし" : "転送履歴を確認中…"}
                    </td>
                    <td>
                      {!history.pending && (!bound || canCheck) && (v.status==="current" || v.publishable) &&
                        <Button variant="secondary" isDisabled={placements===undefined} onClick={()=>{setClone(null);openPlan(v,bound||servers.length>0||!!previous)}}>
                          {placements===undefined?"履歴を確認中…":bound?"稼働先の確認から再開":servers.length?"転送履歴から再開":previous?"配置を再確認":"生成結果から再開"}
                        </Button>}
                      <Button
                        variant="link"
                        onClick={() => {
                          setClone(null);
                          openPlan(v);
                        }}
                      >
                        差分・詳細を開く
                      </Button>
                      {!history.pending && (v.status === "current" || v.status === "candidate") && (
                        <>
                          <Button variant="link" onClick={()=>open({page:"lab-project",project,editPlan:v.plan_id})}>構成を編集</Button>
                          <Button variant="link" onClick={()=>open({page:"lab-project",project,editPlan:v.plan_id,regenerate:true})}>最新仕様で再生成</Button>
                          <Button variant="link" onClick={()=>open({page:"lab-project",project,editPlan:v.plan_id,resetConditions:true})}>生成条件を初期化</Button>
                        </>
                      )}
                      {!history.pending && v.status==="published" &&
                        <Button variant="link" onClick={()=>open({page:"lab-project",project,editPlan:v.plan_id,restore:true})}>この世代から復元計画を作成</Button>}
                      {!history.pending && (!before ?
                        <Button variant="link" onClick={()=>compareFrom(v)}>世代を比較</Button> :
                        before.lab_id===v.lab_id && before.plan_id!==v.plan_id &&
                        <Button variant="link" onClick={()=>compareTo(v)}>この世代と比較</Button>)}
                      {v.status === "current" && (
                        <Button variant="link" onClick={() => {
                          setClone(null);
                          openPlan(v, true);
                        }}>稼働状況・操作</Button>
                      )}
                      {chosen.can_export &&
                        !history.pending &&
                        labBackend(chosen.backend, "clone") && (
                          <Button variant="link" onClick={() => setClone(v)}>
                            別ラボへ複製
                          </Button>
                        )}
                    </td>
                  </tr>
                )})}
              </tbody>
            </table>
          </div>
          {page > 0 && (
            <Button variant="link" onClick={() => move(page - 10)}>
              前の 10 件
            </Button>
          )}
          {history.has_more && (
            <Button variant="link" onClick={() => move(page + 10)}>
              次の 10 件
            </Button>
          )}
          {clone && (
            <Clone
              key={clone.plan_id}
              source={{ ...chosen, revision: history.revision }}
              select={select}
              items={items}
              reload={reload}
              plan={clone}
              request={request}
            />
          )}
        </>
      )}
    </section>
  );
}

const purposes: Record<string, string> = {
  unspecified: "未指定",
  normal: "正常時",
  incident: "障害時",
  recovered: "復旧後",
  design: "設計検証",
};
type LabPolicy = {
  purpose: string;
  pinned: boolean;
  revision: number;
  observed_from: string | null;
  observed_until: string | null;
};
function PolicyEditor({
  lab,
  policy,
  reload,
}: {
  lab: Lab;
  policy: LabPolicy;
  reload: () => void;
}) {
  const { request } = useLabNavigation();
  const [purpose, choose] = useState(policy.purpose),
    [pinned, pin] = useState(policy.pinned),
    [start, from] = useState(policy.observed_from || ""),
    [end, until] = useState(policy.observed_until || ""),
    [error, fail] = useState(""),
    [busy, wait] = useState(false),
    [cli, done] = useState("");
  async function submit() {
    wait(true);
    fail("");
    try {
      const result = await request("projects/" + lab.id + "/lab-policy", {
        base: lab.current,
        request_key: crypto.randomUUID(),
        revision: policy.revision,
        purpose,
        pinned,
        observed_from: start.trim() || null,
        observed_until: end.trim() || null,
      });
      done(result.cli);
    } catch (e) {
      fail((e as Error).message);
    } finally {
      wait(false);
    }
  }
  return (
    <details>
      <summary>用途・観測期間と世代の固定</summary>
      {cli ? (
        <>
          <p role="status">
            保存しました。一覧を更新して現在の状態を確認してください。
          </p>
          <CliCode label="同等の CLI" code={cli} />
          <Button onClick={reload}>ラボ一覧を更新</Button>
        </>
      ) : (
        <fieldset disabled={busy} className="lab-source-groups">
          <legend>
            {lab.name} ／ 台帳 {lab.current}
          </legend>
          <label>
            用途
            <select value={purpose} onChange={(e) => choose(e.target.value)}>
              {Object.entries(purposes).map(([k, v]) => (
                <option value={k} key={k}>
                  {v}
                </option>
              ))}
            </select>
          </label>
          <p>
            観測期間は任意です。指定する場合はタイムゾーンを含めてください。元の取得日時は保持されます。
          </p>
          <label>
            観測開始
            <input
              value={start}
              placeholder="2026-12-24T13:00:00+09:00"
              onChange={(e) => from(e.target.value)}
            />
          </label>
          <label>
            観測終了
            <input
              value={end}
              placeholder="2026-12-24T13:10:00+09:00"
              onChange={(e) => until(e.target.value)}
            />
          </label>
          <label>
            <input
              type="checkbox"
              checked={pinned}
              onChange={(e) => pin(e.target.checked)}
            />
            採用世代を固定して更新対象から除外する
          </label>
          <p>
            設定変更後は公開前の計画を作り直してください。固定中も複製や点検は可能です。
          </p>
          {error && <Alert variant="danger" isInline title={error} />}
          <Button isDisabled={busy || !!start !== !!end} onClick={submit}>
            {policy.pinned && !pinned
              ? "固定を解除して保存"
              : "用途と固定状態を保存"}
          </Button>
        </fieldset>
      )}
    </details>
  );
}
