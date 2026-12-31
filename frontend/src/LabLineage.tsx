import { launchRequirement, placementLimit } from "./LabLaunchChoice";
import { launchView, resumePoint, type LaunchProgress, type ResumeLaunch } from "./LabLaunchProgress";
import { shortId } from "./LabPlacement";
import React from "react";
import { Button } from "@patternfly/react-core";
import type { Lab, Plan } from "./VirtualLabs";
import { useLabNavigation } from "./LabNavigation";
import { CompareInput } from "./LabMaterialDiff";

export type OriginNode = {
  id: string;
  name: string;
  kind: "package" | "reference" | "clone";
};
export type MaterialCheck = {
  status: "same" | "new" | "scope_changed" | "unknown";
  kind?: string;
  received_at?: string;
  latest?: string;
  acquisitions?: Record<string, string | null>;
};

const titles = {
  package: "収集元",
  reference: "保管先（参照専用）",
  clone: "複製元",
};

function SourceButton({ node }: { node: OriginNode }) {
  const { open } = useLabNavigation();
  return (
    <Button
      variant="link"
      isInline
      onClick={() =>
        open({
          project: node.id,
          page:
            node.kind === "reference"
              ? "lab-create"
              : node.kind === "clone"
                ? "lab-list"
                : "overview",
          source: node.kind === "reference" ? "reference" : undefined,
        })
      }
    >
      {titles[node.kind]}　{node.name}（{node.id}）
    </Button>
  );
}

function LabLineage({
  lab,
  onHistory,
}: {
  lab: Lab;
  onHistory?: (id: string) => void;
}) {
  const { open } = useLabNavigation();
  const check = lab.material_check;
  return (
    <article
      className="lab-summary lab-lineage"
      aria-label={lab.name + " の関係図"}
      style={{ overflowWrap: "anywhere" }}
    >
      <h3>
        {lab.name} ／ Lab ID　{lab.lab_id}
      </h3>
      {check && (
        <p>
          提供元　
          {check.kind === "files"
            ? "外部 Config・show ログ"
            : check.kind === "package"
              ? "外部 Package"
              : "資料を確認できません"}
          （環境名不明）
        </p>
      )}
      {!lab.ancestry.length && <p>{lab.origin || "作成元を確認できません"}</p>}
      <ol style={{ listStyle: "none", padding: 0 }}>
        {lab.ancestry.map((node) => (
          <li key={node.id}>
            <SourceButton node={node} />
            <div aria-hidden="true">↓</div>
          </li>
        ))}
        <li>
          <Button
            variant="secondary"
            onClick={() =>
              onHistory
                ? onHistory(lab.id)
                : open({ page: "lab-list", project: lab.id })
            }
          >
            ラボの履歴へ　{lab.name}（{lab.id}）
          </Button>
          <span>
            　{lab.policy?.pinned ? "採用世代を固定中" : "台帳公開済み"}
          </span>
        </li>
      </ol>
      {lab.cloned_generation && <p>複製した世代　{lab.cloned_generation}</p>}
      <p>公開中の生成世代　{lab.generation}</p>
      <details>
        <summary>採用時の機器と資料（{lab.published_hosts.length} 台）</summary>
        <p>採用資料　{lab.material_sha256}</p>
        {check?.received_at && (
          <p>保管先での受領　{new Date(check.received_at).toLocaleString()}</p>
        )}
        {lab.published_hosts.map((host) => {
          const at = check?.acquisitions?.[host];
          return (
            <p key={host}>
              {host} ／ 取得日時　{at ? new Date(at).toLocaleString() : "不明"}
            </p>
          );
        })}
        <Button
          variant="link"
          onClick={() => open({ page: "inventory", project: lab.id })}
        >
          ラボの機器一覧へ
        </Button>
        {lab.ancestry[0]?.kind === "package" && (
          <Button
            variant="link"
            onClick={() =>
              open({ page: "inventory", project: lab.ancestry[0].id })
            }
          >
            収集元の機器一覧へ
          </Button>
        )}
      </details>
      {lab.ancestry[lab.ancestry.length - 1]?.kind === "package" && (
        <CollectionStatus key={lab.current} lab={lab} />
      )}
      {check && (
        <p>
          {
            {
              same: "保管先の最新資料と同じです。",
              new: "新しい資料があります。変更内容は比較して確認してください。",
              scope_changed: "最新資料は対象機器が異なるため比較できません。",
              unknown: "保管先の資料を照合できません。",
            }[check.status]
          }
        </p>
      )}
      {check?.status === "new" && check.latest && lab.source_project && (
        <>
          <CompareInput
            lab={lab}
            kind="reference"
            source={lab.source_project}
            generation={check.latest}
          />
          {lab.policy?.pinned ? (
            <p>
              固定中です。更新する場合はラボの履歴で固定を解除してください。
            </p>
          ) : (
            <Button
              variant="link"
              onClick={() =>
                open({
                  page: "lab-create",
                  source: "reference",
                  project: lab.source_project!,
                  update: lab.id,
                })
              }
            >
              更新する資料を選ぶ
            </Button>
          )}
        </>
      )}
    </article>
  );
}

export function LineageMap({
  items,
  project,
  onHistory,
}: {
  items: Lab[];
  project?: string;
  onHistory?: (id: string) => void;
}) {
  const [query, setQuery] = React.useState("");
  const visible = items.filter(
    (lab) =>
      lab.generation &&
      (!project ||
        lab.id === project ||
        lab.ancestry.some((a) => a.id === project)),
  );
  const matches = visible.filter((lab) =>
    [
      lab.name,
      lab.lab_id,
      ...lab.ancestry.map((a) => a.name),
      ...lab.published_hosts,
    ].some((text) => text?.toLowerCase().includes(query.trim().toLowerCase())),
  );
  return (
    <section aria-label="公開中の関係図">
      <p>
        採用時点の作成元から公開中のラボまでを表示します。下書きと未公開の世代はラボ別の履歴で確認できます。
      </p>
      {visible.length > 0 && (
        <label>
          Project・Lab ID・機器名で絞り込み　
          <input
            type="search"
            style={{ maxWidth: "100%" }}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </label>
      )}
      {!matches.length && (
        <p>
          {visible.length
            ? "一致するラボがありません。"
            : "表示できる公開済みの関係はありません。"}
        </p>
      )}
      {matches.map((lab) => (
        <LabLineage key={lab.id} lab={lab} onHistory={onHistory} />
      ))}
    </section>
  );
}

type Change = {
  hostname: string;
  kind: "config" | "log";
  status: "same" | "new" | "unknown";
  adopted_at: string | null;
  latest_at: string | null;
};

function CollectionStatus({ lab }: { lab: Lab }) {
  const { request, open } = useLabNavigation();
  const [rows, setRows] = React.useState<Change[]>();
  const [busy, wait] = React.useState(false);
  const [error, fail] = React.useState("");
  const ticket = React.useRef(0);
  React.useEffect(() => {
    function clear() {
      ticket.current++;
      setRows(undefined);
      fail("");
      wait(false);
    }
    window.addEventListener("blur", clear);
    return () => {
      ticket.current++;
      window.removeEventListener("blur", clear);
    };
  }, []);
  async function check() {
    const current = ++ticket.current;
    wait(true);
    fail("");
    setRows(undefined);
    try {
      const result = await request(
        "projects/" + lab.id + "/lab-source-status",
        { base: lab.current, request_key: crypto.randomUUID() },
      );
      if (result.base !== lab.current)
        throw Error("公開中の世代を再確認してください。");
      if (current === ticket.current) setRows(result.rows);
    } catch (e) {
      if (current === ticket.current) fail((e as Error).message);
    } finally {
      if (current === ticket.current) wait(false);
    }
  }
  return (
    <div>
      <Button variant="secondary" isDisabled={busy} onClick={check}>
        収集元の新着を確認
      </Button>
      <p>保存済み記録だけを比較します。機器への接続はありません。</p>
      {error && <p role="alert">{error}</p>}
      {rows && (
        <>
          <p>
            新しい記録は内容の変更を意味しません。更新前に資料を比較してください。
          </p>
          {rows.map((row) => (
            <p key={row.hostname + ":" + row.kind}>
              <strong>
                {row.hostname} ／ {row.kind === "config" ? "Config" : "ログ"}　
                {
                  {
                    same: "同じ資料",
                    new: "新しい資料あり",
                    unknown: "比較不可",
                  }[row.status]
                }
              </strong>
              <br />
              採用時 {row.adopted_at || "不明"} ／ 最新{" "}
              {row.latest_at || "不明"}
            </p>
          ))}
          {!lab.policy?.pinned && !lab.update_reason && lab.can_import && (
            <Button
              variant="link"
              onClick={() =>
                open({
                  page: "lab-create",
                  project: lab.source_project!,
                  update: lab.id,
                  source: "managed",
                })
              }
            >
              収集結果から更新案を作成
            </Button>
          )}
        </>
      )}
    </div>
  );
}

export type Placement = {
  id: string;
  progress?: LaunchProgress;
  server_revision?: number;
  destination_changed?: boolean;
  generation_id: string;
  lab_id: string;
  server_id: string;
  instance_id: string;
};
type Binding = {
  registration_matches: boolean;
  server_id: string;
  instance_id: string;
  observed_at: string;
} | null;

export function planProgress(
  plan: Plan,
  lab: Lab,
  placements: Placement[] | null | undefined,
  binding: Binding,
) {
  const history =
    placements?.filter(
      (p) => p.lab_id === plan.lab_id && p.generation_id === plan.generation_id,
    ) ?? [];
  const matches = history.filter(p => p.server_revision === undefined);
  const previous = history.find(p => p.server_revision !== undefined);
  const bound = plan.status === "current" && !!binding;
  return {
    previous,
    servers: [...new Set(matches.map((p) => p.server_id))],
    bound,
    canCheck:
      bound &&
      binding.registration_matches &&
      lab.binding !== "照合不能" &&
      matches.some(
        (p) =>
          p.server_id === binding.server_id &&
          p.instance_id === binding.instance_id,
      ),
  };
}

export function LabStages({
  destinations,
  lab,
  plans,
  placements,
  binding,
  openPlan,
  reload,
  selected,
  select,
  locked,
}: {
  lab: Lab;
  destinations: any[];
  plans: Plan[];
  placements: Placement[] | null | undefined;
  binding: Binding;
  openPlan: (plan: Plan, runtime: boolean, resume?: ResumeLaunch) => void;
  reload: () => void;
  selected?: string;
  select: (id: string) => void;
  locked: boolean;
}) {
  const plan =
    plans.find((p) => p.plan_id === selected) ??
    plans.find(
      (p) =>
        p.status === "current" || (p.status === "candidate" && p.publishable),
    ) ??
    plans[0];
  const { servers, bound, canCheck, previous } = planProgress(
    plan,
    lab,
    placements,
    binding,
  );
  const transferred = servers.length > 0;
  const prior = !transferred && previous ? destinations.find(s => s.id === previous.server_id) : undefined;
  const stale = prior?.reserved_networks?.find((n: any) => n.lab_id === plan.lab_id && n.server_revision !== prior.revision);
  const current = plan.status === "current";
  const candidate = plan.status === "candidate" && plan.publishable;
  const pending = lab.pending || plan.status === "pending";
  const { request, openServerSetting, admin } = useLabNavigation();
  const lookup = current && transferred && !bound && !pending && servers.length === 1
    ? "projects/" + lab.id + "/lab-plan?plan_id=" + encodeURIComponent(plan.plan_id) : "";
  const [review, setReview] = React.useState<{ key: string; plan: Plan; destination: any; result?: ReturnType<typeof launchRequirement> }>();
  const send = React.useRef(request);
  send.current = request;
  const destination = destinations?.find(s => s.id === servers[0]);
  React.useEffect(() => {
    if (!lookup) return;
    let active = true;
    send.current(lookup).then(({ data }) => {
      if (!active) return;
      const matches = data?.plan_id === plan.plan_id && data.lab_id === plan.lab_id &&
        data.generation_id === plan.generation_id && data.build && destination;
      setReview({ key: lookup, plan, destination, result: matches
        ? launchRequirement(placementLimit(data), data.build.kind_review, destination)
        : undefined });
    }).catch(() => { if (active) setReview({ key: lookup, plan, destination }); });
    return () => { active = false; };
  }, [lookup, plan, destination]);
  const ready = review?.key === lookup && review.plan === plan && review.destination === destination;
  const condition = lookup && ready ? review.result : undefined;
  const configure = condition?.settings && openServerSetting;
  const saved = current && !bound && !pending && servers.length === 1
    ? placements?.find(p => p.generation_id === plan.generation_id && p.lab_id === plan.lab_id &&
        p.server_id === servers[0] && p.server_revision === undefined && p.progress) : undefined;
  const check = saved?.progress;
  const [, tick] = React.useReducer(n => n + 1, 0);
  React.useEffect(() => {
    if (check?.stage !== "launch") return;
    const timeout = window.setTimeout(tick, Math.max(0, check.deadline - performance.now()) + 1);
    return () => window.clearTimeout(timeout);
  }, [check]);
  const point = saved && resumePoint(saved);
  const expired = !!check && !point;
  const matched = check?.stage === "matched";
  const reported = point?.observe && check?.stage === "launch";
  const manual = check && launchView(check.job_id) === "manual";
  function nextAction(): {message: string; step?: string; label?: string; resume?: ResumeLaunch} {
    if (pending)
      return {message: "台帳の公開が途中です。一覧を更新し、結果を確認してください。"};
    if (!candidate && !current)
      return {message: plan.reason || "この世代からは構築を再開できません。下の履歴で差分を確認してください。"};
    if (placements === undefined)
      return {message: "転送記録を確認しています。"};
    if (placements === null)
      return {message: "転送記録を取得できません。一覧を更新してください。"};
    if (bound && !canCheck)
      return {message: "登録済みの稼働先を照合できません。実行サーバーの登録と転送履歴を確認してください。"};
    if (prior && previous && !bound) {
      const prefix = prior.id + " は登録が更新されました（revision " + previous.server_revision + " → " + prior.revision + "）。";
      if (stale) return {step: "転送", message: prefix + "固定 IP の予約は残っています。「状態を再取得」の後、管理者が「管理ネットワーク」で実行環境を再照合してください。"};
      return {step: "転送", label: "転送先と配置を確認", message: prefix + (previous.destination_changed
        ? "実行先が変わりました。旧配置を確認し、新しい転送先を指定してください。"
        : "同じ世代と実行先を選び、配置を確認してください。一致するファイルは再利用し、新しい転送記録を作成します。")};
    }
    if (candidate)
      return {
        step: "台帳公開", label: "生成内容を確認して公開へ",
        message: transferred
          ? "転送済みです。生成内容と公開先を確認し、台帳を公開してください。再転送は不要です。"
          : "生成内容と公開先を確認し、台帳を公開してください。",
      };
    if (bound)
      return {
        step: "稼働確認", label: "稼働先を照会する画面へ",
        message: "稼働先が登録されています。「稼働照会へ」で最新の状態を確認してください。",
      };
    if (transferred) {
      const step = "起動前確認";
      if (servers.length > 1)
        return {step, label: "転送記録を選ぶ", message: "複数の転送先があります。転送記録を選択し、未起動なら「起動前確認へ」、起動済みか分からない場合は「稼働照会へ」を押してください。"};
      if (point?.observe) return {step: "稼働確認", label: "⑥ 稼働確認へ", resume: point,
        message: reported ? "手動起動の申告を受け付けました。稼働は未確認です。再起動せず、実行先で確認するか Alred で照会してください。"
          : matched ? "前回の照会で対象機器の起動を確認しました。現在の状態は再照会してください。"
          : "前回の照会で一致しない項目がありました。再起動せず、稼働状態を再照会してください。"};
      if (!ready) return {step, message: "転送先の起動条件を確認しています。"};
      if (!condition)
        return {step, label: "転送履歴を開く", message: "起動条件を取得できません。転送履歴で対象世代と実行先を確認してください。"};
      if (condition.reason)
        return {step, label: "転送履歴で稼働照会へ", message: condition.reason +
          (condition.settings ? (admin
            ? " 設定変更後はラボ一覧を更新してください。固定 IP の予約がある場合は、管理網を再照合してから同じ世代の配置を確認します。"
            : " システム管理者に設定を依頼してください。") : "") +
          " 起動済みか分からない場合は先に「稼働照会へ」を押してください。"};
      if (condition.mode && !admin)
        return {step, label: "転送履歴で稼働照会へ", message: "kind の起動はシステム管理者に依頼してください。起動済みか分からない場合は「稼働照会へ」を押してください。"};
      if (point) return {step: "起動", label: "⑤ 起動から再開", resume: point,
        message: "保存した起動前確認の結果から、利用できる起動方法を選べます。すでに起動した可能性があれば、再実行せず稼働照会へ進んでください。"};
      if (expired) return {step, label: "起動前確認へ戻る", message: "保存した確認結果の期限が切れました。起動済みか不明なら稼働照会へ、未起動なら同じ転送記録で再確認してください。"};
      return {step, label: "起動方法を選ぶ", message: "未起動なら「Alred で起動」か「手動で起動」を選び、「起動前確認へ」を押してください。起動済みか分からない場合は先に「稼働照会へ」を押してください。"};
    }
    return {
      step: "転送", label: "転送先を選ぶ",
      message: "この世代の実行用フォルダーの転送記録が見つかりません。実行履歴を確認してから転送先を選んでください。",
    };
  }
  const next = nextAction();
  const stages = [
    ["生成", "完了", true],
    [
      "転送",
      placements === undefined
        ? "取得中"
        : placements === null
          ? "取得失敗"
          : transferred
            ? "記録あり"
            : previous ? "旧版に転送済み" : "本人の記録なし",
      transferred,
    ],
    [
      "台帳公開",
      current
        ? "公開済み"
        : pending
          ? "要確認"
          : candidate
            ? "公開待ち"
            : plan.status === "published"
              ? "過去の台帳"
              : "対象外",
      current,
    ],
    ["起動前確認", point && check?.stage === "launch" ? "完了" : point?.observe ? "履歴を参照" : expired ? "期限切れ" :
      condition?.settings ? "Image 設定待ち" : condition?.reason ? "保留中" : "要確認", !!point && check?.stage === "launch"],
    ["起動", matched ? "前回照合済み" : reported ? "手動実施の申告あり" :
      next.step === "起動" ? manual ? "手動起動の実施待ち" : "実施待ち" : "未確認", matched],
    ["稼働確認", matched ? "前回一致" : check?.stage === "observe" ? "要確認" : canCheck ? "要再照合" : "未確認", matched],
  ] as const;
  const candidates = plans.filter((p) => p.status === "candidate");
  const locations = placements?.filter(
    (p) =>
      (p.lab_id === lab.lab_id && p.generation_id === lab.generation) ||
      plans.some(
        (plan) =>
          plan.lab_id === p.lab_id && plan.generation_id === p.generation_id,
      ),
  );
  const ids = plans.map((v) => v.generation_id);
  if (lab.generation) ids.push(lab.generation);
  return (
    <section className="lab-summary lab-stages" aria-label="構築の進み具合">
      <div className="lab-stage-heading">
        <h3>構築の進み具合</h3>
        <label>
          対象の生成世代
          <select
            disabled={locked}
            value={plan.plan_id}
            onChange={(e) => select(e.target.value)}
          >
            {plans.map((p) => (
              <option key={p.plan_id} value={p.plan_id}>
                {p.lab_id} ／ {shortId(p.generation_id, ids)}{" · "}
                {new Date(p.created * 1000).toLocaleString("ja-JP", {
                  year: "2-digit",
                  month: "numeric",
                  day: "numeric",
                  hour: "2-digit",
                  minute: "2-digit",
                })}
                {p.status === "current"
                  ? " 公開中"
                  : p.status === "candidate"
                    ? " 候補"
                    : ""}
              </option>
            ))}
          </select>
        </label>
      </div>
      <ol className="lab-stage-list" aria-label="選択した世代の進捗">
        {stages.map(([title, state, done], index) => (
          <li
            key={title}
            aria-current={next.step === title ? "step" : undefined}
            data-done={done}
          >
            <span aria-hidden="true">{done ? "✓" : index + 1}</span>
            <div>
              {title}
              <strong>{state}</strong>
            </div>
          </li>
        ))}
      </ol>
      <div className="lab-stage-action">
        <div role="status">
          <strong>
            次の操作　{plan.lab_id}
            {transferred ? " ／ " + servers.join("、") : prior ? " ／ " + prior.id : ""}
          </strong>
          <p>{next.message}</p>
        </div>
        {placements === null || pending ? (
          <Button variant="secondary" onClick={reload}>
            進捗を再取得
          </Button>
        ) : (
          stale && admin && openServerSetting && next.step === "転送" ? (
            <Button isDisabled={locked} onClick={() => openServerSetting(prior.id, "network")}>管理ネットワークを開く</Button>
          ) : next.label && (
            <div className="clab-status-actions">
              {configure && <Button isDisabled={locked}
                onClick={() => configure(servers[0], "kind", condition?.image)}>
                Image 取得環境を設定
              </Button>}
              <Button variant={configure ? "secondary" : "primary"} isDisabled={locked} onClick={() => openPlan(plan, current, next.resume)}>
                {next.label}
              </Button>
            </div>
          )
        )}
      </div>
      <small>
        保存した記録を表示しています。画面を開くだけでは公開・転送・起動しません。
      </small>
      <details>
        <summary>このページの公開候補・転送記録と現行台帳の詳細</summary>
        <p>
          このページの公開候補　{candidates.length} 件
          {candidates.map((p) => (
            <span key={p.plan_id}>
              {" "}
              ／ {shortId(p.generation_id, ids)}
            </span>
          ))}
        </p>
        <p>
          公開中{"　"}
          {lab.pending
            ? "公開途中のため再確認が必要です"
            : lab.generation || "未公開"}
        </p>
        <p>
          転送記録{"　"}
          {placements === undefined
            ? "取得中…"
            : placements === null
              ? "確認不可"
              : locations?.length
                ? locations
                    .map(
                      (p) =>
                        p.server_id + " ／ " + shortId(p.generation_id, ids),
                    )
                    .join("、")
                : "該当する自分の記録なし"}
        </p>
        <p>
          稼働照合{"　"}
          {binding?.registration_matches &&
          lab.binding !== "照合不能" &&
          !lab.pending
            ? binding.server_id +
              " ／ " +
              binding.observed_at +
              " 時点（現在の状態は再照合が必要です）"
            : "未確認"}
        </p>
        <p>
          点検{"　"}
          {lab.inspection
            ? (lab.inspection.matches ? "現行" : "別世代・照合不能") +
              " ／ " +
              lab.inspection.at
            : "未確認"}
        </p>
      </details>
    </section>
  );
}
