import React, {useState} from "react";
import {Button} from "@patternfly/react-core";

const patterns = {basic:"基本起動",l2:"L2",l3:"L3",ipv6:"IPv6",vxlan:"VXLAN",kind:"kind",endpoints:"指定端点"};
export function LabEvidence({data,run,disabled}:{data:any;run:(v:object)=>Promise<any>;disabled:boolean}){
  const [pattern,setPattern] = useState("basic"),[source,setSource]=useState(""),[destination,setDestination]=useState("");
  const [reference,setReference]=useState(false), [plan,setPlan]=useState<any>();
  const endpoints=Object.entries<any>(data.build?.nodes||{}).filter(([,n])=>["linux","ext-container"].includes(n.kind));
  const basic=pattern==="basic";
  const eligible= (name:string)=>endpoints.some(([h,node])=>name===h&&node.kind==="ext-container");
  const canSend=basic || (source && destination && source!==destination && (pattern!=="kind" || eligible(source)||eligible(destination)));
  const canExclude=data.build?.purpose==="config" && ["l3","ipv6","vxlan"].includes(pattern) &&
    Object.values<any>(data.build?.reproduction||{}).some(rows=>rows.some((r:any)=>r.mode==="new_l3vni" && r.target===null));
  async function download(format:string){
    const report=await run({report_format:format});
    if(!report || report.generation_id!==data.generation_id || report.inspection_id!==data.inspection_id)return;
    const a=document.createElement("a");
    a.href=URL.createObjectURL(new Blob([report.content],{type:format==="html"?"text/html":"text/csv"}));
    a.download="lab-"+report.inspection_id+"."+format;
    a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),1000);
  }
  return <section style={{overflowWrap:"anywhere"}}>
    <h4>元資料・生成計画・保存済み点検の比較</h4>
    <p>生成世代 {data.generation_id} ／ 通信は未確認です。設定の差異は下の機器名を開いて確認できます。</p>
    {!!data.build?.links?.length && <details>
      <summary>追加構成を含む計画の結線（{data.build.links.length} 件）</summary>
      <p>生成 YAML の両端です。保存時に確認できた LLDP は別に表示します。</p>
      <ul>{data.build.links.map(([a,b]:[string,string])=><li key={a}>{a} ↔ {b}</li>)}</ul>
    </details>}
    <Button variant="secondary" isDisabled={disabled} onClick={()=>download("html")}>HTML レポートを取得</Button>{" "}
    <Button variant="secondary" isDisabled={disabled} onClick={()=>download("csv")}>CSV レポートを取得</Button>
    <details>
      <summary>ラボ内の試験条件を確認（送信なし）</summary>
      <fieldset disabled={disabled} onChange={()=>setPlan(undefined)}>
        <label>試験内容 <select value={pattern} onChange={e=>{setReference(false);setPattern(e.target.value)}}>
          {Object.entries(patterns).map(([key,name])=><option key={key} value={key}>{name}</option>)}
        </select></label>
        {!basic && <>
          {["送信元","宛先"].map((label,i)=><label key={label}>{label}
            <select style={{maxWidth:"100%"}} value={i?destination:source} onChange={e=>(i?setDestination:setSource)(e.target.value)}>
              <option value="">選択してください</option>{endpoints.map(([name])=><option key={name}>{name}</option>)}
            </select>
          </label>)}
          {!canSend && <p>異なる Linux・kind 端点が 2 台必要です。kind 試験では片方に kind を選んでください。</p>}
          {canExclude && <label><input type="checkbox" checked={reference} onChange={e=>setReference(e.target.checked)}/>維持した New L3VNI を経由するため、この方向だけ参考測定にする</label>}
        </>}
        <Button variant="secondary" isDisabled={!canSend||disabled} onClick={async()=>setPlan(await run({probe:{pattern,source:basic?"":source,destination:basic?"":destination,reference:canExclude&&reference}}))}>試験計画を確認</Button>
        {plan && <p role="status">計画 {plan.id} ／ {plan.paths[0].required?"必須":"参考"} ／ 最大 {plan.paths[0].limit} 回、期限 {plan.timeout_seconds} 秒。実行・送信は行っていません。</p>}
      </fieldset>
    </details>
  </section>
}
