import {LabEvidence} from "./LabEvidence";
import React, { useState, useEffect } from "react";
import {
  Alert,
  Button,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { ReviewDiagram } from "./LabReview";
import { CliCode } from "./OfflineAnalysis";
import { inspectTargets, type CollectionDraft } from "./CollectionAssist";

type Request = (path: string, body?: object) => Promise<any>;
const names: Record<string, string> = {
  MATCH: "一致",
  DIFFERENT: "差異あり",
  MISSING: "未取得",
  OUT_OF_SCOPE: "対象外",
  UNKNOWN: "判定不能",
  OBSERVED: "取得済み",
  ONE_WAY: "片方向",
  EXTRA: "計画外",
  CONFLICT: "競合",
  NOT_OBSERVED: "観測なし",
};
export function LabInspection({
  project,
  history,
  request,
  inspect,
}: {
  project: string;
  history: any;
  request: Request;
  inspect: (v: CollectionDraft) => void;
}) {
  const [inventory, setInventory] = useState<any>(null),
    [diagram, setDiagram] = useState<any>(null),
    [error, setError] = useState("");
  const [result, setResult] = useState<any>(null),
    [source, setSource] = useState(""),
    [busy, setBusy] = useState(false),
    [host, setHost] = useState("");
  const [layer, view] = useState("稼働照合");
  const [sources, setSources] = useState<any[]>([]);
  const base = "projects/" + project;
  const binding = history.binding;
  useEffect(() => {
    let live = true;
    async function load() {
      const inv = await request(base + "/inventory");
      if (!live) return;
      if (!inv.lab || inv.pending || inv.current !== history.current)
        throw Error("台帳を更新して対象を再確認してください。");
      setInventory(inv);
      const diagram = await request(
        base +
          "/lab-endpoint-diagram?" +
          new URLSearchParams({
            lab_id: inv.lab.lab_id,
            generation_id: inv.lab.generation_id,
          }),
      );
      if (!live) return;
      setDiagram(diagram);
      if (binding?.registration_matches) {
        const list = await request(
          base +
            "/saved-results?" +
            new URLSearchParams({
              scope_id: project,
              input_source: "device",
              state: "succeeded",
            }),
        );
        if (live)
          setSources(
            list.items.filter(
              (v: any) => v.purpose === "inspection" && v.available,
            ),
          );
      }
    }
    load().catch((e) => {
      if (live) setError(e.message);
    });
    return () => {
      live = false;
    };
  }, [project, history]);
  async function open(fabric: string) {
    setBusy(true);
    setError("");
    try {
      const draft = await inspectTargets(request, project, project, inventory, {
        fabric,
      });
      const now = await request(base + "/lab-history?limit=1");
      if (now.current !== history.current || now.binding?.id !== binding.id)
        throw Error("稼働先が変更されています。対象を再確認してください。");
      inspect({ ...draft, labBinding: binding.id });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function compare() {
    setBusy(true);
    setError("");
    setResult(null);
    view("稼働照合");
    try {
      const value = await request(base + "/lab-compare", {
        binding_id: binding.id,
        plan_id: history.current,
        ...(source.length === 64
          ? { inspection_id: source }
          : { job_id: source }),
      });
      setResult(value);
      view("保存済み点検");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function evidence(body:object){
    setBusy(true);
    setError("");
    const data=result.data;
    try{
      const reply=await request(base+"/lab-compare",{binding_id:binding.id,plan_id:history.current,inspection_id:data.inspection_id,comparison_sha256:data.comparison_sha256,...body});
      return reply.data;
    }catch(e){
      setError((e as Error).message);
      setResult(null);
      view("稼働照合");
    }finally{setBusy(false)}
  }
  const runtime = new Map<string, any>(
    (binding?.nodes || []).map((n: any) => [n.hostname, n]),
  );
  const status = (name: string) => {
    const r = runtime.get(name);
    if (layer === "計画") return "計画";
    const review = layer === "保存済み点検" && result?.data.nodes[name];
    if (!binding || !r) return "未照合";
    if (!binding.registration_matches) return "登録要確認";
    if (!r.management_ip_matches || r.state !== "running") return "実体不一致";
    if (!review) return layer === "保存済み点検" ? "未取得" : "実体照合済み";
    if (
      review.config === "DIFFERENT" ||
      result.data.links.some(
        (v: any) =>
          [v.left[0], v.right[0]].includes(name) &&
          ["CONFLICT", "EXTRA", "NOT_OBSERVED"].includes(v.status),
      )
    )
      return "差異あり";
    if (
      review.config !== "MATCH" ||
      review.lldp !== "OBSERVED" ||
      result.data.links.some(
        (v: any) =>
          [v.left[0], v.right[0]].includes(name) && v.status !== "MATCH",
      )
    )
      return "要確認";
    return "取得範囲一致";
  };
  const model = diagram?.model;
  const display = model && {
    ...model,
    nodes: model.nodes.map((n: any) => {
      if (layer === "計画" || n.data.kind !== "device") return n;
      const state = status(n.data.hostname);
      const fill =
        state === "差異あり" || state === "実体不一致"
          ? "#ffddd8"
          : state === "取得範囲一致"
            ? "#c9f1d6"
            : state === "実体照合済み"
              ? "#d5eafa"
              : "#fff1c9";
      return { ...n, data: { ...n.data, fill } };
    }),
  };
  const observed = layer === "保存済み点検" ? result?.data : undefined;
  const node = observed?.nodes[host];
  const saved = runtime.get(host);
  return (
    <section aria-label="ラボ詳細・正常性確認">
      <Title headingLevel="h3">公開中の構成と点検</Title>
      {error && <Alert isInline variant="danger" title={error} />}
      {inventory && (
        <>
          <p>
            {inventory.lab.lab_id} ／ 世代 {inventory.lab.generation_id}
            。保存済みの情報を表示しています。現在の稼働や疎通は確認しません。
          </p>
          <div className="lab-review-tabs">
            {["計画", "稼働照合", "保存済み点検"].map((t) => (
              <button
                type="button"
                key={t}
                disabled={t === "保存済み点検" && !result}
                aria-pressed={layer === t}
                onClick={() => view(t)}
              >
                {t}
              </button>
            ))}
          </div>
          {layer !== "計画" && (
            <p>
              稼働照合日時　{binding?.observed_at || "未照合"}　
              {layer === "稼働照合"
                ? "青は実体照合済み。"
                : "緑は取得範囲の一致。結線の色は LLDP の照合結果です。"}
              黄は要確認、赤は差異です。
            </p>
          )}
          {!result && binding?.registration_matches && (
            <p>
              下の「保存済みの通常点検」で結果を選び、「公開計画と照合」を押すと点検を表示できます。
            </p>
          )}
          {diagram?.message && <p>{diagram.message}</p>}{" "}
          {diagram && (
            <ReviewDiagram
              model={display}
              onSelect={setHost}
              hosts={inventory.rows.map((r: any) => r.hostname)}
              inspection={observed}
              plan={{
                plan_id: history.current,
                generation_id: inventory.lab.generation_id,
                base,
                request,
              }}
            >
              {host && (
                <p>
                  {host}　{status(host)}{" "}
                  {layer !== "計画" && saved && (
                    <>
                      {" "}
                      ／ 保存時 {saved.state}・管理 IP{" "}
                      {saved.management_ip_matches
                        ? "一致"
                        : "未確認または不一致"}
                    </>
                  )}
                </p>
              )}
              {node && (
                <>
                  <p>
                    取得日時　{node.completed_at || "未取得"} ／ Config{" "}
                    {names[node.config]} ／ LLDP {names[node.lldp]}
                  </p>
                  <details>
                    <summary>ポートの取得結果（管理状態 ／ 運用状態）</summary>
                    {Object.entries(node.interfaces || {}).map(
                      ([port, v]: [string, any]) => (
                        <p key={port}>
                          {port}　{v.admin_state} / {v.operational_state} (
                          {v.status})
                        </p>
                      ),
                    )}
                    {!Object.keys(node.interfaces || {}).length && (
                      <p>ポート状態は未確認です。</p>
                    )}
                  </details>
                </>
              )}
            </ReviewDiagram>
          )}
          <div style={{ overflowX: "auto" }}>
            <table
              className="pf-v6-c-table pf-m-compact"
              aria-label="機器ごとの照合結果"
            >
              <thead>
                <tr>
                  <th>機器</th>
                  <th>管理 IP</th>
                  <th>照合状態</th>
                  <th>取得時刻</th>
                  <th>Config</th>
                  <th>LLDP</th>
                </tr>
              </thead>
              <tbody>
                {inventory.rows.map((row: any) => {
                  const n = observed?.nodes[row.hostname];
                  return (
                    <tr key={row.hostname}>
                      <td>{row.hostname}</td>
                      <td>{row.ip}</td>
                      <td>{status(row.hostname)}</td>
                      <td>{n?.completed_at || "—"}</td>
                      <td>{names[n?.config] || "未選択"}</td>
                      <td>{names[n?.lldp] || "未選択"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {binding && !binding.registration_matches && (
            <Alert
              isInline
              variant="warning"
              title="実行先または経路の登録を確認できません。点検前に対象を再確認してください。"
            />
          )}
          {binding?.registration_matches && (
            <>
              <p>
                Fabric
                ごとに通常の読み取り点検を開きます。機器アクセスは読み取りを選択し、ラボ用の認証と
                SSH
                ホスト鍵を確認してください。健康状態の判定は点検結果で確認します。
              </p>
              {inventory.fabrics.map((f: any) => (
                <Button key={f.id} isDisabled={busy} onClick={() => open(f.id)}>
                  {f.name} を点検する
                </Button>
              ))}
              <fieldset disabled={busy}>
                <FormGroup
                  label="保存済みの通常点検"
                  fieldId="inspection-choice"
                >
                  <FormSelect
                    id="inspection-choice"
                    value={source}
                    onChange={(_, v) => {
                      setSource(v);
                      view("稼働照合");
                      setResult(null);
                    }}
                  >
                    <FormSelectOption value="" label="結果を選択してください" />
                    {sources.map((v) => (
                      <FormSelectOption
                        key={v.id}
                        value={v.id}
                        label={
                          v.completed_at +
                          " ／ " +
                          v.target_count +
                          " 台 ／ " +
                          v.id
                        }
                      />
                    ))}
                  </FormSelect>
                </FormGroup>
                <FormGroup
                  fieldId="inspection-id"
                  label="点検 job ID または CLI の点検 ID"
                >
                  <TextInput
                    id="inspection-id"
                    value={source}
                    onChange={(_, v) => {
                      setSource(v);
                      view("稼働照合");
                      setResult(null);
                    }}
                  />
                </FormGroup>
                <Button
                  isDisabled={
                    busy || !/^([a-f0-9]{32}|[a-f0-9]{64})$/.test(source)
                  }
                  onClick={compare}
                >
                  公開計画と照合
                </Button>
              </fieldset>
            </>
          )}
          {observed && (
            <>
              <LabEvidence key={result.data.inspection_id} data={result.data} run={evidence} disabled={busy}/>
              <Title headingLevel="h4">確認済みの機器間結線と LLDP</Title>
              {!result.data.links.length && (
                <p>照合可能な機器間結線がありません。</p>
              )}
              {result.data.links.map((v: any) => (
                <p key={JSON.stringify([v.left, v.right])}>
                  {v.left.join(" ")} ↔ {v.right.join(" ")}　{names[v.status]}
                  {!v.planned && "（計画外）"}
                </p>
              ))}
              <p>
                機密情報を除去した設定行を比較します。点検後の実体や設定の変更は反映されません。
              </p>
              {Object.entries(result.data.nodes).map(
                ([name, v]: [string, any]) => (
                  <details key={name}>
                    <summary>
                      {name}　{names[v.config]}
                    </summary>
                    {Object.entries<any>(v.elements||{}).map(([id,r])=><p key={id} style={{overflowWrap:"anywhere"}}>{id}　
                      {r.source_plan && <>元と計画 {names[r.source_plan]} ／ 計画と点検 {names[r.plan_observed]} ／ </>}
                      元と点検 {names[r.source_observed]}</p>)}
                    <pre style={{ whiteSpace: "pre-wrap" }}>
                      {v.diff || "表示できる差分はありません。"}
                      {v.truncated && "（表示上限）"}
                    </pre>
                  </details>
                ),
              )}
              <p>
                同じ Project
                の管理サーバーで実行します。固定した共通保存の記録が必要です。
              </p>
              <CliCode code={result.cli} label="点検照合の同等 CLI" />
            </>
          )}
        </>
      )}
    </section>
  );
}
