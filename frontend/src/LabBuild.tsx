import React, { useEffect, useState } from "react";
import { Button } from "@patternfly/react-core";
import {
  findImage,
  normalize,
  useRequiredImages,
  type ImageInputs,
} from "./ImageDistribution";
import { ClabRefresh } from "./ClabRefresh";
import { observation } from "./ClabStatus";
import { useLabNavigation, type Request } from "./LabNavigation";

export type BuildTarget = { id: string; revision: number };
export type BuildChoice = {
  scope: "generate" | "transfer" | "start";
  target?: BuildTarget;
};
export type Requirements = {
  cpu: number;
  memory_mib: number;
  docker_gib: number;
  breakdown?: string[];
  execution_gib: number;
};
type Server = BuildTarget & { cpu_ratio?: string; kind_access_required?:boolean; kind_profiles?: {id:string;mode:string;default:string;registry:string;pull_secret:string;approved_image:string;mirrors:string;ca:string}[]; name: string; transport: string };
type Records = {
  servers: Server[];
  projects: {id:string;name:string}[];
  placements: any[];
  items: any[];
  images: any[];
};

function imageCheck(ref: string, snapshot: any, catalog: any[]) {
  if (!ref) return { ref: "Image 未指定", note: "設定を確認してください" };
  const [repo, digest] = normalize(ref).split("@");
  const matches = catalog.filter((i) =>
    digest
      ? normalize(i.inspection.reference).split(":").slice(0, -1).join(":") ===
          repo && i.inspection.manifest_digest === digest
      : normalize(i.inspection.reference) === repo,
  );
  const archive = matches.length === 1 ? matches[0].inspection : null;
  const found = findImage(ref, snapshot);
  if (!snapshot?.image_inventory_complete) return { ref, note: "未確認" };
  if (!found)
    return {
      ref,
      note: archive ? "不足・導入前確認へ" : "不足・登録内容を確認",
      bytes: archive?.archive_bytes,
      missing: true,
    };
  if (matches.length > 1)
    return { ref, note: "複数の登録候補があります。実体を確認してください" };
  if (archive && found.image_id !== archive.image_config_digest && found.image_id !== archive.manifest_digest)
    return { ref, note: "Image ID が異なります。上書きせず確認してください" };
  return {
    ref,
    note: archive
      ? "登録 ID と一致 ／ " + archive.platform + " ／ revision " + matches[0].revision
      : digest
        ? "digest を検出"
        : "タグを検出・登録 ID 未照合",
  };
}

export function LabBuild({
  request,
  project,
  lab,
  fixed,
  choice,
  change,
  locked,
  required,
  images,
  hasKind, kindLimits, kindAccess, setKindAccess,
  externalLinux, externalKind,
  needsKvm,
  management,
  refreshNetwork,
  ready,
}: {
  request: Request;
  project: string;
  lab: string;
  fixed?: BuildTarget;
  choice: BuildChoice;
  change: (c: BuildChoice) => void;
  locked: boolean;
  required?: Requirements;
  images: ImageInputs;
  ready: (ok: boolean) => void;
  hasKind: boolean; kindLimits:string[]; kindAccess?:string;setKindAccess:(access:string)=>void;
  externalLinux: boolean;
  externalKind: boolean;
  needsKvm: boolean;
  management: string;
  refreshNetwork: () => void;
}) {
  const [dialog, show] = useState(false);
  const [report, inform] = useState("");
  const { admin, openServerSetting, username, change: mutate } = useLabNavigation();
  const [records, set] = useState<Records>();
  const [failure, fail] = useState("");
  const [revision, refresh] = useState(0);
  const enabled = choice.scope !== "generate";
  // Parent renders recreate the request adapter. Only a scope change or explicit refresh should read again.
  const currentRequest = React.useRef(request);
  currentRequest.current = request;
  useEffect(() => {
    let active = true;
    set(undefined);
    fail("");
    async function read() {
      const get = currentRequest.current;
      const v = await get("projects/" + project + "/lab-transfer-servers");
      const s = active && admin ? await get("admin/clab-servers") : null;
      const c = active && admin ? await get("admin/clab-images") : null;
      return [v, s, c];
    }
    if (enabled)
      read()
        .then(([v, s, c]) => {
          if (active)
            set({
              servers: v.items,
              projects: s?.projects ?? [],
              placements: v.placements ?? [],
              items: s?.items ?? [],
              images: (c?.items ?? []).filter((i: any) =>
                i.allowed_projects.some(
                  (p: string) => p === "*" || p === project,
                ),
              ),
            });
        })
        .catch((e) => {
          if (active) fail(e.message);
        });
    return () => {
      active = false;
    };
  }, [enabled, revision, project, admin, username]);
  const target = fixed ?? choice.target;
  useEffect(()=>{inform("");show(false)},[target?.id,target?.revision,enabled]);
  const selected = records?.servers.find(
    (s) => s.id === target?.id && s.revision === target.revision,
  );
  const kindCandidate = kindLimits.length === 0;
  const profiles=selected?.kind_profiles??[];
  const kindProfile=profiles.find(p=>kindAccess==="inherit"?p.default==="yes":p.id===kindAccess);
  const item =
    selected &&
    records?.items.find(
      (v) =>
        v.server.id === selected.id && v.server.revision === selected.revision,
    );
  const snapshot = item && observation(item);
  const cap = snapshot?.capacity;
  const missingAccess=hasKind && !!kindAccess && kindAccess!=="offline" && !kindProfile && (kindAccess!=="inherit"||selected?.kind_access_required||profiles.length>0);
  const missingApproval=hasKind && choice.scope==="start" && !kindProfile?.approved_image;
  useEffect(() => {
    ready(!enabled || (!!selected && !missingAccess && !missingApproval));
  }, [enabled, selected, ready, missingAccess, missingApproval]);
  const {
    required: refs,
    issue,
    profile,
  } = useRequiredImages(
    enabled ? images : { ...images, spec: undefined, baseline: undefined },
  );
  const rows = [...refs].map((r) =>
    imageCheck(r, snapshot, records?.images ?? []),
  );
  const missing = rows.filter((r) => r.missing);
  const placements =
    records?.placements.filter(
      (p) => p.server_id === selected?.id && p.lab_id === lab,
    ) ?? [];
  const resources: [string, number | undefined, number | undefined, string][] =
    [
      ["CPU", required?.cpu, cap?.available_cpu, "vCPU"],
      ["メモリ", required?.memory_mib, cap?.available_mib, "MiB"],
      ["Docker", required?.docker_gib, cap?.docker_free_bytes == null ? undefined : cap.docker_free_bytes / 2 ** 30, "GiB"],
      [
        "作業先",
        required?.execution_gib,
        cap?.workspace_free_bytes == null ? undefined : cap.workspace_free_bytes / 2 ** 30,
        "GiB",
      ],
    ];
  const cpuRatio = Number(selected?.cpu_ratio ?? "2");
  const freeCpu = cap?.available_cpu;
  const cpuLimit = freeCpu == null ? undefined : Math.floor(freeCpu * cpuRatio);
  const issues = resources.filter(
    ([name, need, free]) => name !== "CPU" &&
      need != null && free != null && Number.isFinite(free) && need > free,
  );
  const cpuExceeded = required && cpuLimit != null && required.cpu > cpuLimit;
  return (
    <fieldset disabled={locked} className="lab-build">
      <legend>構築の範囲と生成前の確認</legend>
      <label>
        今回の到達点　
        <select
          value={choice.scope}
          onChange={(e) =>
            change({ scope: e.target.value as BuildChoice["scope"] })
          }
        >
          <option value="generate">生成のみ</option>
          <option value="transfer">転送まで</option>
          <option value="start" disabled={(hasKind && !kindCandidate) || externalLinux}>起動・稼働確認まで</option>
        </select>
      </label>
      {!kindCandidate && (
        <div role="status">
          <strong>現在の構成では「転送まで」を選べます。起動には次の変更が必要です。</strong>
          <ul>{kindLimits.map(reason => <li key={reason}>{reason}</li>)}</ul>
          {choice.scope === "start" && <p>このまま進む場合は「今回の到達点」を「生成のみ」または「転送まで」に変更してください。</p>}
        </div>
      )}
      {externalLinux && !hasKind && (
        <p role="status">
          外部管理網では追加した Linux に固定管理 IP を予約しないため、Alred での構築は転送までです。「生成のみ」または「転送まで」を選んでください。
        </p>
      )}
      {externalKind && <p role="status">
        外部管理網では機器の固定 IP 予約と追加 Linux の動的 IP を確認します。
        kind ノードは専用の Docker Network を使い、外部管理網の IP を消費しません。
        起動前に管理回線への影響を確認してください。
      </p>}
      {hasKind && <fieldset><legend>kind の Pod 用 Image 取得環境</legend>
      {kindAccess && <label>取得設定<select value={kindAccess} onChange={e=>setKindAccess(e.target.value)}>
        <option value="inherit">実行サーバーの設定を使用</option>
        {profiles.map(p=><option key={p.id} value={p.id}>{p.id}</option>)}
        {kindAccess!=="inherit"&&kindAccess!=="offline"&&!kindProfile&&<option disabled value={kindAccess}>{kindAccess}（利用可否を確認）</option>}
        <option value="offline">オフライン</option></select></label>}
      {kindAccess==="offline"||kindProfile?.mode==="offline"?<p>閉域では各 Node に必要な Image を事前配置してください。外部通信の遮断は実行環境で行います。</p>:
      <p>Pod の Image 取得には kind 専用網から DNS と Registry への接続が必要です。直接取得できない場合は Proxy または Private Registry を選んでください。</p>}
      {kindProfile?<p>{kindProfile.id} ／ {kindProfile.mode==="proxy"?"Proxy 経由":kindProfile.mode==="offline"?"閉域":"直接接続"}　{kindProfile.registry} {kindProfile.pull_secret&&"／ imagePullSecret　"+kindProfile.pull_secret}</p>
      :kindAccess!=="offline"&&<p>{selected?"利用可能な取得設定を確認してください。":"転送先を選ぶと取得設定を確認できます。"}</p>}
      {kindProfile&&<p>Mirror {kindProfile.mirrors} 件　{kindProfile.ca&&"CA "+kindProfile.ca}　{kindProfile.approved_image&&"承認済み "+kindProfile.approved_image}</p>}
      {selected && missingAccess && <p role="alert">この Project で利用できる取得設定を選んでください。</p>}
      {selected && kindCandidate && !missingAccess && !kindProfile?.approved_image && (
        <p role={missingApproval ? "alert" : "status"}>
          {selected.name} の取得設定に検証済み Node Image がありません。管理者が「Containerlab 実行サーバー」→「Image 取得環境」で登録するか、別の取得設定を選んでください。現在は転送まで可能です。
        </p>
      )}
      <small>DNS・TLS・認証・Pod の Image 取得は未確認です。利用者の Pod は自動起動しません。</small></fieldset>}
      {hasKind && kindCandidate && <p role="status">管理起動は検証済みの Node Image を指定した専用サーバーで利用できます（実機未受入）。既存の kind 網・クラスタがある場合は起動を保留します。</p>}
      <p>
        生成はローカルで行います。
        {enabled
          ? "生成結果を確認してから転送します。"
          : fixed
            ? "外部管理網の予約先は " + fixed.id + " です。"
            : "生成後に転送先を選ぶこともできます。"}
      </p>
      {enabled && (
        <>
          {fixed ? (
            <strong>
              管理網の予約先　{fixed.id}（変更は管理ネットワークで行います）
            </strong>
          ) : (
            <label>
              構築先の実行サーバー　
              <select
                value={selected?.id ?? ""}
                disabled={!records}
                onChange={(e) => {
                  const s = records?.servers.find(
                    (s) => s.id === e.target.value,
                  );
                  change({
                    ...choice,
                    target: s && { id: s.id, revision: s.revision },
                  });
                }}
              >
                <option value="">選択してください</option>
                {records?.servers.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}（{s.id}）
                  </option>
                ))}
              </select>
            </label>
          )}
          <Button
            variant="link"
            isDisabled={locked}
            onClick={() => {
              refresh((n) => n + 1);
              refreshNetwork();
            }}
          >
            保存済みの記録と管理 IP を更新
          </Button>
          {failure ? (
            <p role="alert">{failure}</p>
          ) : !records ? (
            <p>記録を取得中…</p>
          ) : !selected ? (
            <p>
              {target
                ? "指定したサーバーの登録または権限が変わりました。選び直してください。"
                : "利用できる実行サーバーを選んでください。"}
            </p>
          ) : (
            <>
              <h4>
                生成前の目安　／
                {issues.length
                  ? "資源不足"
                  : cpuExceeded
                    ? "CPU 許容上限を超えています"
                  : missing.length
                    ? "Image 不足"
                    : "起動前に再確認が必要"}
              </h4>
              <p>
                {management} ／ 同じ Lab ID の自分の転送記録 {placements.length}{" "}
                件。
                {placements.length > 0 &&
                  "既存配置と重ならないようにしてください。"}
                実際の競合は起動前に確認します。
              </p>
              <p>
                {snapshot?.completed_at
                  ? new Date(snapshot.completed_at).toLocaleString("ja-JP") +
                    " 時点"
                  : admin && item
                    ? "診断記録を確認できません。下の「サーバー状態を再取得」で空き容量を確認してください。"
                    : "診断記録を確認できません。管理者に状態の再取得を依頼してください。"}<br />
                　Docker {snapshot?.docker_server_version || "未確認"} ／
                Containerlab {snapshot?.containerlab_version || "未確認"} ／ KVM{" "}
                {!needsKvm
                  ? "対象外"
                  : snapshot?.virtualization &&
                      snapshot.kvm?.device &&
                      snapshot.kvm.read &&
                      snapshot.kvm.write
                    ? "利用条件を検出"
                    : "要確認"}
              </p>
              <div className="clab-capacity">
                {resources.map(([name, need, free, unit]) => (
                  <div key={name}>
                    <strong>
                      {name}　{issues.some(([n]) => n === name) && "不足"}
                    </strong>
                    <div>
                      必要 {need == null ? "未確認" : need + " " + unit} ／ 空き{" "}
                      {free != null && Number.isFinite(free)
                        ? Math.floor(free * 10) / 10 + " " + unit
                        : "未確認"}
                    </div>
                  </div>
                ))}
              </div>
              <p>CPU 許容倍率 {cpuRatio} 倍 ／ 許容上限 {cpuLimit == null ? "未確認" : cpuLimit + " vCPU"}。
                {required && freeCpu != null && required.cpu > freeCpu && (
                  <strong>
                    空きからの超過量　CPU {required.cpu - freeCpu} vCPU。
                    {!cpuExceeded ? "許容範囲内のオーバーコミットです。" : (
                      <>
                        許容上限を {required.cpu - cpuLimit!} vCPU 超えています。
                        {freeCpu === 0 || required.cpu > freeCpu * 4
                          ? "特別許可は利用できません。負荷や台数を見直してください。"
                          : "起動前確認で CPU だけが上限を超える場合は管理者の特別許可が必要です。"}
                      </>
                    )}
                    N9Kv は段階起動を推奨します。
                  </strong>
                )}
              </p>
              <details>
                <summary>Docker 容量の内訳・保存先・取得日時</summary>
                {required?.breakdown?.length ? <ul>{required.breakdown.map(line=><li key={line}>{line}</li>)}</ul> :
                  <p>台数とリソース設定を確認してから内訳を表示します。</p>}
                <p>必要量は機器ごとのディスク設定を合算した目安です。Image のダウンロードサイズとは異なります。</p>
                <p style={{overflowWrap:"anywhere"}}>空き容量の取得元（DockerRootDir）　{snapshot?.docker_path || "未取得"}</p>
                <p>取得日時　{snapshot?.completed_at ? new Date(snapshot.completed_at).toLocaleString("ja-JP") : "未取得"}</p>
              </details>
              {admin && item && <Button variant="secondary" isDisabled={locked}
                  onClick={()=>{inform("");show(true)}}>サーバー状態を再取得</Button>}
                {admin && item && dialog && <ClabRefresh server={item.server} projects={records.projects}
                  activeProject={project} get={request} change={mutate} close={()=>show(false)}
                  networkOpen={false} completed={async(state,error)=>{
                    show(false);
                    inform(state==="succeeded"?"サーバー状態を再取得しました。":error||"再取得の結果を実行履歴で確認してください。");
                    refresh(n=>n+1);refreshNetwork();
                  }}/>}
              {report && <p role="status">{report}</p>}
              {issues.length > 0 && (
                <p role="status">
                  不足量　
                  {issues
                    .map(
                      ([name, need, free, unit]) =>
                        `${name} ${Math.ceil((need! - free!) * 10) / 10} ${unit}`,
                    )
                    .join(" ／ ")}
                  。台数・割り当てを減らすか、空きのある実行先を選んでください。
                </p>
              )}
              <p>
                Docker と作業先が同じディスクの場合があります。Image
                は入力時点の候補です。個別指定を含む確定構成は転送後に照合します。
              </p>
              {!profile && <p>{issue || "個別指定を照合中…"}</p>}
              <ul>
                {rows.map((r) => (
                  <li key={r.ref}>
                    {r.ref}　{r.note}
                  </li>
                ))}
              </ul>
              {missing.length > 0 && (
                <p>
                  不足 {missing.length} 件 ／ 転送量{" "}
                  {missing.every((m) => Number.isFinite(m.bytes))
                    ? (
                        missing.reduce((n, m) => n + m.bytes, 0) /
                        2 ** 20
                      ).toFixed(1) + " MiB"
                    : "未確定"}
                  。Image 管理で対象と導入先を確認してください。
                </p>
              )}
              {admin && openServerSetting && (
                <>
                  {(["diagnosis", "images", "network"] as const).map(
                    (page, i) => (
                      <Button
                        key={page}
                        variant="link"
                        isDisabled={locked}
                        onClick={() => openServerSetting(selected.id, page)}
                      >
                        {
                          [
                            "実行サーバーの診断へ",
                            "Image 管理へ",
                            "管理網の設定へ",
                          ][i]
                        }
                      </Button>
                    ),
                  )}
                </>
              )}
              {(!hasKind||kindCandidate) && !externalLinux && choice.scope === "start" && (
                <p>
                  台帳公開・転送・起動前確認を続けて行えます。起動は検査結果を見て承認します。
                </p>
              )}
            </>
          )}
        </>
      )}
    </fieldset>
  );
}
