import React, { useEffect, useRef, useState } from "react";
import { Alert, Button, Title } from "@patternfly/react-core";

type Request = (path: string, body?: object) => Promise<any>;
type Host = {
  hostname: string;
  device_type: string;
  fabric_ids: string[];
  dci_route_server?: boolean;
};
type Inventory = {
  current: string;
  pending: unknown;
  rows: Host[];
  fabrics: { id: string; name: string; members: string[] }[];
};
type Target =
  | { fabric: string; host?: string; all?: never }
  | { all: "project" | "scope"; fabric?: never; host?: never };
export type CollectionDraft = Target & {
  labBinding?: string;
  project: string;
  scope: string;
  revision: string;
  inventory: string;
  groups: { id: string; hosts: string[] }[];
  profiles: string[];
  targets: string[];
  skipped: string[];
  expires: number;
};
const staleDraft =
  "対象・台帳・権限・確認期限を再確認できません。収集対象を選び直してください。";

// Parse a target only after the user has explicitly opened the collection assistant.
const action =
  /(?:情報収集|状態収集|ログ収集|再収集|(?:情報|状態|ログ)を収集|収集|正常性確認|状態確認|正常性を確認|状態を確認)を?(?:実施|実行|お願い)?(?:して(?:ください|下さい|ほしい|欲しい|もらえますか)?|します|ください|下さい|頼む)?[。！？!?]*$/u;
const normalize = (text: string) =>
  text
    .trim()
    .replace(/[ \t　]+/g, " ")
    .replace(/ *([のを]) */gu, "$1");
function resolveTarget(text: string, inv: Inventory): Target[] {
  const q = normalize(text);
  if (!q || /[\r\n]/.test(text)) return [];
  const explicit = action.test(q);
  const subject = explicit ? q.replace(action, "").trim() : q;
  // Match the complete subject. Unknown or qualified names must never widen to all.
  const whole = subject.replace(/[のを]$/u, "").replace(/ /g, "");
  if (
    /^(?:全|(?:すべて|全て)の?)(?:基盤|Fabric)(?:の?(?:機器|機器全体|全機器|機器全台|全台|すべての機器|全ての機器))?$/iu.test(
      whole,
    )
  )
    return [{ all: "project" }];
  if (
    /^(?:選択(?:中の)?範囲の)?(?:全台|全機器|機器全台|すべての機器|全ての機器)$/u.test(
      whole,
    )
  )
    return [{ all: "scope" }];
  const group = /の?(?:機器全体|全機器|全台|すべての機器|機器全台)[のを]?$/u;
  const fabricOnly =
    group.test(subject) || /(?: Fabric[のを]?$|^Fabric )/i.test(subject);
  const base = subject.replace(group, "");
  const name = (explicit ? base.replace(/[のを]$/u, "") : base)
    .replace(/^Fabric | Fabric$/gi, "")
    .trim();
  if (!name) return [];
  const choices: Target[] = inv.fabrics
    .filter((f) => f.id === name || f.name === name)
    .map((f) => ({ fabric: f.id }));
  if (!fabricOnly) {
    for (const row of inv.rows.filter(
      (r) => r.hostname === name && r.fabric_ids.length === 1,
    ))
      choices.push({ fabric: row.fabric_ids[0], host: row.hostname });
  }
  return choices;
}

export async function inspectTargets(
  request: Request,
  project: string,
  scope: string,
  inv: Inventory,
  target: Target,
  prior?: CollectionDraft,
): Promise<CollectionDraft> {
  if (target.all === "project" && project !== scope)
    throw Error(
      "全基盤を指定するには、画面上部で「すべての基盤」「すべての Fabric」を選択してください。今の範囲に限る場合は「選択範囲の全台」と入力してください。",
    );
  if (
    !inv.current ||
    inv.pending ||
    (prior &&
      (prior.project !== project ||
        prior.scope !== scope ||
        inv.current !== prior.inventory ||
        Date.now() >= prior.expires))
  )
    throw Error(staleDraft);
  const fabrics = target.all
    ? inv.fabrics
    : inv.fabrics.filter((f) => f.id === target.fabric);
  if (!target.all && fabrics.length !== 1) throw Error(staleDraft);
  const rows = target.all
    ? inv.rows
    : inv.rows.filter(
        (r) =>
          r.fabric_ids.includes(target.fabric) &&
          (!target.host || r.hostname === target.host),
      );
  const targets = rows.map((r) => r.hostname).sort();
  const systems = new Set(rows.map((r) => r.device_type));
  if (!rows.length || rows.length > 1000)
    throw Error("収集対象は 1～1,000 台です。機器範囲を確認してください。");
  if (new Set(targets).size !== rows.length) throw Error(staleDraft);
  const unsupported = rows.filter(
    (r) =>
      r.dci_route_server ||
      r.fabric_ids.length !== 1 ||
      !["nxos", "eos"].includes(r.device_type),
  );
  if (unsupported.length)
    throw Error(
      "対象に DCI 経路サーバー、Fabric 未所属・重複所属、または未対応 OS の機器が " +
        unsupported.length +
        " 台含まれます。自動で除外しません。対象を絞って再確認してください。",
    );
  // Reconcile each member against the published inventory before proposing a batch.
  const hosts = new Map(rows.map((r) => [r.hostname, r.fabric_ids[0]]));
  const groups = fabrics
    .map((f) => ({
      id: f.id,
      hosts: f.members.filter((h) => !target.host || h === target.host).sort(),
    }))
    .filter((g) => g.hosts.length > 0)
    .sort((a, b) => a.id.localeCompare(b.id));
  if (
    groups.some((g) => g.hosts.some((h) => hosts.get(h) !== g.id)) ||
    JSON.stringify(groups.flatMap((g) => g.hosts).sort()) !==
      JSON.stringify(targets) ||
    (prior && JSON.stringify(groups) !== JSON.stringify(prior.groups))
  )
    throw Error(staleDraft);
  if (groups.length > 1) {
    const policy = await request(
      "projects/" + encodeURIComponent(project) + "/collection-policy",
    );
    if (!groups.every((g) => policy.allowed_fabric_ids.includes(g.id)))
      throw Error(
        "対象の全 Fabric で一括収集の許可が必要です。Project オーナーに「IAM と管理 → 基本ロール → 複数 Fabric への収集」を確認するか、Fabric を 1 つ指定してください。",
      );
  }
  const profiles = Array.from(systems)
    .sort()
    .map((os) => "network-baseline-" + os);
  const result = await request(
    "projects/" + encodeURIComponent(project) + "/health-observation",
    {
      scope_id: scope,
      targets,
      profiles,
      inspection: true,
      observation: { auto: false, mode: "related", extra: [], excluded: [] },
    },
  );
  const skipped: string[] = result.inspection_skipped || [];
  if (
    result.inventory_revision !== inv.current ||
    !result.revision ||
    JSON.stringify([...result.targets].sort()) !== JSON.stringify(targets) ||
    (prior &&
      (result.revision !== prior.revision ||
        JSON.stringify(prior.targets) !== JSON.stringify(targets) ||
        Date.now() >= prior.expires))
  )
    throw Error(staleDraft);
  return {
    ...target,
    groups,
    project,
    scope,
    inventory: inv.current,
    targets,
    profiles,
    skipped,
    revision: result.revision,
    expires: prior?.expires ?? Date.now() + 300000,
  };
}

export function CollectionAssist({
  project,
  scope,
  api,
  initial,
  open,
  saved,
}: {
  project: string;
  scope: string;
  api: Request;
  initial: string;
  open: (d: CollectionDraft) => void;
  saved: () => void;
}) {
  const [text, setText] = useState(initial);
  const [draft, setDraft] = useState<CollectionDraft>();
  const [choices, setChoices] = useState<Target[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const generation = useRef(0);
  const input = useRef<HTMLInputElement>(null);
  const summary = useRef<HTMLDivElement>(null);
  const ambiguous =
    /(状態確認|状態を確認)/.test(normalize(text)) && !/収集/.test(text);
  function reset() {
    generation.current++;
    setDraft(undefined);
    setError("");
    setChoices([]);
    setBusy(false);
  }
  async function check(choice?: Target) {
    reset();
    const ticket = generation.current;
    setBusy(true);
    try {
      const inv: Inventory = await api(
        "projects/" +
          encodeURIComponent(project) +
          "/inventory?scope_id=" +
          encodeURIComponent(scope),
      );
      if (ticket !== generation.current) return;
      const matches = resolveTarget(text, inv);
      if (!matches.length)
        throw Error(
          "選択範囲で対象を特定できません。機器名または Fabric ID を正確に指定してください。",
        );
      if (!choice && matches.length > 1) {
        setChoices(matches);
        return;
      }
      const target = choice
        ? matches.find(
            (t) => t.host === choice.host && t.fabric === choice.fabric,
          )
        : matches[0];
      if (!target) throw Error(staleDraft);
      const proposal = await inspectTargets(api, project, scope, inv, target);
      if (ticket === generation.current) setDraft(proposal);
    } catch (e: any) {
      if (ticket === generation.current) setError(e.message);
    } finally {
      if (ticket === generation.current) setBusy(false);
    }
  }
  useEffect(() => {
    if (initial && !ambiguous) void check();
    else input.current?.focus();
    return () => {
      generation.current++;
    };
  }, []);
  useEffect(() => {
    if (!draft) return;
    summary.current?.scrollIntoView({ block: "nearest" });
    const id = window.setTimeout(
      () => {
        reset();
        setError(staleDraft);
      },
      Math.max(0, draft.expires - Date.now()),
    );
    return () => window.clearTimeout(id);
  }, [draft]);
  return (
    <section aria-label="収集依頼" className="ai-collect">
      <Title headingLevel="h2" size="lg">
        収集を依頼
      </Title>
      <p>
        選択中の範囲で台帳を照合します。推論先への送信・機器への接続はありません。
      </p>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (!busy && text.trim()) void check();
        }}
      >
        <label>
          機器名・Fabric ID または収集依頼
          <input
            ref={input}
            value={text}
            maxLength={2000}
            autoComplete="off"
            onChange={(e) => {
              reset();
              setText(e.target.value);
            }}
          />
        </label>
        {!draft && (
          <p>
            例　leaf01 の情報収集をして
            <br />
            blue Fabric の機器全体の正常性確認をして
            <br />
            すべての基盤の機器の情報を収集して
          </p>
        )}
        {ambiguous && (
          <p>保存結果を確認するか、新しく収集する対象を確認してください。</p>
        )}
        <Button
          type="submit"
          variant="secondary"
          isDisabled={busy || !text.trim()}
        >
          収集対象を確認
        </Button>
        <Button variant="link" type="button" onClick={saved}>
          保存済みの収集結果を開く
        </Button>
      </form>
      {busy && <p role="status">対象と権限を確認しています…</p>}
      {error && <Alert isInline variant="warning" title={error} />}
      {choices.length > 1 && (
        <>
          <p>同名の候補があります。対象を選択してください。</p>
          {choices.map((c) => (
            <Button
              key={JSON.stringify(c)}
              variant="secondary"
              onClick={() => void check(c)}
            >
              {c.host ? "機器 " + c.host : "全台"} ／ Fabric {c.fabric}
            </Button>
          ))}
        </>
      )}
      {draft && (
        <div ref={summary} aria-live="polite">
          <Title headingLevel="h3" size="md">
            {draft.all
              ? draft.all === "project"
                ? "すべての基盤"
                : "選択範囲の全台"
              : "Fabric " + draft.fabric}{" "}
            ／ 対象 {draft.targets.length} 台
          </Title>
          <p>通常点検 ・ {draft.profiles.join("、")}</p>
          {draft.all && (
            <p>
              現在の Project で閲覧可能な範囲の {draft.groups.length} Fabric
              が対象です。判定は Fabric ごとに行います。
            </p>
          )}
          <ul>
            {draft.groups.map((g) => (
              <li key={g.id}>
                {draft.all && (
                  <strong>
                    {g.id}（{g.hosts.length} 台）
                  </strong>
                )}
                {g.hosts.map((h) => (
                  <div key={h}>
                    {h}
                    {draft.skipped.includes(h) ? "（計画停止で省略）" : ""}
                  </div>
                ))}
              </li>
            ))}
          </ul>
          {draft.skipped.length > 0 && (
            <p>計画停止で省略する機器は {draft.skipped.length} 台です。</p>
          )}
          {draft.skipped.length === draft.targets.length ? (
            <p>全台が計画停止中です。</p>
          ) : (
            <>
              <p>
                候補は照合から 5
                分間有効です。接続条件の指定・実行確認は移動先で行います。
              </p>
              <Button
                onClick={() => {
                  if (Date.now() >= draft.expires) {
                    reset();
                    setError(staleDraft);
                    return;
                  }
                  open(draft);
                }}
              >
                収集・正常性確認で開く
              </Button>
            </>
          )}
        </div>
      )}
    </section>
  );
}
