import React, { useEffect, useState } from "react";
import { Alert, Button, Checkbox, FormGroup, TextInput } from "@patternfly/react-core";

export function OverlayRecovery({ ident, request, onChanged }: {ident:string; request:(path:string, body?:object)=>Promise<any>; onChanged:()=>void}) {
  const [view,setView]=useState<any>(null), [error,setError]=useState(""), [password,setPassword]=useState(""), [reason,setReason]=useState(""), [ack,setAck]=useState(false), [busy,setBusy]=useState(false);
  useEffect(()=>{let active=true; void request(`jobs/${ident}/overlay-recovery`).then(v=>{if(active)setView(v)}).catch(e=>{if(active)setError(e.message)});return()=>{active=false}},[ident]);
  async function act(action:string){setBusy(true);setError("");try{await request(`jobs/${ident}/overlay-recovery`,{action,current_password:password,reason,confirmation:view.confirmation,confirm_change_id:view.change_id,acknowledge_unverified:ack});setPassword("");onChanged()}catch(e:any){setError(e.message)}finally{setBusy(false)}}
  return <details><summary>終了後の切り戻しを再開</summary>
    <p>固定した切り戻し Config を承認者が再承認し、作業者が同じ Fabric の変更予約を取得して再開します。この承認では新しい設定投入はできません。</p>
    {error&&<Alert isInline variant="warning" title={error}/>}
    {view&&<><p>Change ID：{view.change_id}</p><details><summary>切り戻し対象・固定成果物</summary><pre>{JSON.stringify(view.summary,null,2)}</pre></details>
    <FormGroup label="再開理由"><TextInput aria-label="切り戻し再開理由" value={reason} onChange={(_,v)=>setReason(v)}/></FormGroup>
    <FormGroup label="自分のログインパスワード"><TextInput aria-label="切り戻し再開の再認証" type="password" value={password} onChange={(_,v)=>setPassword(v)}/></FormGroup>
    <Checkbox id={`recovery-ack-${ident}`} label="未検証の OS・機種を含む場合も切り戻し Config を確認しました" isChecked={ack} onChange={(_,v)=>setAck(v)}/>
    <Button isDisabled={busy||!password||!reason} onClick={()=>void act("renew")}>切り戻し専用で再承認</Button>{" "}
    <Button variant="secondary" isDisabled={busy||!password||!reason} onClick={()=>void act("reopen")}>取得した予約で切り戻しを再開</Button></>}
  </details>;
}
