import React, { useEffect, useState } from "react";
import { Alert, Button, Checkbox, FormGroup, TextInput, Title } from "@patternfly/react-core";

export function DefinitionPublication({project, get, change, open = false, onPublished}: {
  project: string; get: (path: string) => Promise<any>;
  change: (path: string, body: object, revision: number) => Promise<any>;
  open?: boolean; onPublished?: () => void;
}) {
  const [preview, setPreview] = useState<any>(null), [plan, setPlan] = useState<any>(null);
  const [error, setError] = useState(""), [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false), [expanded, setExpanded] = useState(open);
  const [reason, setReason] = useState(""), [password, setPassword] = useState(""), [ack, setAck] = useState(false);
  const [tick, setTick] = useState(0);
  useEffect(() => { if (open) setExpanded(true); }, [open]);
  useEffect(() => {
    let active = true;
    setPreview(null); setPlan(null); setAck(false); setError(""); setPassword("");
    void get(`projects/${project}/reference-changes?source=definitions`).then(value => {
      if (active) setPreview(value);
    }).catch(e => {if (active) setError(e.message);});
    return () => {active = false;};
  }, [project, tick]);
  async function publish() {
    setBusy(true); setError("");
    try {
      let current = plan;
      if (!current) {
        current = await change(`projects/${project}/reference-plan`, {
          source: "definitions", confirmation: preview.confirmation,
          revision: preview.iam_revision, reason, current_password: password,
        }, preview.iam_revision);
        setPlan(current);
        return;
      }
      await change(`projects/${project}/publish`, {
        plan_id: current.id, revision: current.iam_revision, reason, current_password: password,
      }, current.iam_revision);
      setMessage("公開台帳へ反映しました。新しく確認する収集条件に適用されます。既存 before の固定入力は維持します。");
      setTick(v => v + 1); onPublished?.();
    } catch (e: any) {setError(e.message);}
    finally {setBusy(false); setPassword("");}
  }
  return <section aria-label="定義の台帳反映">
    <Title headingLevel="h2">定義の台帳反映</Title>
    {error && <Alert isInline variant="danger" title={error} />}
    {message && <Alert isInline variant="success" title={message} />}
    {preview && <p>{preview.changed ? "保存済み・公開台帳へ未反映" : "公開台帳への未反映の定義変更はありません。"}</p>}
    <p>Project の roles・sites・fabrics の保存済み変更をまとめて確認します。公開済み hosts は維持し、再アップロードは不要です。</p>
    <Button variant="secondary" isDisabled={busy || !preview?.changed} onClick={() => setExpanded(true)}>反映内容を確認</Button>{" "}
    <Button variant="link" isDisabled={busy} onClick={() => {setMessage(""); setTick(v => v+1);}}>保存状態を再確認</Button>
    {expanded && preview?.changed && <>
      <p>基準公開版：{preview.current}</p>
      <p>対象定義：{preview.definition_files.join(", ")}</p>
      <p>維持する機器：{preview.count} 台 / 影響のある機器：{preview.updated.length} 台</p>
      <details><summary>定義ファイルの差分</summary><pre style={{whiteSpace:"pre-wrap",overflowWrap:"anywhere"}}>{preview.definition_diff}</pre></details>
      <p>取得コマンド差分の基準 profile：network-baseline-nxos + nxos-overlay。実際の収集では選択した profile を使用します。</p>
      {preview.function_changes.map((item:any) => <details key={item.hostname}>
        <summary>{item.hostname}：function・取得コマンドへの影響</summary>
        <p>公開済み function：{JSON.stringify(item.before)}</p><p>反映後 function：{JSON.stringify(item.after)}</p>
        <p>追加コマンド</p><pre>{item.added_commands.join("\n") || "なし"}</pre>
        <p>除外コマンド</p><pre>{item.removed_commands.join("\n") || "なし"}</pre>
      </details>)}
      {preview.changes.length > 0 && <details><summary>機器の分類変更</summary><pre style={{whiteSpace:"pre-wrap",overflowWrap:"anywhere"}}>{JSON.stringify(preview.changes,null,2)}</pre></details>}
      {preview.other_changes.length > 0 && <Alert isInline variant="warning" title="他のローカル変更があるため反映を保留します。上書きしません。">{preview.other_changes.join(", ")}</Alert>}
      <fieldset disabled={busy}>
        <Checkbox id="definition-publish-ack" label="対象定義と機器・function・取得コマンドへの影響を確認しました" isChecked={ack} onChange={(_,v)=>setAck(v)} />
        <FormGroup label="台帳への反映理由" fieldId="definition-publish-reason"><TextInput id="definition-publish-reason" value={reason} onChange={(_,v)=>setReason(v)} /></FormGroup>
        <FormGroup label="現在のパスワード（台帳反映）" fieldId="definition-publish-password"><TextInput id="definition-publish-password" type="password" value={password} onChange={(_,v)=>setPassword(v)} /></FormGroup>
        <Button isDisabled={!ack || !reason.trim() || !password || preview.other_changes.length>0} onClick={()=>void publish()}>{plan ? "公開台帳へ反映" : "確認した内容で反映案を作成"}</Button>
      </fieldset>
      {plan && <p>反映案 ID：{plan.id}。公開に失敗した場合は再認証して再試行できます。</p>}
      <details><summary>同等の CLI</summary><pre style={{whiteSpace:"pre-wrap",overflowWrap:"anywhere"}}>{plan?.cli || preview.cli}</pre></details>
    </>}
  </section>;
}
