import { Waiting } from "./waiting/Waiting";
import {
  OutputChoice,
  OutputRetry,
  RetryChange,
  OutputSummary,
  validOutput,
  again,
  breakdown,
  Choice,
  Generation,
} from "./AiOutput";
import {
  TimeChoice,
  validTime,
  WaitControls,
  WaitTimes,
  transportMessage,
  Timing,
  checkingStatus,
  statusDelay,
} from "./AiWait";
import React, { useEffect, useRef, useState } from "react";
import type { Draft } from "./AiChat";
import type { APIError } from "./api-response";
import { Alert, Button, Spinner } from "@patternfly/react-core";
import { diagnosisRequest, findingRequest } from "./AiFindings";
import { usd } from "./AiFields";

type Route = {
  generation?: Generation;
  id: string;
  provider: string;
  name: string;
  scheme: string;
};
type Request = (
  path: string,
  body?: object,
  token?: string,
  revision?: number,
) => Promise<any>;
export const relations: Record<string, string> = {
  agent: "調査計画",
  ntp_servers: "NTP 設定先",
  ntp_sync: "NTP 同期状態",
  devices: "機器台帳",
  features: "feature 宣言",
  lines: "設定行",
};
const labels: Record<string, string> = {
  argument: "引数の位置",
  command: "コマンド",
  prefix: "前方一致",
  contains: "部分一致",
  exact: "完全一致",
  count: "異なる値の数",
  present: "設定の有無",
  sync: "同期",
  platform: "機種区分",
  fabric: "Fabric",
  feature: "feature",
  eq: "＝",
  in: "に含む",
  ge: "≧",
  le: "≦",
  yes: "あり",
  no: "なし",
  known: "確認済み",
  missing: "未取得",
  unknown: "確認不能",
  unobserved: "未観測",
  different: "別の収集回・未観測",
  oversize: "容量超過",
  by_endpoint: "値別",
  by_device_set: "組み合わせ別",
  devices: "機器別",
};
export const routesText = {
  help: "使い方を確認する",
  improve: "設定の改善方法を相談する",
  survey: "台帳や保存設定を集計する",
  checklist: "保存した判定の一覧を見る",
  investigate: "障害の原因を調べる",
  inspect: "保存した状態を確認する",
  compare: "前後の状態を比較する",
  collect: "新しく収集する対象を確認する",
  clarify: "何を確認したいですか？",
};
const materialText = {
  counters: "ポート別カウンターで異常箇所を探す",
  interface: "インターフェースの状態やエラーを確認する",
  logging: "機器ログで関連イベントを確認する",
  config: "関連設定を照合する",
  peers: "LLDP で観測した対向機器の資料も確認する",
  lldp: "LLDP の隣接情報を確認する",
  ospf: "OSPF の隣接とタイマー、経路を確認する",
  bgp: "BGP の接続状況を確認する",
  ntp: "NTP の同期状態を確認する",
  vpc: "vPC の構成と状態を確認する",
  evpn: "EVPN や NVE の状態を確認する",
  environment: "環境センサーと機器構成を確認する",
};
type RouteName = keyof typeof routesText;
export type Objective = Exclude<RouteName, "clarify">;
export type AgentPlan = {
  route: RouteName;
  focus: string;
  materials: (keyof typeof materialText)[];
  // Plans saved before v2 have just the three fields above.
  version?: 2;
  additional?: Objective[];
  remediation?: boolean;
  collection?: "requested" | "excluded" | "unspecified";
  clarification?: "none" | "source" | "target" | "purpose" | "unsupported";
};

const clarifications = {
  source: "保存済みの状態を見ますか？ 新しく収集しますか？",
  target: "どの機器または Fabric を調べますか？ 質問に対象を追加してください。",
  purpose: routesText.clarify,
  unsupported: "この依頼には対応していません。確認したい内容を選んでください。",
  none: routesText.clarify,
};

export function Proposal({
  value,
  apply,
  edit,
}: {
  value: AgentPlan;
  apply?: (p: AgentPlan) => void;
  edit?: () => void;
}) {
  const clarify = value.route === "clarify";
  const choices = (Object.keys(routesText) as RouteName[]).filter(
    (k): k is Objective =>
      k !== "clarify" && !(k === "collect" && value.collection === "excluded"),
  );
  const choose = (route: Objective) => {
    const additional = value.additional?.filter((r) => r !== route);
    apply?.({
      ...value,
      route,
      additional,
      clarification: "none",
      materials:
        route === "investigate" || additional?.includes("investigate")
          ? value.materials
          : [],
    });
  };
  const options = (list: Objective[]) => (
    <div className="ai-time">
      {list.map((route) => (
        <Button key={route} variant="secondary" onClick={() => choose(route)}>
          {routesText[route]}
        </Button>
      ))}
    </div>
  );
  return (
    <div className="ai-agent">
      <h3>
        {clarify
          ? clarifications[value.clarification ?? "purpose"]
          : routesText[value.route]}
      </h3>
      {!!value.additional?.length && (
        <p>
          続けて確認すること　
          {value.additional.map((r) => routesText[r]).join("、")}
        </p>
      )}
      {value.remediation && (
        <p>修正方針も相談します。設定の投入は行いません。</p>
      )}
      {value.collection === "excluded" && <p>新しい収集は行いません。</p>}
      {value.materials.length > 0 && (
        <ol>
          {value.materials.map((k) => (
            <li key={k}>{materialText[k]}</li>
          ))}
        </ol>
      )}
      {apply && (
        <>
          <p>
            まだ資料の送信や収集は行っていません。対象と送信内容は別途確認します。
          </p>
          {clarify ? (
            value.clarification === "source" ? (
              options(["inspect", "collect"])
            ) : value.clarification === "target" ? null : (
              options(choices)
            )
          ) : (
            <div>
              <Button onClick={() => apply(value)}>この方針で進む</Button>
            </div>
          )}
          {(!clarify || value.clarification === "source") && (
            <details>
              <summary>目的を選び直す</summary>
              {options(choices)}
            </details>
          )}
          {edit && (
            <div>
              <Button variant="link" isInline onClick={edit}>
                質問を補足・修正
              </Button>
            </div>
          )}
        </>
      )}
    </div>
  );
}

type Plan = AgentPlan & {
  relation: string;
  source: string;
  filters: { column: string; op: string; value: string }[];
  views: string[];
};
type Evidence = {
  value: string;
  line?: number;
  vrf?: string;
  prefer?: boolean;
  occurrences?: number;
  commands?: string[];
  peers?: string[];
};
type Result = {
  total: number;
  matched: number;
  known: number;
  failed: number;
  absent: number;
  distinct: number;
  routes: number;
  page: number;
  pages: number;
  group_page: number;
  group_pages: number;
  earliest?: string;
  latest?: string;
  version: string;
  current: string;
  status: Record<string, number>;
  groups: {
    view: string;
    values: string[];
    count: number;
    hosts: string[];
    paths: {
      fabric: string | null;
      vrf: string | null;
      hosts: string[];
      preferred: string[];
    }[];
  }[];
  rows: {
    id: string;
    host: string;
    values: string[];
    status: string;
    fabrics: string[];
    matched: boolean;
    failed: boolean;
    at?: string;
    record?: string;
    sha256?: string;
    evidence?: Evidence[];
  }[];
};
type Step =
  | "ask"
  | "preview"
  | "running"
  | "plan"
  | "table"
  | "expired"
  | "failed";
function display(value: string, relation: string) {
  return relation === "ntp_sync"
    ? value === "yes"
      ? "同期済み"
      : value === "no"
        ? "未同期"
        : "確認できない"
    : value;
}
export function Report({
  data,
  relation,
  show,
}: {
  data: Result;
  relation: string;
  show: (page: number, detail?: number, group?: number) => void;
}) {
  const groupPage = data.group_page;
  const setGroupPage = (g: number) => show(data.page, undefined, g);
  const time = (value: string) =>
    new Date(value).toLocaleString("ja-JP", { timeZone: "Asia/Tokyo" }) +
    " JST";
  return (
    <>
      <h3>
        該当 {data.matched} 台 ／ 対象 {data.total} 台
      </h3>
      <p>
        確認済み {data.known} 台
        {relation !== "devices" && relation !== "ntp_sync" && (
          <>（設定行なし {data.absent} 台）</>
        )}
        {Object.entries(data.status)
          .filter(([s]) => s !== "known")
          .map(([s, n]) => (
            <span key={s}>
              {" "}
              ・ {labels[s]} {n} 台
            </span>
          ))}{" "}
        {data.failed > 0 && <> ・ 直近の試行失敗等 {data.failed} 台</>}
        {data.earliest && (
          <>
            <br />
            取得 {time(data.earliest)}
            {data.latest &&
              data.latest !== data.earliest &&
              " 〜 " + time(data.latest)}
          </>
        )}
      </p>
      {relation === "ntp_servers" && (
        <p>
          設定先 {data.distinct} 種類 ・ Fabric／VRF 別 {data.routes}{" "}
          組。実際の同期先は設定だけでは確認できません。
        </p>
      )}
      {relation === "ntp_sync" && (
        <p>
          保存した観測結果に基づきます。確認できない機器は未同期に含めません。
          追加質問の対象は判定できた該当機器です。
        </p>
      )}
      {!!data.groups.length && (
        <>
          <table aria-label="集計結果">
            <thead>
              <tr>
                {relation !== "ntp_sync" && <th>分類</th>}
                <th>{relation === "ntp_sync" ? "同期状態" : "値"}</th>
                <th>台数</th>
                <th>機器</th>
              </tr>
            </thead>
            <tbody>
              {data.groups.map((g, n) => (
                <tr key={n}>
                  {relation !== "ntp_sync" && <td>{labels[g.view]}</td>}
                  <td>
                    {g.values.map((v) => display(v, relation)).join("、") ||
                      "設定なし"}
                  </td>
                  <td>{g.count}</td>
                  <td>
                    {g.hosts.length > 5 ? (
                      <details>
                        <summary>機器一覧を表示（{g.hosts.length} 台）</summary>
                        {g.hosts.join("、")}
                      </details>
                    ) : (
                      g.hosts.join("、") || "—"
                    )}
                    {g.paths.length > 0 && (
                      <details>
                        <summary>経路別の内訳</summary>
                        {g.paths.map((p, index) => (
                          <p key={index}>
                            Fabric {p.fabric ?? "未所属"} ／ VRF{" "}
                            {p.vrf ?? "指定なし"} ・ {p.hosts.length} 台<br />
                            {p.hosts.join("、")}
                            {p.preferred.length > 0 && (
                              <>（優先指定 {p.preferred.join("、")}）</>
                            )}
                          </p>
                        ))}
                      </details>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {data.group_pages > 1 && (
            <div>
              <Button
                isDisabled={!groupPage}
                onClick={() => setGroupPage(groupPage - 1)}
              >
                前の分類
              </Button>{" "}
              {groupPage + 1} / {data.group_pages}{" "}
              <Button
                isDisabled={groupPage + 1 >= data.group_pages}
                onClick={() => setGroupPage(groupPage + 1)}
              >
                次の分類
              </Button>
            </div>
          )}
        </>
      )}
      <p>調査の詳細 ・ 保存時点の記録です。現在の状態は未確認です。</p>
      <table aria-label="機器別の調査結果">
        <thead>
          <tr>
            <th>機器・Fabric</th>
            <th>保存結果</th>
            <th>根拠</th>
          </tr>
        </thead>
        <tbody>
          {data.rows.map((r, i) => (
            <tr key={r.id}>
              <td>
                {r.host}
                <br />
                <small>{r.fabrics.join("、")}</small>
              </td>
              <td>
                {r.matched
                  ? "該当"
                  : r.status === "known"
                    ? "非該当"
                    : labels[r.status]}
                <br />
                {r.values.map((v) => display(v, relation)).join("、")}
                {r.failed && <p>最新試行は成功していません</p>}
              </td>
              <td>
                {r.at && (
                  <small>
                    {time(r.at)}
                    <br />
                  </small>
                )}
                <Button
                  variant="link"
                  isInline
                  onClick={() => show(data.page, r.evidence ? undefined : i)}
                >
                  {r.evidence ? "閉じる" : "根拠を開く"}
                </Button>
                {r.evidence && (
                  <div>
                    <details>
                      <summary>記録情報</summary>公開 ID {r.id}
                      <br />
                      {r.record && (
                        <>
                          記録 {r.record}
                          <br />
                          SHA-256 {r.sha256}
                        </>
                      )}
                    </details>
                    {r.evidence.map((e, k) => (
                      <p key={k}>
                        {e.line ? (
                          <>
                            秘密値除去後 {e.line} 行目 ・ {e.value}（
                            {e.occurrences} 行）
                            {relation === "ntp_servers" && (
                              <>
                                {" "}
                                VRF {e.vrf ?? "指定なし"}
                                {e.prefer ? " 優先" : ""}
                              </>
                            )}
                          </>
                        ) : (
                          <>
                            {e.commands?.join("、")} {e.peers?.join("、")}
                          </>
                        )}
                      </p>
                    ))}
                  </div>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {data.pages > 1 && (
        <div>
          <Button isDisabled={!data.page} onClick={() => show(data.page - 1)}>
            前の機器
          </Button>{" "}
          {data.page + 1} / {data.pages}{" "}
          <Button
            isDisabled={data.page + 1 >= data.pages}
            onClick={() => show(data.page + 1)}
          >
            次の機器
          </Button>
        </div>
      )}
      <small>
        台帳 {data.current} ・ 解析 {data.version} ・ 台数は公開 ID で重複を除去
      </small>
    </>
  );
}

// Only edit the local draft. The server still matches and masks the next preview.
function PlanTargetCorrection({
  api,
  project,
  scope,
  question,
  edit,
}: {
  api: Request;
  project: string;
  scope: string;
  question: string;
  edit: (text: string) => void;
}) {
  const [names, setNames] = useState<string[]>();
  const [loading, setLoading] = useState(false);
  const [problem, setProblem] = useState(false);
  const [choice, choose] = useState("");
  const [position, selectPosition] = useState(0);
  const words = Array.from(question.matchAll(/[A-Za-z0-9_.-]+/g)).filter(
    (m) => /[a-z]+[-_\d]+[\w-]*\d/i.test(m[0]) && m[0].length < 28,
  );
  if (!words.length) return null;
  async function loadNames() {
    setLoading(true);
    setProblem(false);
    try {
      const inv: {
        rows: { hostname: string; fabric_ids: string[] }[];
        fabrics: { id: string }[];
      } = await api(
        "projects/" +
          encodeURIComponent(project) +
          "/inventory?scope_id=" +
          encodeURIComponent(scope),
      );
      const visible = new Set(inv.fabrics.map((f) => f.id));
      const entries = inv.rows.flatMap((row) => [
        row.hostname,
        ...row.fabric_ids.filter((id) => visible.has(id)),
      ]);
      setNames([...new Set(entries)].sort());
    } catch {
      setProblem(true);
    } finally {
      setLoading(false);
    }
  }
  if (!names)
    return (
      <div>
        <Button variant="link" isDisabled={loading} onClick={loadNames}>
          台帳から名前を選び直す
        </Button>
        {problem && (
          <p role="alert">
            台帳を取得できません。範囲を確認するか、質問を直接修正してください。
          </p>
        )}
      </div>
    );
  const known = new Set(names.map((n) => n.toLowerCase()));
  const missing = words.filter((w) => !known.has(w[0].toLowerCase()));
  if (!missing.length)
    return <p>機器名以外の識別子や実行指示も確認してください。</p>;
  if (!names.length)
    return (
      <p>選択範囲に機器がありません。画面上部の範囲を確認してください。</p>
    );
  const word = missing[position];
  return (
    <div>
      <label>
        置き換える語
        <select
          value={position}
          onChange={(e) => {
            selectPosition(Number(e.target.value));
            choose("");
          }}
        >
          {missing.map((m, i) => (
            <option key={m.index} value={i}>
              {m[0]}（{m.index + 1} 文字目）
            </option>
          ))}
        </select>
      </label>
      <label>
        台帳の機器名・Fabric ID
        <select value={choice} onChange={(e) => choose(e.target.value)}>
          <option value="">選択してください</option>
          {names.map((n) => (
            <option key={n} value={n}>
              {n}
            </option>
          ))}
        </select>
      </label>
      <Button
        variant="secondary"
        isDisabled={!choice}
        onClick={() =>
          edit(
            question.slice(0, word.index) +
              choice +
              question.slice(word.index + word[0].length),
          )
        }
      >
        質問に反映
      </Button>
    </div>
  );
}

export function AiSurvey({
  checklist,
  consult,
  onEdit,
  temporary,
  api,
  project,
  scope,
  routes,
  scopeTitle,
  selected,
  text,
  liveTurn,
  continuation,
  agent,
  proposal,
  apply,
}: {
  agent?: boolean;
  proposal?: AgentPlan;
  apply: (plan: AgentPlan, text: string, model: string) => void;
  checklist: (text: string) => void;
  consult?: (text: string) => void;
  onEdit: (text: string) => void;
  temporary: boolean;
  continuation?: Draft["continuation"];
  liveTurn?: Draft["live"];
  api: Request;
  project: string;
  scope: string;
  routes: Route[];
  scopeTitle?: string;
  selected: string;
  text: string;
}) {
  const [timing, clock] = useState<Timing>();
  const [retry, retryOf] = useState<string | undefined>(
    continuation?.retry ?? undefined,
  );
  const [nextTime, choose] = useState(0);
  const [saved, markSaved] = useState("");
  const [question, setQuestion] = useState(text);
  const [rejected, setRejected] = useState(false);
  function editQuestion(next: string) {
    fail("");
    setRejected(false);
    setQuestion(next);
    onEdit(next);
  }
  const [restored, setRestored] = useState(!!(proposal || liveTurn));
  const [model, setModel] = useState(
    routes.find((m) => m.id === selected)?.id || routes[0]?.id,
  );
  const [step, set] = useState<Step>(
    liveTurn ? "running" : proposal ? "plan" : "ask",
  );
  const reopen = useRef(liveTurn?.aggregated);
  const statusTurn = useRef(liveTurn?.status_only ? liveTurn.turn : undefined);
  const [rechecking, setRechecking] = useState(false);
  const [phase, setPhase] = useState("received");
  const [elapsed, seconds] = useState(Math.floor(liveTurn?.elapsed || 0));
  const started = useRef(performance.now() - elapsed * 1000);
  useEffect(() => {
    if (step !== "running") return;
    const timer = setInterval(
      () => seconds(Math.floor((performance.now() - started.current) / 1000)),
      1000,
    );
    return () => clearInterval(timer);
  }, [step]);
  const [choice, setChoice] = useState<Choice>({});
  const [failureCode, setFailureCode] = useState("");
  const generation = routes.find((r) => r.id === model)?.generation;
  const [preview, review] = useState<any>(
    liveTurn && { ...liveTurn, question: text },
  );
  const [turn, setTurn] = useState(liveTurn?.turn || "");
  const [plan, setPlan] = useState<Plan | undefined>(
    proposal && {
      ...proposal,
      relation: "agent",
      source: "none",
      views: [],
      filters: [],
    },
  );
  const [data, result] = useState<Result>();
  const [previous, follow] = useState(
    liveTurn?.previous || continuation?.previous || "",
  );
  const [usage, setUsage] = useState("");
  const [error, fail] = useState("");
  const [busy, wait] = useState(false);
  const active = useRef(true);
  const lock = useRef(false);
  const chat = useRef<
    { path: string; revision: number; expires: string } | undefined
  >(liveTurn || continuation ? { ...(liveTurn || continuation)! } : undefined);
  const close = () => {
    const c = chat.current;
    chat.current = undefined;
    if (c)
      void api(c.path + "close", {}, undefined, c.revision).catch(() => {});
  };
  useEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
      if (chat.current?.revision === 1) close();
    };
  }, []);
  function invalidate(message: string) {
    result(undefined);
    review(undefined);
    setPlan(undefined);
    fail(message);
    set("expired");
    // Leave an accepted turn available from notifications on a transient disconnect.
    if (chat.current?.revision === 1) close();
    else chat.current = undefined;
  }
  const expires = chat.current?.expires;
  useEffect(() => {
    if (!expires) return;
    const timer = setTimeout(
      () =>
        invalidate(
          "調査の期限が切れました。質問に戻り、対象を選び直してください。",
        ),
      Math.max(0, Date.parse(expires) - Date.now()),
    );
    return () => clearTimeout(timer);
  }, [expires]);
  async function perform(fn: () => Promise<void>) {
    if (lock.current) return;
    lock.current = true;
    wait(true);
    fail("");
    try {
      await fn();
    } catch (e) {
      if (!active.current) return;
      const problem = e as APIError;
      if (
        problem?.status === 503 &&
        problem.code === "WEBUI_STORAGE_UNAVAILABLE"
      ) {
        if (step === "ask") {
          review(undefined);
          fail(problem.message);
          return;
        }
        // Do not send a close request while acceptance is uncertain.
        if (step === "preview") chat.current = undefined;
      }
      invalidate(e instanceof Error ? e.message : String(e));
    } finally {
      lock.current = false;
      wait(false);
    }
  }
  useEffect(() => {
    if (!turn || step !== "running") return;
    let live = true,
      timer: number;
    let retries = 0;
    async function poll() {
      try {
        const r = await api("ai/turns/" + turn);
        if (!live || !chat.current) return;
        retries = 0;
        setRechecking(false);
        setPhase(r.state);
        clock(r.timing);
        if (r.usage?.length)
          setUsage(
            r.usage
              .map(
                (u: any) =>
                  u.tokens +
                  " tokens ・ " +
                  usd(u.cost) +
                  " USD（" +
                  (u.state === "confirmed" ? "確定" : "保留") +
                  "） " +
                  breakdown(u),
              )
              .join("、"),
          );
        if (r.state === "completed") {
          if (statusTurn.current === turn) {
            // Reauthorize the original sources before restoring any question or plan.
            const draft: Draft = await api("ai/turns/" + turn + "/resume");
            if (!live || !chat.current) return;
            const current = draft.live;
            if (
              !current ||
              current.turn !== turn ||
              current.status_only ||
              current.path !== chat.current.path ||
              current.revision !== chat.current.revision
            ) {
              invalidate(
                "調査の状態が変わりました。ベルから最新の通知を開いてください。",
              );
              return;
            }
            statusTurn.current = undefined;
            setQuestion(draft.question);
            review({ ...current, question: draft.question });
            follow(current.previous || "");
            reopen.current = current.aggregated;
          }
          setPlan(r.plan);
          set("plan");
          if (reopen.current) {
            reopen.current = false;
            show(0);
          }
          return;
        }
        if (
          ["cancelled", "failed", "interrupted", "aborted", "unknown"].includes(
            r.state,
          ) ||
          r.error
        ) {
          const code = r.error?.code || r.error || r.state;
          setFailureCode(code);
          const reason =
            code === "AI_OUTPUT_LIMIT"
              ? "調査条件の生成が出力上限に達しました。時間を延長しても出力枠は増えません。集計は実行していません。"
              : code === "AI_INVALID_RESPONSE"
                ? "推論先の応答形式が調査用の設定と一致しません。モデルの JSON Schema または Tool Calling 対応を確認してください。集計は実行していません。"
                : code === "AI_INVALID_JSON"
                  ? "推論先の回答を調査用の JSON として読み取れませんでした。集計は実行していません。"
                  : code === "AI_INVALID_SCHEMA"
                    ? "推論先が作成した調査条件を検証できませんでした。集計は実行していません。「質問を編集」で調べたい設定や状態と、一覧にしたい項目を指定してください。"
                    : code === "AI_STALE"
                      ? "資料・権限・期限を再確認できませんでした。収集や更新の終了後に対象を確認してください。"
                      : "利用状況と対応範囲を確認してください。";
          const message =
            code +
            " ・ " +
            (transportMessage({ ...r, error: code }) ||
              (code === "AI_PROVIDER_TIMEOUT"
                ? "推論がタイムアウトしました。推論先で処理が続いている場合があります。再実行前に利用量と推論先の記録を確認してください。"
                : reason)) +
            " 自動再送はしません。";
          if (code === "AI_STALE") {
            invalidate(message);
            return;
          }
          fail(message);
          set("failed");
          return;
        }
        timer = window.setTimeout(poll, 800);
      } catch (e) {
        if (!live || !chat.current) return;
        const delay = statusDelay(e, retries);
        if (!delay)
          return invalidate(e instanceof Error ? e.message : String(e));
        retries++;
        setRechecking(true);
        timer = window.setTimeout(poll, delay);
      }
    }
    void poll();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [step, turn]);
  useEffect(() => {
    if (!turn || !["plan", "table", "ask", "preview"].includes(step)) return;
    let live = true;
    const timer = setInterval(() => {
      void api("ai/turns/" + turn).catch((e) => {
        if (live && chat.current)
          invalidate(e instanceof Error ? e.message : String(e));
      });
    }, 10000);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [step, turn]);
  const questionLength = Array.from(question.normalize("NFKC")).length;
  function ask() {
    if (questionLength > 512) return;
    setRejected(false);
    void perform(async () => {
      if (!chat.current) {
        const c = await api(
          "projects/" + encodeURIComponent(project) + "/ai/conversations",
          {
            scope_id: scope,
            purpose: "survey",
            agent: agent || undefined,
            model_id: model,
            request_key: crypto.randomUUID(),
          },
        );
        chat.current = {
          path: "ai/conversations/" + c.id + "/",
          revision: c.revision,
          expires: c.expires_at,
        };
        if (!active.current) {
          close();
          return;
        }
      }
      const current = chat.current;
      try {
        const p = await api(current.path + "preview", {
          question,
          ...choice,
          previous_turn: previous || undefined,
        });
        if (!active.current || chat.current !== current) return;
        review({
          ...p,
          timeout: nextTime ? Math.min(nextTime, p.max_timeout) : p.timeout,
        });
        set("preview");
      } catch (e) {
        if (!active.current || chat.current !== current) return;
        const error = e as APIError;
        // Only a rejected preview can be corrected in place. Never retry a send.
        if (error?.status !== 422 || error.code !== "AI_DISCLOSURE_DENIED")
          throw e;
        review(undefined);
        setRejected(true);
        fail("推論先には送信していません。" + error.message);
      }
    });
  }
  function send() {
    void perform(async () => {
      const c = chat.current!;
      const r = await api(
        c.path + "turns",
        {
          survey_confirmed: true,
          timeout: preview.timeout,
          auto_save: preview.auto_save && !temporary,
          retry_of: retry || undefined,
          plaintext_confirmed: preview.http_usage === "standard",
          preview_id: preview.preview_id,
          request_key: crypto.randomUUID(),
        },
        undefined,
        c.revision,
      );
      if (!active.current || chat.current !== c) return;
      c.revision++;
      c.expires = r.expires_at ?? c.expires;
      clock(undefined);
      retryOf(undefined);
      choose(0);
      started.current = performance.now();
      seconds(0);
      setPhase("received");
      setTurn(r.turn_id);
      setUsage("");
      set("running");
    });
  }
  function show(
    page: number,
    detail?: number,
    group_page = data?.group_page ?? 0,
  ) {
    void perform(async () => {
      const r = await api("ai/turns/" + turn + "/survey", {
        page,
        detail,
        group_page,
        confirmed: true,
      });
      if (!chat.current || !active.current) return;
      result(r);
      set("table");
    });
  }
  if (!routes.length)
    return (
      <Alert
        isInline
        variant="info"
        title="保存資料の調査には Local モデルの専用委任が必要です。機器一覧から保存済み Config を手動検索できます。"
      />
    );
  function revise(limit = 0, change?: RetryChange) {
    void perform(async () => {
      const draft: Draft = await api(
        "ai/turns/" + turn + "/resume?revise=true",
      );
      if (
        !active.current ||
        !draft.live ||
        draft.live.status_only ||
        draft.live.path !== chat.current?.path ||
        draft.live.revision !== chat.current.revision
      )
        throw Error("会話を再確認してください。");
      follow(draft.live.previous || "");
      setQuestion(draft.question);
      choose(limit);
      setChoice(again(timing, generation, change));
      retryOf(turn);
      statusTurn.current = undefined;
      reopen.current = false;
      review(undefined);
      set("ask");
    });
  }
  const saveAction = timing?.saved ? (
    <small>
      {timing.answer_missing
        ? "質問のみ保存済み。容量不足で回答を保存できませんでした。"
        : "会話履歴に自動保存しました。"}
    </small>
  ) : (
    <>
      {" "}
      <Button
        variant="secondary"
        isDisabled={saved === turn}
        onClick={() => {
          const chatRef = chat.current;
          if (!chatRef) return;
          void perform(async () => {
            await api(
              chatRef.path + "save",
              { turn_id: turn },
              undefined,
              chatRef.revision,
            );
            markSaved(turn);
          });
        }}
      >
        {saved === turn
          ? "会話を保存しました"
          : step === "failed"
            ? "質問を履歴に保存"
            : "会話を保存"}
      </Button>
      <small>
        今回の調査を本人の会話履歴に設定期間内で保存します。資料や権限が変わると結果を再表示できません。
      </small>
    </>
  );
  const plain = preview?.scheme === "http";
  const firstQuestion = !agent && !previous && !retry && !continuation;
  const offerChecklist = firstQuestion && findingRequest(question);
  const planInstead = offerChecklist && diagnosisRequest(question) && consult;
  return (
    <section
      className="ai-survey"
      aria-label={agent ? "調査計画" : "保存資料の調査"}
    >
      <h2>{agent ? "AI に調査方法を相談" : "保存資料の調査"}</h2>
      {agent && (
        <p>
          目的と必要な資料を提案します。台帳で照合できた機器名や Fabric ID
          は計画用の質問で「対象」に置き換えます。ログや IP
          は入力しないでください。
        </p>
      )}
      {proposal && restored && step === "plan" && <p>{text}</p>}
      <small>
        {scopeTitle || "ヘッダーの選択範囲"} ・ 台帳と最新成功分 ・
        機器には接続しません
      </small>
      {error && <Alert isInline isLiveRegion variant="warning" title={error} />}
      {busy && <p role="status">確認しています…</p>}
      <fieldset disabled={busy}>
        {step === "failed" && (
          <>
            {agent && (
              <p>
                「質問に戻る」で元の質問を使って、手動で調査方法を選べます。
              </p>
            )}
            {timing && (
              <small>
                前回の推論時間の上限 {timing.timeout} 秒 ・{" "}
                {timing.saved ? "履歴に保存済み" : "一時会話"}
                。再実行は新しい推論です。
              </small>
            )}
            {saveAction}
            <div className="ai-time">
              {failureCode === "AI_OUTPUT_LIMIT" && (
                <OutputRetry
                  timing={timing}
                  generation={generation}
                  on={(change) => revise(timing?.timeout, change)}
                />
              )}
              {failureCode === "AI_PROVIDER_TIMEOUT" &&
                timing &&
                timing.timeout < timing.selectable && (
                  <Button
                    onClick={() =>
                      revise(Math.min(timing.selectable, timing.timeout + 300))
                    }
                  >
                    時間を延長して再確認
                  </Button>
                )}
              <Button
                variant="secondary"
                onClick={() => revise(timing?.timeout)}
              >
                同じ条件で再確認
              </Button>
              <Button variant="link" onClick={() => revise()}>
                質問を編集
              </Button>
            </div>
          </>
        )}
        {step === "ask" && retry && (
          <small>
            前回の質問を引き継ぎました。出力や時間を調整してから送信内容を再確認できます。
          </small>
        )}
        {step === "ask" && continuation && !turn && (
          <p>保存した調査の該当 {continuation.count} 台を引き継いでいます。</p>
        )}
        {step === "ask" && (
          <>
            <label>
              調査用の推論先
              <select
                value={model}
                disabled={!!chat.current}
                onChange={(e) => {
                  setChoice({});
                  setModel(e.target.value);
                }}
              >
                {routes.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.provider} ／ {m.name} ・ {m.scheme.toUpperCase()}
                  </option>
                ))}
              </select>
            </label>
            {previous && (
              <small>
                前回該当した機器が対象です。機器名や IP
                を書かずに「そのうち」で質問を続けられます。
              </small>
            )}
            <label>
              {previous ? "該当機器への追加質問" : "調べたいこと"}
              <textarea
                value={question}
                maxLength={2000}
                onKeyDown={(e) => {
                  if (
                    e.key !== "Enter" ||
                    e.shiftKey ||
                    e.nativeEvent.isComposing ||
                    e.keyCode === 229
                  )
                    return;
                  e.preventDefault();
                  if (!question.trim() || !validOutput(generation, choice))
                    return;
                  ask();
                }}
                rows={3}
                onChange={(e) => editQuestion(e.target.value)}
                placeholder={
                  previous
                    ? "そのうち NTP 同期済みと未同期を分けて一覧にしてください"
                    : "NTP サーバーの種類と設定している機器をまとめてください"
                }
              />
            </label>
            <small>
              {questionLength > 512 && (
                <strong role="alert">
                  質問を 512 文字以内にしてください。{" "}
                </strong>
              )}
              {questionLength} / 512 文字。Shift+Enter で改行。
              {agent
                ? "IP、秘密値、Config やログは入力しないでください。前の回答や資料は送りません。"
                : "機器名、IP、秘密値、Config やログは入力しないでください。集計結果や履歴は推論先に送りません。"}
            </small>
            {agent && rejected && (
              <PlanTargetCorrection
                api={api}
                project={project}
                scope={scope}
                question={question}
                edit={editQuestion}
              />
            )}
            {offerChecklist && (
              <>
                {planInstead && (
                  <>
                    <p>
                      不具合の調査は AI
                      に相談できます。計画用の質問では台帳で照合できた機器名を「対象」に置き換えます。送信前に確認できます。
                    </p>
                    <Button onClick={() => planInstead(question)}>
                      AI に調査方法を相談
                    </Button>
                  </>
                )}
                <p>
                  保存済みの判定は Checklist
                  から調べられます。質問は推論先に送りません。
                </p>
                <Button
                  variant={planInstead ? "secondary" : "primary"}
                  onClick={() => checklist(question)}
                >
                  Checklist の調査を確認
                </Button>
              </>
            )}
            <>
              <OutputChoice
                generation={generation}
                purpose="survey"
                value={choice}
                on={setChoice}
              />
              <Button
                isDisabled={
                  !question.trim() ||
                  questionLength > 512 ||
                  !validOutput(generation, choice)
                }
                onClick={ask}
              >
                {agent ? "計画の送信内容を確認" : "調査の送信内容を確認"}
              </Button>
            </>
          </>
        )}
        {preview?.question && step !== "ask" && (
          <p className="ai-user">{preview.question}</p>
        )}
        {step === "preview" && (
          <>
            <p>
              Local ／ {preview.destination}:{preview.port} → {preview.upstream}{" "}
              ／ {preview.model}
            </p>
            <p>
              {agent ? "台帳との照合範囲 " : "対象 "}
              {preview.count} 台。質問、調査方法の定義
              {previous ? "、前の調査種別" : ""}のみを送ります。推論 1 回 ・
              上限 {preview.max_tokens} tokens ・ {usd(preview.max_cost)} USD ・{" "}
              {preview.timeout} 秒
            </p>
            <OutputSummary preview={preview} />
            <TimeChoice
              value={preview.timeout}
              maximum={preview.max_timeout}
              on={(timeout) => review({ ...preview, timeout })}
            />
            <small>
              {preview.auto_save && !temporary
                ? "本人の会話履歴に保存します。"
                : "一時会話です。"}
            </small>
            {plain && (
              <Alert
                isInline
                variant="warning"
                title="HTTP では API Key と質問・応答が平文になり、盗聴・改ざんのおそれがあります。"
              />
            )}
            <div>
              <Button
                isDisabled={!validTime(preview.timeout, preview.max_timeout)}
                onClick={send}
              >
                {agent
                  ? plain
                    ? "確認して平文で調査計画を作成"
                    : "確認して調査計画を作成"
                  : plain
                    ? "確認して平文で条件を解釈"
                    : "確認して条件を解釈"}
              </Button>{" "}
              <Button
                variant="link"
                onClick={() => {
                  review(undefined);
                  set("ask");
                }}
              >
                確認を取り消す
              </Button>
            </div>
          </>
        )}
        {step === "running" && (
          <>
            <p role="status">
              <Spinner size="md" aria-label="処理中" />{" "}
              <strong>
                {rechecking
                  ? checkingStatus
                  : phase === "received"
                    ? "受け付けました。実行待ちです。"
                    : phase === "cancelling"
                      ? "停止を依頼しました。"
                      : agent
                        ? "調査方法と必要な資料を検討中です。"
                        : "調査条件を解釈中です。"}
              </strong>
              <br />
              {timing?.phase === "connecting"
                ? "接続・送信中 ・ "
                : timing?.phase === "waiting"
                  ? "応答待ち ・ "
                  : ""}
              <WaitTimes
                elapsed={elapsed}
                timeout={timing?.timeout ?? preview.timeout}
              />
              <br />
              期限内は通知から戻れます。送信済みの処理は取り消せない場合があります。
            </p>
            {phase === "running" && (
              <WaitControls key={turn} timing={timing} api={api} turn={turn} />
            )}
            <Button
              variant="secondary"
              onClick={() =>
                void perform(() => api("ai/turns/" + turn + "/cancel", {}))
              }
            >
              停止を依頼
            </Button>
            {phase !== "cancelling" && (
              <Waiting id={turn} target="ai" paused={rechecking} />
            )}
          </>
        )}
        {step === "plan" && (
          <strong role="status">
            {busy ? (
              <>
                <Spinner size="sm" aria-label="集計中" /> 保存資料を集計中
              </>
            ) : agent ? (
              "調査計画の確認待ち"
            ) : (
              "調査条件の確認待ち"
            )}
          </strong>
        )}
        {step === "table" && <strong role="status">集計完了</strong>}
        {usage && (
          <small>
            {step === "ask" || step === "preview"
              ? "前の質問の利用量"
              : "今回の利用量"}
            　{usage}
          </small>
        )}
        {agent && plan && step === "plan" && (
          <>
            {restored && (
              <Alert
                isInline
                variant="info"
                title="再開した計画には元の機器名や Fabric ID は含まれません。"
              >
                対象を選び直してください。集計は画面上部の選択範囲が対象です。範囲が違う場合は調査を開始しないでください。
              </Alert>
            )}
            <Proposal
              value={plan}
              apply={(p) => apply(p, question, model)}
              edit={() => {
                chat.current = undefined;
                setTurn("");
                setRestored(false);
                setPlan(undefined);
                review(undefined);
                set("ask");
              }}
            />
            {turn && saveAction}
          </>
        )}
        {!agent && plan && plan.source === "none" && (
          <Alert
            isInline
            variant="info"
            title={
              plan.relation === "clarify"
                ? "設定先と同期状態など、確認したい項目を一つに絞ってください。"
                : "この調査には未対応です。台帳、設定行、feature、NTP 設定先または保存済み同期状態を指定してください。"
            }
          />
        )}
        {plan && plan.source !== "none" && (
          <>
            <p>
              <strong>{relations[plan.relation]}</strong> ／{" "}
              {plan.views.map((k) => labels[k]).join("・")} ／{" "}
              {previous ? "前回該当" : "対象"} {preview.count} 台
            </p>
            <p>
              条件　
              {plan.filters
                .map(
                  (f) =>
                    labels[f.column] +
                    " " +
                    labels[f.op] +
                    " " +
                    (f.column === "sync"
                      ? display(f.value, plan.relation)
                      : f.column === "present"
                        ? labels[f.value]
                        : f.value),
                )
                .join(" かつ ") ||
                (plan.relation === "ntp_sync"
                  ? "同期済み・未同期・確認できない機器に分けて表示"
                  : "絞り込みなし")}
            </p>
            {step === "plan" && (
              <>
                <small>
                  依頼した条件がすべて含まれているか確認してください。集計は
                  alred 内で行います。
                </small>
                <Button onClick={() => show(0)}>この条件で集計</Button>
              </>
            )}
          </>
        )}
        {step === "plan" && (
          <Button
            variant="secondary"
            onClick={() => {
              setPlan(undefined);
              review(undefined);
              set("ask");
            }}
          >
            質問を修正
          </Button>
        )}
        {data && plan && (
          <>
            {saveAction}
            <Report data={data} relation={plan.relation} show={show} />
            <Button
              isDisabled={!data.matched}
              onClick={() => {
                setChoice({});
                follow(turn);
                result(undefined);
                review(undefined);
                setPlan(undefined);
                setQuestion("");
                set("ask");
              }}
            >
              該当 {data.matched} 台に続けて質問
            </Button>
          </>
        )}
      </fieldset>
    </section>
  );
}
