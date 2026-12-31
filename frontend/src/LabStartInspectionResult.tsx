import React from "react";
import { LabNavigation } from "./LabNavigation";
import { LabLaunchChoice } from "./LabLaunchChoice";
import { Alert, Title, Button } from "@patternfly/react-core";

export function canChooseLaunch(data: any, canManage: boolean) {
  if (data?.state !== "NO_EXISTING_RUNTIME" || !data.resources || !data.cpu_policy ||
      data.readiness?.checks_passed !== true) return false;
  const kind = Object.values<any>(data.images?.nodes ?? {}).some(item => item.cluster);
  return !kind || (canManage && data.readiness.state === "CHECKS_PASSED" &&
    data.start_blockers?.length === 0 && !!data.startup_hash);
}

export function LabStartInspectionResult({
  onMethod,
  reportManual,
  preferManual,
  guideDeadline,
  data,
  confirmStart,
  confirmOvercommit,
  checkRuntime,
  recheck,
  jobId,
  request,
}: {
  onMethod?: (manual: boolean) => void;
  reportManual?: () => void;
  preferManual?: boolean;
  guideDeadline?: number;
  data: any;
  confirmStart?: () => void;
  confirmOvercommit?: () => void;
  checkRuntime?: () => void;
  recheck?: () => void;
  jobId?: string;
  request?: (path: string, body?: object) => Promise<any>;
}) {
  const kindManaged = Object.values<any>(data.images?.nodes ?? {}).some(
    (item) => item.cluster,
  );
  const resources = data.resources;
  const checks = resources?.checks || {};
  const titles: Record<string, string> = {
    cpu: "CPU",
    memory: "メモリー",
    kvm: "KVM",
    storage: "保存先と容量",
    management_network: "管理網・経路",
    runtime_name: "実行名",
    host_ports: "ホスト公開ポート",
    startup_config: "Config 投入方式",
  };
  const labels: Record<string, string> = {
    UNKNOWN: "未確認",
    PASS: "確認済み",
    OVERCOMMIT: "注意（許容範囲内）",
    CONFLICT: "競合",
    INSUFFICIENT: "不足",
    NONE: "指定なし",
    UNAVAILABLE: "利用不可",
    NOT_REQUIRED: "この構成では不要",
  };
  const settings = React.useContext(LabNavigation)?.openServerSetting;
  const status = data.readiness;
  const launchable = canChooseLaunch(data, !!confirmStart);
  const existing = data.state === "EXISTING_RUNTIME";
  const passed =
    data.state === "NO_EXISTING_RUNTIME" &&
    !!data.cpu_policy &&
    status?.state === "CHECKS_PASSED" &&
    status.checks_passed &&
    !data.start_blockers?.length;
  const hints: Record<string, string> = {
    cpu: "負荷の低い時間帯に再確認するか、台数を見直してください。",
    memory: "空きメモリと各機器の割り当てを確認してください。",
    kvm: "実行ユーザーの /dev/kvm 利用権限を確認してください。",
    storage: "Docker と作業先のディスク容量を確認してください。",
    management_network:
      "管理網の範囲と既存の経路・ネットワークを照合してください。",
    runtime_name: "同名のラボがないか稼働状態を確認してください。",
    host_ports: "生成した YAML の公開ポートを確認してください。",
    startup_config:
      "Config 投入方式と起動時の参照を確認し、必要に応じて再生成・再転送してください。",
  };
  const issues = Object.keys(titles).filter(
    (key) => !(key === "cpu" && checks.cpu === "OVERCOMMIT") &&
      !["PASS", "NONE", "NOT_REQUIRED"].includes(checks[key]),
  );
  const uncertain = issues.filter(
    (key) => !checks[key] || checks[key] === "UNKNOWN",
  );
  const seen = resources?.observed || {};
  const need = resources?.required;
  const cpu = data.cpu_capacity;
  const within = checks.cpu === "OVERCOMMIT";
  const offer = !!data.cpu_policy && !!cpu && !existing && !passed && issues.length === 1 &&
    checks.cpu === "INSUFFICIENT" && !status?.unpinned?.length && data.cpu_overcommit;
  const descriptions: Record<string, string> = {
    cpu: "実行先の CPU 数から直近 1 分の負荷を切り上げて引いた空きと必要量を比較",
    memory: "OS の利用可能メモリと Docker の総メモリの小さい方を必要量と比較",
    kvm: "仮想マシンを使う機器で /dev/kvm が利用可能か",
    storage: "Docker と実行先の空き容量。同じディスクなら必要量を合算",
    management_network: resources?.management_mode === "external"
      ? "登録した管理網との一致、固定 IP の使用状況と動的割り当ての空き"
      : "既存の Docker ネットワーク名・サブネットやホスト経路と重複しないか",
    runtime_name: "同じラボ名を使うコンテナが残っていないか",
    host_ports: "ホストのポートを公開する指定がないか",
    startup_config: "構成に応じた Config 投入方式とファイルの参照に矛盾がないか",
  };
  const gib = (v: number) =>
    Number.isFinite(v) ? (v / 1024 ** 3).toFixed(1) : "未確認";

  return (
    <section className="lab-inspection" aria-label="起動前確認の結果">
      <Title headingLevel="h3">起動前確認の結果</Title>
      <Alert
        isInline
        variant={passed && !within ? "success" : "warning"}
        title={
          existing
            ? "既存ラボの稼働状態を確認してください"
            : passed && within
              ? "CPU オーバーコミットで起動できます（許容範囲内）"
              : passed
              ? "確認時点の起動条件を満たしています"
              : "管理起動を保留しました"
        }
      >
        <p>
          実行先 {data.context.server_id}　／　
          {new Date(data.observed_at).toLocaleString("ja-JP")}
          {status && (
            <>
              　／　{status.node_count} 台・Image {status.image_count} 種
            </>
          )}
        </p>
        {!existing && <p>対象 Lab の既存 container はありません。</p>}
        {!existing && cpu && data.cpu_policy && (
          <>
            <p>必要 {cpu.required} vCPU ／ 空き {cpu.available} vCPU　使用倍率 {cpu.usage.toFixed(2)} 倍 ／ 許容倍率 {data.cpu_policy.ratio} 倍（上限 {cpu.limit} vCPU）</p>
            {cpu.required > cpu.available && (
              <p>{within && "CPU の特別許可は不要です。"}高負荷で管理通信や設定反映が不安定になる場合があります。同居ラボの負荷を確認し、N9Kv は段階起動を推奨します。</p>
            )}
          </>
        )}
        {existing ? (
          <p><strong>次の操作</strong>　既存のコンテナがあります。再起動せず、稼働状態を照会してください。</p>
        ) : !recheck ? (
          <p><strong>次の操作</strong>　転送履歴で現在の実行先と起動条件を確認してください。</p>
        ) : offer ? (
          <>
            <p><strong>CPU の許容上限を {cpu.required - cpu.limit} vCPU 超えています。</strong>ほかの起動前条件は確認済みです。</p>
            <p><strong>次の操作</strong>　負荷が下がってから再確認するか、今回だけ {offer.ratio} 倍（上限 {offer.limit} vCPU）の特別許可で管理起動に進めます。</p>
            {confirmOvercommit ? (
              <>
                <Button className="lab-cpu-review" onClick={confirmOvercommit}>今回のみ特別許可して起動内容を確認</Button>
                <p>このボタンでは起動しません。次に管理者が対象と倍率を確認して承認します。</p>
              </>
            ) : <p>CPU 超過を許可するには、操作権限を持つシステム管理者が起動前確認から進めてください。</p>}
          </>
        ) : !passed && launchable ? (
          <p><strong>次の操作</strong>　手動起動の手順を「⑤ 起動」で確認できます。Alred で起動するには、以下の保留理由を解消して再確認してください。</p>
        ) : !passed ? (
          <p><strong>次の操作</strong>　以下の項目を確認し、対処後に「起動前確認の入力に戻る」から再確認してください。</p>
        ) : kindManaged && !confirmStart ? (
          <p><strong>次の操作</strong>　kind の起動には管理者権限と専用の実行環境が必要です。管理者に確認してください。</p>
        ) : (
          <p><strong>次の操作</strong>　下の「起動方法」で利用できる方法を選んでください。選択だけでは起動しません。</p>
        )}
        {!existing && !passed && !offer && (
          <>
            {(!status || !data.cpu_policy) && <p>以前の記録です。起動前確認を再実施してください。</p>}
            <ul className="lab-check-issues">
              {!!uncertain.length && (
                <li>
                  未確認　{uncertain.map((key) => titles[key]).join("、")}
                  。実行サーバーの診断結果と権限を確認してください。
                </li>
              )}
              {issues
                .filter((key) => !uncertain.includes(key))
                .map((key) => (
                  <li key={key}>
                    <b>
                      {titles[key]}（{labels[checks[key]] || "未確認"}）
                    </b>
                    　{hints[key]}
                  </li>
                ))}
              {status?.unpinned?.map((ref: string) => (
                <li key={ref}>digest 未確認　{ref}</li>
              ))}
              {data.start_blockers?.map((text: string) => (
                <li key={text}>{text === "公開台帳・稼働先の登録・資源・競合・確認期限を確認してください。"
                  ? "以前の確認記録です。台帳や期限の個別の判定には、起動前確認をやり直してください。"
                  : text}</li>
              ))}
            </ul>
          </>
        )}
        <p>
          {data.kind_access && (
            <>
              取得設定　{data.kind_access.profile}（{data.kind_access.mode}）／
              Mirror {data.kind_access.mirrors} 件。DNS・TLS・認証・Pod
              の取得は今回の確認対象外です。
              <br />
            </>
          )}
          起動・Image 導入・pull・binding は実行していません。環境と Image
          の確認は起動許可ではありません。
        </p>
        <div className="clab-status-actions">
          {existing && checkRuntime && (
            <Button onClick={checkRuntime}>稼働状態を確認（起動しない）</Button>
          )}
          {!existing && !passed && !offer && settings && (
            <Button
              variant="secondary"
              onClick={() => settings(data.context.server_id, "diagnosis")}
            >
              詳細・動作試験を開く
            </Button>
          )}
          {!existing && !passed && settings && !!status?.unpinned?.length && (
            <Button
              variant="secondary"
              onClick={() => settings(data.context.server_id, "images")}
            >
              Image の配置状況を開く
            </Button>
          )}
          {!existing &&
            !passed &&
            settings &&
            issues.includes("management_network") && (
              <Button
                variant="secondary"
                onClick={() => settings(data.context.server_id, "network")}
              >
                管理ネットワークを開く
              </Button>
            )}
          {!existing && recheck && (
            <Button variant="secondary" onClick={recheck}>
              起動前確認の入力に戻る
            </Button>
          )}
        </div>
        {!passed && !existing && !offer && settings && (
          <p>
            設定画面へ移動した場合は、同じ生成世代の転送履歴から「起動前確認へ」で再開できます。
          </p>
        )}
      </Alert>
      {launchable &&
        jobId &&
        request &&
        recheck && (
          <>
            <Title headingLevel="h3">⑤ 起動</Title>
            <LabLaunchChoice
              onMethod={onMethod}
              reportManual={reportManual}
              guideDeadline={guideDeadline}
              recheck={recheck}
              preferManual={preferManual}
              key={jobId}
              jobId={jobId}
              data={data}
              kind={kindManaged}
              request={request}
              confirmStart={passed ? confirmStart : undefined}
            />
          </>
        )}
      {resources && (
        <>
          <Title headingLevel="h4">必要量 ／ 空きの目安</Title>
          <dl className="clab-capacity">
            {[
              ["CPU（vCPU）", need.cpu, seen.cpu],
              ["メモリ（MiB）", need.memory_mib, seen.memory_mib],
              ["Docker（GiB）", gib(need.docker_bytes), gib(seen.docker_bytes)],
              [
                "実行先（GiB）",
                gib(need.execution_bytes),
                gib(seen.execution_bytes),
              ],
            ].map(([key, required, available]) => (
              <div key={key}>
                <dt>{key}</dt>
                <dd>
                  <strong>
                    {required ?? "未確認"} ／ {available ?? "未確認"}
                  </strong>
                </dd>
              </div>
            ))}
          </dl>
          {seen.shared_disk && (
            <p>Docker と実行先は同じディスクのため合算して判定します。</p>
          )}
          <p>
            管理網{" "}
            {resources.management_mode === "external"
              ? "（外部接続）"
              : resources.management_mode === "isolated"
                ? "（隔離）"
                : ""}{" "}
            {seen.management_subnet || "未確認"}。
            起動後の Config 自動投入は行いません。
          </p>
          <table className="account-table lab-check-table" aria-label="起動条件の確認結果">
            <thead><tr><th scope="col">項目</th><th scope="col">判定</th><th scope="col">確認内容</th></tr></thead>
            <tbody>
              {Object.entries(checks).map(([k, v]) => (
                <tr key={k}>
                  <th scope="row">{titles[k]}</th>
                  <td>{labels[String(v)] || "未確認"}</td>
                  <td>{descriptions[k]}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}

      <p>
        Containerlab: {data.environment.containerlab_version} / Docker:{" "}
        {data.environment.docker_server_version}
      </p>
      <div style={{ overflowX: "auto" }}>
        <table
          className="account-table"
          aria-label="起動前に確認した node と Image"
        >
          <thead>
            <tr>
              <th scope="col">ホスト名</th>
              <th scope="col">kind</th>
              <th scope="col">Image / TAG</th>
              <th scope="col">確認した完全 Image ID</th>
              <th scope="col">Platform</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(data.images.nodes).map(
              ([host, value]: [string, any]) => {
                const image = data.images.images[value.reference];
                return (
                  <tr key={host}>
                    <td>{host}</td>
                    <td>{value.kind}</td>
                    <td>{value.reference}</td>
                    <td style={{ overflowWrap: "anywhere" }}>{image.id}</td>
                    <td>{`${image.os}/${image.architecture}${image.variant ? "/" + image.variant : ""}`}</td>
                  </tr>
                );
              },
            )}
          </tbody>
        </table>
      </div>
      <p>
        現在の runtime: {data.runtime.state} / 検出 node 数:{" "}
        {data.runtime.nodes.length}
      </p>
      {!!data.runtime_image_mismatches?.length && (
        <Alert
          isInline
          variant="warning"
          title="既存 container の Image が今回の起動候補と異なります"
        >
          <p>
            今回の TAG が参照する Image と、稼働中の container の Image ID
            を比較した結果です。自動で更新・再起動はしません。
          </p>
          <div style={{ overflowX: "auto" }}>
            <table
              className="account-table"
              aria-label="既存 container と起動候補の Image 差分"
            >
              <thead>
                <tr>
                  <th scope="col">ホスト名</th>
                  <th scope="col">既存 container の Image ID</th>
                  <th scope="col">今回の起動候補 Image ID</th>
                </tr>
              </thead>
              <tbody>
                {data.runtime_image_mismatches.map((item: any) => (
                  <tr key={item.hostname}>
                    <td>{item.hostname}</td>
                    <td style={{ overflowWrap: "anywhere" }}>
                      {item.observed_image_id}
                    </td>
                    <td style={{ overflowWrap: "anywhere" }}>
                      {item.expected_image_id}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Alert>
      )}
      <details>
        <summary>確認したソース</summary>
        <p style={{ overflowWrap: "anywhere" }}>
          Topology SHA-256: {data.context.topology_sha256}
        </p>
        <p style={{ overflowWrap: "anywhere" }}>
          Docker daemon: {data.images.daemon_id}
        </p>
      </details>
      <Alert
        isInline
        variant="warning"
        title={
          kindManaged
            ? "kind の起動前にご確認ください"
            : "手動起動直前に再確認してください"
        }
      >
        {data.warnings.map((warning: string) => (
          <p key={warning}>{warning}</p>
        ))}
        {kindManaged ? (
          "専用の実行先で、既存のクラスタと kind 網がないことを確認してください。利用者の Pod は別途確認が必要です。"
        ) : (
          <>
            外部 CLI は元の topology を使用します。この確認後の TAG 差替えや、他
            Lab との subnet・port・資源競合は防止できません。
          </>
        )}
      </Alert>
    </section>
  );
}
