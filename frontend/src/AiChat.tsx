import { Waiting } from "./waiting/Waiting";
import {
  EvidenceDevices,
  InvestigationReport,
  AnswerReferences,
  type InvestigationAnswer,
  InvestigationScope,
  InvestigationOptions,
  useCatalog,
  namedTargets,
  planEvidence,
  MissingEvidence,
  EvidenceReview,
  Suggestions,
  expanded,
  savedTypes,
  toggleMaterial,
} from "./AiSavedEvidence";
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
  WaitControls,
  WaitTimes,
  transportGuidance,
  transportMessage,
  progressText,
  TimeChoice,
  validTime,
  checkingStatus,
  statusDelay,
} from "./AiWait";
import { AiFindings, descriptionTopic } from "./AiFindings";
import { AiSurvey, AgentPlan, Proposal, routesText } from "./AiSurvey";
import { configDraft, SavedConfigSearch } from "./SavedConfigSearch";
import { CollectionAssist, type CollectionDraft } from "./CollectionAssist";
import { usd } from "./AiFields";
import { ManualHelp } from "./ManualHelp";
import React, { useEffect, useState, useRef, useContext } from "react";
import {
  Button,
  Spinner,
  Alert,
  Title,
  Label,
  FormSelect,
  FormSelectOption,
} from "@patternfly/react-core";
import RhUiAiChatIcon from "@patternfly/react-icons/dist/esm/icons/rh-ui-ai-chat-icon";
import Chatbot, {
  ChatbotDisplayMode,
} from "@patternfly/chatbot/dist/dynamic/Chatbot";
import ChatbotHeader from "@patternfly/chatbot/dist/dynamic/ChatbotHeader";
import ChatbotContent from "@patternfly/chatbot/dist/dynamic/ChatbotContent";
import ChatbotFooter from "@patternfly/chatbot/dist/dynamic/ChatbotFooter";
import ChatbotWelcomePrompt from "@patternfly/chatbot/dist/dynamic/ChatbotWelcomePrompt";
import MessageBox from "@patternfly/chatbot/dist/dynamic/MessageBox";
import MessageBar from "@patternfly/chatbot/dist/dynamic/MessageBar";
type API = (
  path: string,
  body?: object,
  token?: string,
  revision?: number,
) => Promise<any>;
type Model = {
  generation?: Generation;
  survey?: boolean;
  name: string;
  id: string;
  provider: string;
  kind: string;
  deployment: "local" | "cloud";
  scheme: "http" | "https";
  http_usage?: "synthetic" | "standard" | null;
  purposes: Purpose[];
  manual: boolean;
  free: boolean;
  health_level: number;
  diagnostics?: boolean;
  sanitized_evidence?: boolean;
  legacy_health: boolean;
  model_free: boolean;
  free_granted: boolean;
  manual_granted: boolean;
  manual_purposes: Purpose[];
};
function destination(m: Model) {
  return m.scheme === "http"
    ? m.http_usage === "standard"
      ? "Local HTTP（平文・通常利用）"
      : "Local HTTP（平文・合成専用）"
    : m.deployment === "local"
      ? "Local"
      : "Cloud";
}
type Source = {
  fabric?: string;
  fabric_name?: string;
  synthetic?: boolean;
  job: string;
  ref: string;
  saved_at: number;
};
type Row = {
  device: string;
  check: string;
  status: string;
  artifact: string;
  job: string;
  ref: string;
  row_ref: string;
  position: number;
};
type Options = {
  planning?: boolean;
  auto_save?: boolean;
  scope_title?: string;
  models: Model[];
  results: Source[];
  templates: Record<string, string>;
  health_questions?: Record<string, string[]>;
  synthetic_questions?: Record<string, string[]>;
  reason?: string;
  truncated: boolean;
};
type SettingsLinks = {
  collect: (draft: CollectionDraft) => void;
  saved: () => void;
  providers?: () => void;
  grants?: () => void;
};
type Settings = {
  links?: SettingsLinks;
  project: string;
  scope: string;
  api: API;
  health?: Options;
  manual?: Options;
};
type Seed = {
  ref?: string;
  comparisonJob?: string;
  comparisonFabric?: string;
  generation?: string;
  fabric?: string;
  id: string;
  position: number;
  artifact: string;
  status: string;
};

export const responseGuidance: Record<string, string> = {
  ...transportGuidance,
  AI_OUTPUT_LIMIT:
    "最大出力に達し、回答を最後まで生成できませんでした。今回の出力上限と Thinking を確認してください。時間の延長だけでは出力枠は増えません。",
  AI_INVALID_JSON:
    "回答を JSON として読み取れません。モデルの JSON 出力対応を確認してください。",
  AI_INVALID_SCHEMA:
    "回答の必須項目や型、長さが合いません。JSON Schema 対応を確認してください。",
  AI_INVALID_CITATION:
    "回答の引用に対象外の ID または重複があり、回答を表示できません。再試行する場合は、質問を 1 つの検査に絞るか、別のモデルを選んでください。",
  AI_INVALID_RESPONSE:
    "推論先の応答形式が一致しません。API 方式と Tool Calling 対応を確認してください。",
};
export type ResponseInfo = {
  step: number;
  finish_reason?: string | null;
  reasoning_tokens?: number;
};
export function responseSummary(r: ResponseInfo) {
  if (!("finish_reason" in r)) return "";
  return (
    "終了理由 " +
    (r.finish_reason ?? "不明") +
    (r.reasoning_tokens === undefined
      ? " ・ 推論量不明"
      : " ・ 出力のうち推論 " + r.reasoning_tokens + " tokens")
  );
}
export const goals = {
  free: "自由に質問",
  help: "alred の使い方",
  improve: "設定を改善",
  inspect: "保存時点の状態を確認",
  investigate: "異常を調査",
  compare: "前後を比較",
};
type Purpose = keyof typeof goals;
const examples = {
  free: "対象ホストを絞るには？",
  help: "踏み台経由で収集するには？",
  improve: "description の確認を改善したい",
};
const nonce = () => crypto.randomUUID();
const address = (p: string) => `projects/` + encodeURIComponent(p) + "/ai/";
function useChat(
  project: string,
  scope: string,
  api: API,
  user: string,
  page: string,
  serial?: number,
) {
  const [data, set] = useState<{
    key: string;
    serial?: number;
    manual?: Options;
    health?: Options;
  }>();
  const key = JSON.stringify([project, scope, user, page]);
  useEffect(() => {
    let live = true;
    if (project && user) {
      const path = address(project) + "options";
      const m = api(path);
      Promise.all([
        m,
        scope === project
          ? m
          : api(path + "?scope_id=" + encodeURIComponent(scope)),
      ])
        .then(([a, b]) => {
          if (live)
            set({
              key,
              serial,
              manual: a.enabled ? a : undefined,
              health: b.enabled ? b : undefined,
            });
        })
        .catch(() => {
          if (live) set(undefined);
        });
    }
    return () => {
      live = false;
    };
  }, [key, serial]);
  return data?.key === key && (data.manual || data.health)
    ? { project, scope, api, ...data }
    : null;
}

type Mode =
  | ChatbotDisplayMode.embedded
  | ChatbotDisplayMode.docked
  | ChatbotDisplayMode.fullscreen;
const { embedded, docked, fullscreen } = ChatbotDisplayMode;
type PriorTurn = {
  comparison?: string;
  id: string;
  saved: boolean;
  question: string;
  answer?: InvestigationAnswer & { facts?: Fact[]; citations?: string[] };
};
const focusNames: Record<string, string> = {
  errors: "インターフェースエラー",
  utilization: "インターフェース帯域使用率",
  ospf: "OSPF 隣接",
  bgp: "BGP ピア",
  ntp: "NTP 同期",
  lldp: "LLDP・description",
  vpc: "vPC・ポートチャネル",
  environment: "環境センサー",
  evpn: "EVPN・NVE",
};
function guessFocus(question: string) {
  const q = question.normalize("NFKC").replace(/\s/g, "");
  const found = [
    /(?:インター?フェー?ス|ポート|interface|IF).{0,10}(?:エラー|障害カウンター)|CRC|FCS/i.test(
      q,
    ) && "errors",
    /帯域|使用率.*ポート|(?:インター?フェー?ス|ポート|IF).*使用率|interface_utilization/i.test(
      q,
    ) && "utilization",
    /OSPF/i.test(q) && "ospf",
    /EVPN|NVE/i.test(q) ? "evpn" : /BGP/i.test(q) && "bgp",
    (/LLDP/i.test(q) || descriptionTopic.test(q)) && "lldp",
    /vPC|port-channel|ポートチャネル/i.test(q) && "vpc",
    /電源|温度|環境センサー|ファン/i.test(q) && "environment",
    /NTP/i.test(q) && "ntp",
  ].filter(Boolean);
  return found.length === 1 ? found[0] || "" : "";
}
export type Draft = {
  agent?: boolean;
  proposal?: AgentPlan;
  related_ref?: string;
  related_devices?: string[];
  materials?: string[];
  evidence_devices?: string[];
  evidence_commands?: string[];
  evidence_page?: number;
  scoped?: boolean;
  focus?: string;
  continueInvestigation?: boolean;
  parent_turn?: string;
  retry?: string;
  continuation?: {
    retry?: string;
    path: string;
    revision: number;
    expires: string;
    previous: string;
    count: number;
  };
  live?: {
    turn: string;
    path: string;
    revision: number;
    expires: string;
    elapsed: number;
    timeout: number;
    previous?: string;
    saved?: boolean;
    status_only: boolean;
    count: number | null;
    aggregated: boolean;
  };
  survey?: boolean;
  health_level?: number | null;
  health_fields?: string[];
  model: string;
  purpose: Purpose;
  refs: string[];
  devices: string[];
  question: string;
  seed?: Seed;
  project: string;
  scope: string;
};
type Panel = {
  findingsQuery?: string;
  draft?: Draft;
  key: string;
  mode: Mode;
  seed?: Seed;
  origin: HTMLElement | null;
  serial: number;
};
export const ChatContext = React.createContext<{
  active: boolean;
  ask: (seed: Seed, origin: HTMLElement) => void;
} | null>(null);

function useMinWidth(rem: number) {
  const query = `(min-width: ${rem}rem)`;
  const [matches, set] = useState(() => matchMedia(query).matches);
  useEffect(() => {
    const m = matchMedia(query);
    const update = () => set(m.matches);
    m.addEventListener("change", update);
    update();
    return () => m.removeEventListener("change", update);
  }, [query]);
  return matches;
}

// Keep exactly one keyed conversation mounted across presentation changes.
// A new scope, page or login must never inherit the old projection.
export function useChatPanel(
  project: string,
  scope: string,
  api: API,
  user: string,
  page: string,
  links: SettingsLinks,
) {
  const [panel, setPanel] = useState<Panel>();
  const serial = useRef(0);
  const key = JSON.stringify([project, scope, user, page]);
  const active = panel?.key === key ? panel : undefined;
  const ctx = useChat(project, scope, api, user, page, active?.serial);
  const fitsDock = useMinWidth(72);
  // Allow enough space for a checklist table next to the 16rem navigation.
  const fitsMenu = useMinWidth(96);
  const mode = active?.mode === docked && !fitsDock ? fullscreen : active?.mode;
  const open = (next: Mode, origin: HTMLElement | null, seed?: Seed) => {
    if (!ctx) return;
    if (active) setPanel({ ...active, mode: next });
    else setPanel({ key, mode: next, origin, seed, serial: ++serial.current });
  };
  useEffect(() => {
    setPanel(undefined);
  }, [key]);
  function close() {
    setPanel(undefined);
    const target = active?.origin;
    requestAnimationFrame(() => {
      if (target?.isConnected && sameOrigin(target)) target.focus();
      if (!target || document.activeElement !== target)
        document.querySelector<HTMLElement>("main.content")?.focus();
    });
  }
  const show = !!(active && ctx && mode && ctx.serial === active.serial);
  // A row element can be recycled when a table is filtered or paged.
  const sameOrigin = (target: HTMLElement) =>
    !active?.seed || target.dataset.aiRow === rowIdentity(active.seed);
  React.useLayoutEffect(() => {
    if (!show) return;
    const origin = active?.origin;
    if (
      mode === docked &&
      active?.seed &&
      origin?.isConnected &&
      sameOrigin(origin)
    ) {
      origin.scrollIntoView({ block: "center", inline: "nearest" });
    }
    if (mode !== fullscreen) return;
    const background = document.querySelectorAll<HTMLElement>(
      "#root > .app-masthead,#root > footer,#main-navigation,main.content",
    );
    const changed = Array.from(background).filter((el) => !el.inert);
    changed.forEach((el) => {
      el.inert = true;
    });
    return () =>
      changed.forEach((el) => {
        el.inert = false;
      });
  }, [show, mode, active?.serial]);
  const embeddedOpen = show && mode === embedded;
  return {
    available: !!ctx,
    embeddedOpen,
    resume: (draft: Draft) => {
      if (!ctx || draft.project !== project || draft.scope !== scope)
        throw Error("元の Project と操作範囲を選択してください。");
      setPanel({
        key,
        mode: embedded,
        origin: document.activeElement as HTMLElement,
        seed: draft.seed,
        draft,
        serial: ++serial.current,
      });
    },
    hideMenu: show && mode === docked && !fitsMenu,
    page: () => open(embedded, document.activeElement as HTMLElement),
    hide: () => setPanel(undefined),
    rows: ctx?.health
      ? {
          active: show,
          ask: (seed: Seed, el: HTMLElement) => open(docked, el, seed),
        }
      : null,
    toggle: ctx && (
      <Button
        variant="plain"
        aria-label="AI Chat"
        aria-expanded={show}
        aria-controls={show ? "ai-panel" : undefined}
        className="ai-toggle"
        icon={<RhUiAiChatIcon />}
        onClick={(e) => open(docked, e.currentTarget as HTMLElement)}
      >
        AI Chat
      </Button>
    ),
    view: show && active && ctx && mode && (
      <AiChat
        key={active.serial}
        ctx={{ ...ctx, links }}
        mode={mode}
        seed={active.seed}
        findingsQuery={active.findingsQuery}
        switchFinding={(findingsQuery, seed) =>
          setPanel({
            ...active,
            findingsQuery,
            seed,
            draft: undefined,
            serial: ++serial.current,
          })
        }
        draft={active.draft}
        change={(m) => setPanel({ ...active, mode: m })}
        fitsDock={fitsDock}
        canReturnToRow={() =>
          !!active.origin?.isConnected && sameOrigin(active.origin)
        }
        back={close}
      />
    ),
  };
}

const statusColor = (status: string) =>
  status === "PASS"
    ? "green"
    : status === "WARN"
      ? "orange"
      : status === "FAIL"
        ? "red"
        : "grey";
const rowIdentity = (s: Seed) =>
  JSON.stringify([s.id, s.artifact, s.position, s.status]);
export function AskRow(seed: Seed) {
  const ctx = useContext(ChatContext);
  if (!ctx) return null;
  return (
    <Button
      variant="link"
      className="ai-ask-row"
      data-ai-row={rowIdentity(seed)}
      isInline
      isDisabled={ctx.active}
      title={
        ctx.active
          ? "別の行を質問するには AI Chat を閉じてください。"
          : undefined
      }
      onClick={(e) => ctx.ask(seed, e.currentTarget as HTMLElement)}
    >
      この結果を質問
    </Button>
  );
}
function Select({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: string;
  options: [string, string][];
  onChange: (v: string) => void;
}) {
  return (
    <label>
      {label}
      <FormSelect
        aria-label={label}
        value={value}
        onChange={(_, v) => onChange(v)}
      >
        <FormSelectOption value="" label="選択してください" />
        {options.map(([v, t]) => (
          <FormSelectOption key={v} value={v} label={t} />
        ))}
      </FormSelect>
    </label>
  );
}

function SupplementOptions({
  choices,
  source,
  other,
  relatedRef,
  relatedIds,
  compareNames,
  additional,
  materials,
  onChange,
}: {
  choices: [string, string][];
  source: string;
  other: ReturnType<typeof useCatalog>;
  relatedRef: string;
  relatedIds: string[];
  compareNames: string[];
  additional: string[];
  materials: string[];
  onChange: (ref: string, ids: string[]) => void;
}) {
  return (
    <details open={!!relatedRef}>
      <summary>
        別の Fabric・保存結果から資料を追加（
        {relatedIds.length} 台）
      </summary>
      <Select
        label="補足する保存結果"
        options={choices.filter(([id]) => id !== source)}
        value={relatedRef}
        onChange={(v) => onChange(v, [])}
      />
      {relatedRef &&
        (!other ? (
          <p role="status">対象を確認中です。</p>
        ) : other.error ? (
          <Alert isInline variant="warning" title={other.error}>
            <Button variant="link" isInline onClick={other.retry}>
              補足資料を再読み込み
            </Button>
          </Alert>
        ) : (
          <>
            <p>
              保存日時や機器名が同じでも、接続関係は未確認です。下の資料の種類を両方の保存結果に適用します。
            </p>
            {compareNames.length > 0 && (
              <Button
                variant="link"
                onClick={() =>
                  onChange(
                    relatedRef,
                    other.devices
                      .filter((d) => compareNames.includes(d.name))
                      .map((d) => d.id),
                  )
                }
              >
                今回と同じ名前の機器を選択
              </Button>
            )}
            <div className="ai-evidence-list">
              {other.devices.map((d) => (
                <label key={d.id}>
                  <input
                    type="checkbox"
                    checked={relatedIds.includes(d.id)}
                    disabled={
                      !relatedIds.includes(d.id) &&
                      relatedIds.length + additional.length >= 128
                    }
                    onChange={(e) =>
                      onChange(
                        relatedRef,
                        toggleMaterial(relatedIds, d.id, e.target.checked),
                      )
                    }
                  />
                  {d.name}（参照 {d.commands.length} 件）
                </label>
              ))}
            </div>
          </>
        ))}
      {relatedIds.length > 0 && !materials.some(expanded) && (
        <p>送信する資料の種類を選択してください。</p>
      )}
    </details>
  );
}

function Manual({ doc }: { doc: any }) {
  return (
    <blockquote>
      <strong>
        alred {doc.version} ・ {doc.heading}
      </strong>
      <p>{doc.text}</p>
      <small>{doc.source}</small>
    </blockquote>
  );
}

const diagnosticLabels: Record<string, string> = {
  counters: "ポート別カウンター",
  past: "過去の同一検査",
  show: "show interface",
  logging: "show logging",
  config: "show running-config",
  port_config: "show running-config",
  neighbor: "LLDP 観測先",
  previous: "前の質問と回答",
};

function diagnosticText(value: unknown): string {
  if (Array.isArray(value)) {
    return (
      value
        .map((row) => (Array.isArray(row) ? row.join(" ・ ") : String(row)))
        .join("\n") || "記録なし"
    );
  }
  if (value && typeof value === "object") {
    return Object.entries(value)
      .map(
        ([key, v]) =>
          key + (Array.isArray(v) ? "\n" : "　") + diagnosticText(v),
      )
      .join("\n");
  }
  return typeof value === "boolean" ? (value ? "あり" : "なし") : String(value);
}

function DiagnosticPreview({
  data,
  requested,
}: {
  data: Record<string, unknown>;
  requested: string[];
}) {
  const absent = requested
    .filter((k) => !expanded(k))
    .map((k) => diagnosticLabels[k])
    .filter(
      (name) =>
        !(
          name === "ポート別カウンター" &&
          Object.keys(data["秘密値除去版"] ?? {}).some((k) => k.includes(name))
        ) &&
        !Object.keys(data).some(
          (key) => key === name || key.startsWith(name + " "),
        ),
    );
  return (
    <>
      {absent.length > 0 && (
        <strong>送信できる記録なし　{absent.join(" ・ ")}</strong>
      )}
      {Object.entries(data).map(([name, value]) => (
        <div key={name}>
          <strong>{name}</strong>
          {data["調査許可範囲"] &&
          name === "秘密値除去版" &&
          value &&
          typeof value === "object" ? (
            <div className="ai-evidence-list" aria-label="許可する資料の内訳">
              {Object.entries(value).map(([title, lines]) => (
                <details key={title}>
                  <summary>
                    {title}（{Array.isArray(lines) ? lines.length : 0} 行）
                  </summary>
                  <pre tabIndex={0}>{diagnosticText(lines)}</pre>
                </details>
              ))}
            </div>
          ) : (
            <pre tabIndex={0}>{diagnosticText(value)}</pre>
          )}
        </div>
      ))}
    </>
  );
}

type Fact = Pick<Row, "row_ref" | "device" | "status" | "check"> & {
  series: number;
  category?: string;
  interface?: string;
  observed_at?: string | null;
  freshness?: "old" | "recent" | "unknown";
  reason?: string;
  values?: Record<string, string | number>;
  peer_addresses?: string[];
};

function Observation({ row }: { row: Fact }) {
  if (
    !row.observed_at ||
    (row.freshness !== "old" && row.freshness !== "recent")
  )
    return <>観測時刻不明</>;
  return (
    <>
      <time dateTime={row.observed_at}>
        {row.observed_at.replace("T", " ").replace("+00:00", "\u00a0UTC")}
      </time>
      <small>
        結果参照時に {row.freshness === "old" ? "24 時間以上前" : "24 時間未満"}
      </small>
    </>
  );
}

export function SavedFacts({
  rows,
  citations = [],
}: {
  rows: Fact[];
  citations?: string[];
}) {
  const [onlyCited, filterCited] = useState(false);
  // Citation order belongs to this reply. Never infer it from prose or row order.
  const numbers = new Map(citations.map((id, i) => [id, i + 1]));
  const cited = rows.filter((row) => numbers.has(row.row_ref));
  const canFilter = cited.length > 0 && cited.length < rows.length;
  return (
    <div className="ai-saved-facts">
      <div className="ai-facts-heading">
        <strong>保存時の事実（alred 内で照合）</strong>
        {canFilter && (
          <label>
            <input
              type="checkbox"
              checked={onlyCited}
              onChange={(e) => filterCited(e.target.checked)}
            />
            引用行だけ表示（{cited.length} / {rows.length} 行）
          </label>
        )}
      </div>
      <small>
        根拠番号は AI が引用した判定を示します。元の点検結果には、AI
        に送信していない項目も含まれる場合があります。
      </small>
      <Facts rows={canFilter && onlyCited ? cited : rows} numbers={numbers} />
    </div>
  );
}

export function Facts({
  rows,
  numbers,
}: {
  rows: Fact[];
  numbers?: Map<string, number>;
}) {
  const units: Record<string, string> = {
    percent: "実測",
    warn_percent: "警告閾値",
    fail_percent: "異常閾値",
    direction: "方向",
    seconds: "測定秒数",
    mbps: "Mbps",
    peers: "ピア数",
    not_established: "未確立",
  };
  return (
    <div
      className="ai-health-table"
      role="region"
      aria-label={numbers ? "保存判定と観測時刻" : "判定と測定値"}
      tabIndex={0}
    >
      <table>
        <thead>
          <tr>
            <th>{numbers ? "根拠・結果" : "結果"}</th>
            <th>機器</th>
            <th>検査</th>
            <th>判定</th>
            {numbers && <th>観測時刻</th>}
            <th>確認できる内容</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.row_ref}>
              <td>
                {numbers?.has(r.row_ref) && (
                  <strong>根拠 {numbers.get(r.row_ref)}</strong>
                )}
                {numbers ? `結果 ${r.series}` : r.series}
              </td>
              <td>{r.device}</td>
              <td>
                {r.category && (
                  <strong>
                    {r.category}
                    <br />
                  </strong>
                )}
                {r.check}
              </td>
              <td>
                <Label color={statusColor(r.status)}>{r.status}</Label>
              </td>
              {numbers && (
                <td>
                  <Observation row={r} />
                </td>
              )}
              <td>
                {[
                  r.interface,
                  !numbers &&
                    r.freshness &&
                    (r.observed_at
                      ? `観測 ${r.observed_at.replace("T", " ").replace("+00:00", " UTC")}（結果参照時に ${r.freshness === "old" ? "24 時間以上前" : "24 時間未満"}）`
                      : "観測時刻不明"),
                  r.reason,
                  ...Object.entries(r.values ?? {}).map(
                    ([k, x]) =>
                      (units[k] ?? k) +
                      " " +
                      (x === "input"
                        ? "入力"
                        : x === "output"
                          ? "出力"
                          : String(x) + (k.endsWith("percent") ? " %" : "")),
                  ),
                  r.peer_addresses?.join("、"),
                ]
                  .filter(Boolean)
                  .join(" ・ ") || "詳細なし"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function AiChat({
  ctx,
  seed,
  findingsQuery,
  switchFinding,
  draft,
  back,
  canReturnToRow,
  mode,
  change,
  fitsDock,
}: {
  ctx: Settings;
  seed?: Seed;
  findingsQuery?: string;
  switchFinding: (text: string, seed?: Seed) => void;
  draft?: Draft;
  back: () => void;
  canReturnToRow: () => boolean;
  mode: Mode;
  change: (mode: Mode) => void;
  fitsDock: boolean;
}) {
  const { project, scope, api, manual, health } = ctx;
  const base = address(project);
  const [purpose, setPurpose] = useState<Purpose>(
    draft?.purpose ||
      (seed
        ? ["PASS", "NOT_APPLICABLE"].includes(seed.status)
          ? "inspect"
          : "investigate"
        : health?.planning && health.models.some((m) => m.survey)
          ? "free"
          : ((Object.keys(goals) as Purpose[]).find((k) =>
              (k in examples ? manual : health)?.models.some(
                (m) => m.purposes.includes(k) && (!(k in examples) || m.manual),
              ),
            ) ?? (manual ? "free" : "inspect"))),
  );
  const isManual = purpose in examples;
  const opts = isManual ? manual : health;
  const models = (opts?.models || []).filter(
    (m) => m.purposes.includes(purpose) && (!isManual || m.manual),
  );
  const [model, setModel] = useState(draft?.model || "");
  const selectedModel = models.find((m) => m.id === model);
  const maximumLevel = isManual ? 0 : (selectedModel?.health_level ?? 0);
  const [chosenLevel, setLevel] = useState<number | "legacy" | undefined>(
    draft?.health_level ??
      (draft && selectedModel?.legacy_health ? "legacy" : undefined),
  );
  const legacy =
    !isManual &&
    selectedModel?.legacy_health &&
    (!maximumLevel || chosenLevel === "legacy");
  const level = legacy
    ? 0
    : Math.min(maximumLevel, typeof chosenLevel === "number" ? chosenLevel : 2);
  const columns: Record<string, string> = {
    category: "検査分類・理由",
    values: "測定値・閾値・ピア数",
    interface: "インターフェース",
    names: "実名と検査 ID",
    peers: "未確立のピア IP",
  };
  const [omitted, omit] = useState<string[]>(() =>
    draft?.health_level
      ? Object.keys(columns).filter((k) => !draft.health_fields?.includes(k))
      : [],
  );
  const fields = Object.keys(columns).filter(
    (k) =>
      level >= 2 &&
      !omitted.includes(k) &&
      (!["names", "peers"].includes(k) ||
        (level >= 3 && !omitted.includes("names"))),
  );
  const [earlier, setEarlier] = useState<PriorTurn[]>(() =>
    draft?.continueInvestigation && draft.parent_turn
      ? [{ id: draft.parent_turn, saved: true, question: draft.question }]
      : [],
  );
  const parent = earlier.at(-1)?.comparison ? undefined : earlier.at(-1);
  const customFollowup = !!(
    parent &&
    level &&
    selectedModel?.free &&
    selectedModel.deployment === "local"
  );
  const groupAvailable = !!(
    !seed &&
    purpose === "investigate" &&
    selectedModel?.sanitized_evidence
  );
  const groupMode = groupAvailable && level === 4 && fields.includes("names");
  const groupFree =
    groupMode && selectedModel?.free && selectedModel.deployment === "local";
  const current =
    isManual && selectedModel?.manual
      ? { ...selectedModel, free: true }
      : selectedModel && !isManual
        ? {
            ...selectedModel,
            free: !!legacy || customFollowup || !!groupFree,
          }
        : selectedModel;
  const realData = !!(level || current?.free);
  const [source, setSource] = useState(
    draft?.refs[0] ||
      seed?.ref ||
      health?.results.find(
        (r) => r.job === seed?.id && r.fabric === seed?.fabric,
      )?.ref ||
      "",
  );
  const [second, setSecond] = useState(draft?.refs[1] || "");
  const [devices, setDevices] = useState<string[]>([]);
  const [rowsRevision, reloadRows] = useState(0);
  const [chosen, setChosen] = useState<string[]>([]);
  const [row, setRow] = useState<Row>();
  const [question, setQuestion] = useState(
    draft?.continueInvestigation
      ? seed && ["FAIL", "WARN"].includes(seed.status)
        ? health?.templates.next_checks || ""
        : ""
      : draft?.question || "",
  );
  const [nextText, setNextText] = useState("");
  const [focusMode, setFocusMode] = useState(draft?.focus || "auto");
  const [lastFocus, setLastFocus] = useState(draft?.focus || "");
  const focus =
    seed || isManual
      ? ""
      : focusMode === "auto"
        ? guessFocus(question) || (parent ? lastFocus : "")
        : focusMode === "all"
          ? ""
          : focusMode;
  const restore = useRef(draft);
  const [saved, setSaved] = useState("");
  const [temporary, makeTemporary] = useState(draft?.live?.saved === false);
  const [retry, retryOf] = useState(draft?.retry);
  const [choice, setChoice] = useState<Choice>({});
  const [requested, requestTime] = useState(0);
  const [preview, setPreview] = useState<any>();
  const [sentTopic, setSentTopic] = useState("");
  const [result, setResult] = useState<any>();
  const [evidence, setEvidence] = useState<any>();
  const liveTurn = draft?.survey ? undefined : draft?.live;
  const [turn, setTurn] = useState(liveTurn?.turn || "");
  const [wait, setWait] = useState({
    started: performance.now() - (liveTurn?.elapsed || 0) * 1000,
    timeout: liveTurn?.timeout || 0,
  });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const [stopped, setStopped] = useState(false);
  const [rechecking, setRechecking] = useState(false);
  const [statusError, setStatusError] = useState("");
  const [statusRevision, retryStatus] = useState(0);
  const [terminal, setTerminal] = useState(false);
  const generation = useRef(0);
  const conversation = useRef<{ path: string; revision: number } | undefined>(
    liveTurn && { ...liveTurn },
  );
  const citation = useRef<HTMLButtonElement | null>(null);
  function closeConversation() {
    const c = conversation.current;
    conversation.current = undefined;
    if (c)
      void api(c.path + "close", {}, undefined, c.revision).catch(() => {
        /* expiry is enforced on the server */
      });
  }
  useEffect(
    () => () => {
      generation.current++;
      if (conversation.current?.revision === 1) closeConversation();
    },
    [],
  );
  const canInvestigate = seed && ["FAIL", "WARN"].includes(seed.status);
  const [investigation, setInvestigation] = useState(
    () =>
      (draft?.continueInvestigation && canInvestigate && "next_checks") ||
      (canInvestigate &&
        ["causes", "next_checks"].find(
          (k) => draft?.question && health?.templates[k] === draft.question,
        )) ||
      (seed?.generation || seed?.ref ? "causes" : ""),
  );
  const [manualKeys, setMaterials] = useState<string[]>(draft?.materials ?? []);
  const [manualEvidence, setManualEvidence] = useState(!!draft?.materials);
  const [showCommands, setCommands] = useState<string[]>(
    draft?.evidence_commands ?? [],
  );
  const [additional, setAdditional] = useState<string[]>(
    draft?.evidence_devices ?? [],
  );
  const [evidencePage, setEvidencePage] = useState(draft?.evidence_page ?? 1);
  const [sentParts, setSentParts] = useState(0);
  const [lastSelection, remember] = useState<{
    keys: string[];
    devices: string[];
    page: number;
  }>();
  const catalog = useCatalog(
    groupMode && source
      ? base +
          "rows?refresh_results=true&" +
          new URLSearchParams({
            scope_id: scope,
            ref: source,
            evidence_model: model,
          })
      : "",
    api,
  );
  const [relatedRef, setRelatedRef] = useState(draft?.related_ref ?? "");
  const [relatedIds, setRelatedIds] = useState<string[]>(
    draft?.related_devices ?? [],
  );
  const other = useCatalog(
    groupMode && relatedRef && source && relatedRef !== source
      ? base +
          "rows?refresh_results=true&" +
          new URLSearchParams({
            scope_id: scope,
            ref: relatedRef,
            evidence_model: model,
          })
      : "",
    api,
  );
  const supplements = (other?.devices ?? []).filter((d) =>
    relatedIds.includes(d.id),
  );
  const candidates = catalog?.devices ?? [];
  const [proposal, propose] = useState<AgentPlan>();
  const [guided, setGuided] = useState(false);
  useEffect(() => setGuided(false), [model, purpose, source]);
  const [autoPlan, enablePlan] = useState(true);
  const fabrics =
    health?.results.flatMap((r) =>
      [r.fabric, r.fabric_name].filter((v): v is string => !!v),
    ) ?? [];
  const words = new Set(
    question
      .normalize("NFKC")
      .toLowerCase()
      .match(/[a-z0-9_.-]+/g) ?? [],
  );
  const matchingFabrics = groupFree
    ? (health?.results ?? []).filter((r) =>
        [r.fabric, r.fabric_name].some((f) => f && words.has(f.toLowerCase())),
      )
    : [];
  const wrongFabric =
    matchingFabrics.length > 0 &&
    !matchingFabrics.some((r) => r.ref === source);
  const match =
    groupMode && current?.free
      ? namedTargets(question, candidates, [
          ...fabrics,
          ...supplements.map((d) => d.name),
        ])
      : [];
  const scoped = guided && groupMode && health?.planning;
  const eligible = (d: (typeof candidates)[number]) =>
    scoped
      ? !focus || d.checks.includes(focus)
      : d.issues.includes(focus || "all");
  const origins =
    groupMode && !chosen.length
      ? match.filter((id) =>
          candidates.some((d) => d.device === id && eligible(d)),
        )
      : chosen;
  const plan = planEvidence(
    question,
    focus,
    candidates,
    origins,
    additional,
    supplements,
  );
  const [comparisonNote, setComparisonNote] = useState("");
  const compareRequested =
    proposal?.remediation ||
    proposal?.additional?.includes("compare") ||
    /正常時|正常だった|過去|以前|比較|差分|変更前|切り戻し|修正案|復元|前回|baseline|compare/i.test(
      question,
    );
  useEffect(
    () => setComparisonNote(""),
    [source, model, focus, guided, chosen],
  );

  function findComparison(picked: typeof candidates) {
    if (!scoped || relatedRef || !picked.length) return;
    const selected = visibleResults.find((r) => r.ref === source);
    // Saving and completion can occur in different orders. The server
    // checks the actual completion times and stable device identities.
    const refs = visibleResults
      .filter(
        (r) =>
          r.ref !== source &&
          r.job !== selected?.job &&
          (!selected?.fabric || !r.fabric || r.fabric === selected.fabric),
      )
      .sort((a, b) =>
        selected
          ? Number(a.saved_at > selected.saved_at) -
            Number(b.saved_at > selected.saved_at)
          : 0,
      )
      .slice(0, 5)
      .map((r) => r.ref);
    const peers = picked.filter((d) => !origins.includes(d.device));
    if (!refs.length || picked.length + peers.length > 128) {
      setComparisonNote(
        "比較元がないか、機器数が上限を超えています。手動で範囲を確認してください。",
      );
      return;
    }
    const ticket = generation.current;
    void perform(async () => {
      setComparisonNote("以前の PASS を確認しています。");
      try {
        const candidate = await api(base + "comparison-candidate", {
          scope_id: scope,
          ref: source,
          model_id: model,
          focus: focus || undefined,
          devices: picked.map((d) => d.id),
          candidates: refs,
        });
        if (ticket !== generation.current) return;
        if (!candidate.ref) {
          setComparisonNote(
            "対象と検査が一致する以前の PASS を 1 件に絞れませんでした。手動でも比較元を選べます。",
          );
          return;
        }
        setRelatedRef(candidate.ref);
        setRelatedIds(candidate.devices);
        setEvidencePage(1);
        setConsent(false);
        setComparisonNote(
          "以前の PASS を比較候補に選びました。正常時の資料かどうか、対象と日時を確認してください。",
        );
      } catch {
        if (ticket === generation.current)
          setComparisonNote(
            "比較候補を取得できませんでした。保存結果と閲覧権限を確認して再度お試しください。",
          );
      }
    });
  }
  function applyMaterials(p: Pick<AgentPlan, "materials">, automatic = false) {
    const peerNames =
      automatic && focus === "ospf"
        ? new Set(plan.origins.flatMap((d) => d.ospf_peers ?? d.peers))
        : plan.peers;
    const includePeers =
      p.materials.includes("peers") ||
      (automatic && /対向|両端|接続先|相手機器/.test(question));
    const peers = candidates.filter(
      (d) =>
        !origins.includes(d.device) &&
        ((includePeers && peerNames.has(d.name)) || match.includes(d.device)),
    );
    const extra = Array.from(
      new Set([...additional, ...peers.map((d) => d.id)]),
    );
    const available = planEvidence(
      question,
      focus,
      candidates,
      origins,
      extra,
      supplements,
    );
    const keys = new Set<string>();
    const commands = new Set<string>();
    const showFamilies: Partial<
      Record<AgentPlan["materials"][number], RegExp>
    > = {
      counters: /interface counters/,
      interface: /^show (?:ip )?interface/,
      peers: /lldp/,
      lldp: /lldp/,
      ntp: /ntp/,
      vpc: /vpc|port-channel/,
      ospf: /ospf|bfd|lldp/,
      bgp: /bgp/,
      environment: /environment|inventory/,
      evpn: /evpn|nve/,
    };
    for (const k of p.materials) {
      if (k === "logging" && available.all.includes("show logging"))
        keys.add("sanitized_logging");
      if (k === "config" && available.all.includes("show running-config"))
        keys.add("related_config");
      const family = showFamilies[k];
      if (family)
        for (const command of available.show)
          if (family.test(command)) commands.add(command);
    }
    if (automatic) {
      if (
        available.keys.includes("related_config") &&
        (proposal?.remediation || /設定|config|修正案|切り戻し/i.test(question))
      )
        keys.add("related_config");
      for (const cmd of available.commands) commands.add(cmd);
      if (!focus && !proposal?.materials.length)
        for (const cmd of available.show) commands.add(cmd);
      if (
        !focus &&
        available.all.includes("show running-config") &&
        !proposal?.materials.length
      ) {
        keys.delete("related_config");
        keys.add("sanitized_config");
      }
    }
    if (commands.size) keys.add("sanitized_show");
    if (keys.size && focus === "errors" && p.materials.includes("counters"))
      keys.add("counters");
    if (extra.length + relatedIds.length > 128) {
      setError(
        "追加機器が 128 台を超えます。調査対象を絞るか、対向機器を選択してください。",
      );
      return;
    }
    if (!keys.size) {
      setError(
        "提案に対応する保存資料の参照がありません。別の保存結果または資料を選択してください。",
      );
      return;
    }
    changeMaterials([...keys]);
    setCommands([...commands]);
    setAdditional(extra);
    setError("");
    if (automatic && compareRequested && [...keys].some(expanded))
      findComparison(available.picked);
  }
  const suggest =
    groupMode &&
    ["category", "values", "interface"].every((k) => fields.includes(k)) &&
    !manualEvidence &&
    !proposal &&
    !!source &&
    /ログ(?!イン)|show|config|カウンター|設定/i.test(question);
  const materials = suggest ? plan.keys : manualKeys;
  const commands = materials.includes("sanitized_show")
    ? suggest
      ? plan.commands
      : showCommands
    : [];
  const wrongTarget =
    groupMode &&
    match.length > 0 &&
    match.some(
      (id) =>
        !origins.includes(id) &&
        !candidates.some(
          (d) =>
            d.device === id &&
            additional.includes(d.id) &&
            materials.some(expanded),
        ),
    );
  const groupValid =
    !groupMode ||
    (!!catalog &&
      !catalog.error &&
      plan.origins.length === origins.length &&
      plan.additional.length === additional.length &&
      !wrongFabric &&
      origins.length > 0 &&
      origins.length <= 32 &&
      !wrongTarget &&
      (!relatedIds.length ||
        (materials.some(expanded) &&
          supplements.length === relatedIds.length &&
          relatedRef !== source)) &&
      additional.length + relatedIds.length <= 128 &&
      (!materials.length ||
        (plan.origins.every(eligible) &&
          (!materials.includes("sanitized_show") || !!commands.length))));
  function changeMaterials(keys: string[]) {
    setManualEvidence(true);
    setMaterials(keys);
    setEvidencePage(1);
    if (!keys.some(expanded)) {
      setComparisonNote("");
      setAdditional([]);
      setRelatedIds([]);
      setRelatedRef("");
    }
    setConsent(false);
  }
  const [consent, setConsent] = useState(false);
  const [previousTurn, setPreviousTurn] = useState("");
  const [priorCheck, setPriorCheck] = useState<"waiting" | "blocked">();
  const [priorRevision, retryPrior] = useState(0);
  useEffect(() => {
    if (!earlier.length) {
      setPriorCheck(undefined);
      return;
    }
    let live = true;
    let checking = false;
    let retry: number;
    const verify = async (index: number, attempts: number) => {
      try {
        // Display only previously authorized answers. Never pass DOM text as context.
        for (; index < earlier.length; index++) {
          const p = earlier[index];
          const reply = await api(
            (p.saved ? "ai/conversations/" : "ai/turns/") + p.id,
          );
          if (!live) return;
          attempts = 0;
          if (!p.answer && p.saved && reply.answer)
            setEarlier((rows) =>
              rows.map((x) =>
                x.id === p.id
                  ? {
                      ...x,
                      question: reply.question,
                      answer: {
                        ...reply.answer,
                        sent_facts: reply.sent_facts,
                        facts: reply.facts,
                      },
                    }
                  : x,
              ),
            );
        }
        checking = false;
        setPriorCheck(undefined);
      } catch (e) {
        if (!live) return;
        if (statusDelay(e, 0)) {
          const delay = statusDelay(e, attempts);
          setPriorCheck(delay ? "waiting" : "blocked");
          if (delay)
            retry = window.setTimeout(
              () => void verify(index, attempts + 1),
              delay,
            );
          return;
        }
        setEarlier([]);
        setPreviousTurn("");
        changeMaterials([]);
        setError(
          "前の回答を再確認できません。元の判定と閲覧権限を確認してください。",
        );
      }
    };
    const check = () => {
      if (document.hidden || checking) return;
      checking = true;
      void verify(0, 0);
    };
    check();
    window.addEventListener("focus", check);
    const timer = window.setInterval(check, 30000);
    return () => {
      live = false;
      window.clearTimeout(retry);
      window.clearInterval(timer);
      window.removeEventListener("focus", check);
    };
  }, [earlier, priorRevision]);
  const baseline = seed?.comparisonJob
    ? health?.results.find(
        (r) =>
          r.job === seed.comparisonJob &&
          (!r.fabric || r.fabric === seed.comparisonFabric),
      )
    : undefined;
  const canAttach = !!(
    ((canInvestigate && investigation) || groupMode) &&
    selectedModel?.diagnostics &&
    level >= 2 &&
    ["category", "interface", "values"].every((k) => fields.includes(k))
  );
  const expandedAllowed =
    canAttach &&
    level === 4 &&
    fields.includes("names") &&
    selectedModel?.sanitized_evidence;
  const useEvidence = expandedAllowed && materials.some(expanded);
  const materialsReady = canAttach && materials.length > 0;
  const [followTemplate, setFollowTemplate] = useState("next_checks");
  const intents =
    !seed && !parent && current && !current.free
      ? [
          ...(opts?.health_questions?.[purpose] ?? []),
          ...(!realData ? (opts?.synthetic_questions?.[purpose] ?? []) : []),
        ]
      : [];
  const [intent, setIntent] = useState(draft?.question ?? "");
  const selectedIntent = intents.find((id) => opts?.templates[id] === intent);
  const template =
    parent && !current?.free && !isManual && !canInvestigate
      ? followTemplate
      : seed
        ? investigation || seed.status
        : (selectedIntent ?? purpose);
  const fixed = opts?.templates?.[template] || "";
  const running = !!turn && !terminal;
  const reset = (keepSelection = false) => {
    setConsent(false);
    if (!keepSelection) {
      changeMaterials([]);
      setManualEvidence(false);
      setCommands([]);
      remember(undefined);
      setPreviousTurn("");
    }
    generation.current++;
    closeConversation();
    setPreview(undefined);
    setSentTopic("");
    setResult(undefined);
    setEvidence(undefined);
    setError("");
    setTurn("");
    setSaved("");
    setStopped(false);
    setTerminal(false);
    setStatusError("");
    setRechecking(false);
  };
  const failure = (e: any) => {
    // Leave the conversation available when acceptance is uncertain or a read fails.
    if (
      conversation.current &&
      (conversation.current.revision > 1 ||
        (preview && e?.code === "WEBUI_STORAGE_UNAVAILABLE"))
    )
      conversation.current = undefined;
    reset(groupMode);
    setError((e.code ? e.code + " ・ " : "") + e.message);
  };
  useEffect(() => setChosen([]), [source, purpose]);
  useEffect(() => {
    let live = true;
    setDevices([]);
    setRow(undefined);
    if (!source || isManual) return;
    api(
      base +
        "rows?refresh_results=true&" +
        new URLSearchParams({
          scope_id: scope,
          ref: source,
          offset: String(seed?.position || 0),
          ...(seed?.generation ? { generation: seed.generation } : {}),
        }),
    )
      .then((r) => {
        if (!live) return;
        if (seed) {
          const item = r.items[0];
          if (
            !item ||
            item.job !== seed.id ||
            item.artifact !== seed.artifact ||
            item.position !== seed.position ||
            item.status !== seed.status
          )
            throw Error(
              "判定の世代が変わりました。収集結果を再表示してください。",
            );
          setRow(item);
          if (!restore.current) setQuestion(fixed);
        }
        if (restore.current?.refs[0] === source) {
          if (!restore.current.devices.every((d) => r.devices.includes(d)))
            throw Error("対象が変わりました。元の結果を確認してください。");
          setGuided(!!restore.current.scoped);
          setChosen(restore.current.devices);
          restore.current = undefined;
        }
        setDevices(r.devices);
      })
      .catch((e) => {
        if (live) failure(e);
      });
    return () => {
      live = false;
    };
  }, [source, purpose, rowsRevision]);
  useEffect(() => {
    if (!turn) return;
    let live = true;
    let timer: number;
    let retries = 0;
    let verifying = false;
    let finished = false;
    async function poll() {
      if (!live || verifying) return;
      verifying = true;
      window.clearTimeout(timer);
      try {
        const response = await api("ai/turns/" + turn);
        if (!live) return;
        retries = 0;
        setRechecking(false);
        finished = !["received", "running", "cancelling"].includes(
          response.state,
        );
        setTerminal(finished);
        setResult(response);
        verifying = false;
        timer = window.setTimeout(
          finished ? verify : poll,
          finished ? 30000 : 1000,
        );
      } catch (e: any) {
        if (!live) return;
        if (!statusDelay(e, 0)) return failure(e);
        const delay = statusDelay(e, retries++);
        if (!delay) {
          setStatusError(e.code + " ・ " + e.message);
          setRechecking(false);
          return;
        }
        setRechecking(true);
        timer = window.setTimeout(() => {
          verifying = false;
          void poll();
        }, delay);
      }
    }
    function verify() {
      if (!finished || verifying) return;
      if (document.hidden) {
        timer = window.setTimeout(verify, 30000);
        return;
      }
      void poll();
    }
    void poll();
    window.addEventListener("focus", verify);
    return () => {
      live = false;
      window.removeEventListener("focus", verify);
      window.clearTimeout(timer);
    };
  }, [turn, statusRevision]);
  async function perform(task: () => Promise<void>) {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setError("");
    try {
      await task();
    } catch (e) {
      failure(e);
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  const review = () =>
    perform(async () => {
      closeConversation();
      const ticket = generation.current;
      setConsent(false);
      const refs = purpose === "compare" ? [source, second] : [source];
      const c = await api(base + "conversations", {
        model_id: model,
        purpose,
        request_key: nonce(),
        ...(parent
          ? { parent_turn: parent.id, saved_parent: parent.saved }
          : {}),
        ...(isManual
          ? {}
          : {
              refresh_results: true,
              scope_id: scope,
              refs,
              row_ref: row?.row_ref,
              focus: focus || undefined,
              devices: origins,
              ...(groupMode && useEvidence && health?.planning && guided
                ? { guided: true, scoped: true }
                : {}),
              ...(groupMode && useEvidence && commands.length
                ? { evidence_commands: commands }
                : {}),
              ...(materialsReady
                ? {
                    materials,
                    ...(useEvidence
                      ? {
                          evidence_devices: additional,
                          ...(groupMode && relatedIds.length
                            ? {
                                related_ref: relatedRef,
                                related_devices: relatedIds,
                              }
                            : {}),
                          evidence_page: scoped ? 1 : evidencePage,
                        }
                      : {}),
                    baseline: materials.includes("past")
                      ? baseline?.ref
                      : undefined,
                    answer_turn: materials.includes("previous")
                      ? previousTurn
                      : undefined,
                  }
                : {}),
              ...(maximumLevel && !legacy
                ? { health_level: level, health_fields: fields }
                : {}),
            }),
      });
      const path = "ai/conversations/" + c.id + "/";
      conversation.current = { path, revision: c.revision };
      if (ticket !== generation.current) {
        closeConversation();
        return;
      }
      const check = await api(path + "preview", {
        ...choice,
        ...(current?.free && !(customFollowup && question === fixed)
          ? { question }
          : { template_id: template }),
      });
      if (ticket !== generation.current) return;
      setPreview({
        ...check,
        timeout: requested
          ? Math.min(requested, check.max_timeout)
          : check.timeout,
        path,
        revision: c.revision,
        request_key: nonce(),
      });
    });
  const send = () =>
    perform(async () => {
      const started = performance.now();
      const r = await api(
        preview.path + "turns",
        {
          preview_id: preview.preview_id,
          timeout: preview.timeout,
          auto_save: !!preview.auto_save && !temporary,
          retry_of: retry,
          request_key: preview.request_key,
          cloud_confirmed:
            preview.deployment === "cloud" &&
            (isManual || !!preview.health_level),
          health_confirmed: preview.health_level ?? 0,
          guided_confirmed: !!preview.guided_steps && consent,
          scoped_confirmed:
            !!preview.evidence_slice?.investigation?.scoped && consent,
          materials_confirmed: !!preview.items?.[0]?.materials && consent,
          plaintext_confirmed: preview.http_usage === "standard",
        },
        undefined,
        preview.revision,
      );
      if (conversation.current) conversation.current.revision++;
      setSentTopic(preview.manual?.id || "");
      setLastFocus(focus);
      setSentParts(preview.evidence_slice?.pages ?? 0);
      if (groupMode) {
        setChosen(origins);
        setMaterials(materials);
        setCommands(commands);
        setManualEvidence(true);
      }
      setWait({ started, timeout: preview.timeout });
      setTurn(r.turn_id);
      retryOf(undefined);
      requestTime(0);
      setChoice({});
      window.dispatchEvent(new Event("alred-ai-change"));
      setPreview(undefined);
    });
  const stop = () =>
    perform(async () => {
      setStopped(true);
      await api("ai/turns/" + turn + "/cancel", {});
    });
  const cite = (id: string) =>
    perform(async () => {
      const ticket = generation.current;
      const e = await api("ai/evidence/" + id + "?turn_id=" + turn);
      if (ticket !== generation.current) return;
      if (e.kind === "health") {
        if (seed && row?.row_ref === e.row_ref && canReturnToRow()) {
          back();
          return;
        }
        const data = await api(
          `projects/${project}/saved-results/${e.job}/artifacts/${e.artifact}?table=true&page=${Math.floor(e.position / 100)}&scope_id=${scope}`,
        );
        const original =
          data.table.rows[data.table.row_indices.indexOf(e.position)];
        if (!original || original[3] !== e.status)
          throw Error("元の判定行を再確認してください。");
        if (ticket === generation.current)
          setEvidence({ ...e, original: original.slice(0, 4) });
      } else setEvidence(e);
    });
  const saveAction = result?.timing?.saved ? (
    <p role="status">
      {result.timing.answer_missing
        ? "質問のみ保存済み。容量不足で回答を保存できませんでした。"
        : result.state === "completed"
          ? "会話履歴に自動保存しました。"
          : "質問を会話履歴に自動保存しました。"}
    </p>
  ) : saved ? (
    <p role="status">会話履歴に保存しました。期限 {saved}</p>
  ) : (
    <Button
      variant="secondary"
      isDisabled={busy}
      onClick={() =>
        perform(async () => {
          const c = conversation.current;
          if (!c) return;
          const reply = await api(
            c.path + "save",
            { turn_id: turn },
            undefined,
            c.revision,
          );
          if (c === conversation.current) {
            setSaved(new Date(reply.expires * 1000).toLocaleString());
            window.dispatchEvent(new Event("alred-ai-change"));
          }
        })
      }
    >
      {result?.state === "completed" ? "会話を保存" : "質問を履歴に保存"}
    </Button>
  );
  const visibleResults = (health?.results || []).filter(
    (r) => !current || realData || r.synthetic,
  );
  const choices: [string, string][] = visibleResults.map((r) => [
    r.ref,
    new Date(r.saved_at * 1000).toLocaleString("ja-JP", {
      timeZoneName: "short",
    }) +
      " ・ " +
      r.job.slice(0, 10) +
      (r.fabric_name ? " ・ " + r.fabric_name : ""),
  ]);
  const incompatible =
    current &&
    !realData &&
    !isManual &&
    [source, ...(purpose === "compare" ? [second] : [])].some(
      (ref) => ref && !choices.some(([id]) => id === ref),
    );
  const [assist, setAssist] = useState<
    | undefined
    | {
        type: "survey";
        agent?: boolean;
        repeat?: boolean;
        proposal?: AgentPlan;
        text: string;
        live?: Draft["live"];
        continuation?: Draft["continuation"];
      }
    | { type: "findings"; text: string }
    | { type: "collection"; text: string }
    | { type: "config"; draft?: ReturnType<typeof configDraft> }
  >(
    !seed && findingsQuery !== undefined
      ? { type: "findings", text: findingsQuery }
      : draft?.survey
        ? {
            type: "survey",
            agent: draft.agent,
            proposal: draft.proposal,
            text: draft.question,
            live: draft.live,
            continuation: draft.continuation,
          }
        : undefined,
  );
  const routes = health?.models.filter((m) => m.survey) ?? [];
  const mayPlan =
    health?.planning &&
    purpose === "free" &&
    !earlier.length &&
    !seed &&
    !!routes.length &&
    !draft?.retry;
  // Only the user's chosen mode selects the first destination. Never infer it
  // from free text, including when the planner is unavailable.
  const planMode = !!(mayPlan && autoPlan);
  const [pending, setPending] = useState<{
    plan: AgentPlan;
    text: string;
    planner: string;
  }>();
  function inspectChecklist() {
    reset();
    setAssist({ type: "findings", text: question });
  }
  function survey() {
    reset();
    setAssist({ type: "survey", text: question });
  }
  function consult() {
    reset();
    setPending(undefined);
    setAssist({ type: "survey", agent: true, text: question });
  }
  function followPlan(p: AgentPlan, text: string, planner: string) {
    const next = p.route;
    if (next === "clarify") return;
    if (next === "collect" && (!ctx.links || p.collection === "excluded")) {
      setError("この計画または選択範囲では収集を依頼できません。");
      return;
    }
    setPending(p.additional?.length ? { plan: p, text, planner } : undefined);
    if (
      next === "investigate" &&
      parent &&
      groupMode &&
      assist?.type === "survey" &&
      assist.repeat
    ) {
      setAssist(undefined);
      propose(p);
      setQuestion(text);
      setFocusMode(p.focus);
      changeMaterials([]);
      setCommands([]);
      return;
    }
    propose(undefined);
    reset();
    setQuestion(text);
    if (next === "survey" || next === "checklist" || next === "collect") {
      setAssist({
        type:
          next === "survey"
            ? "survey"
            : next === "collect"
              ? "collection"
              : "findings",
        text,
      });
      return;
    }
    const possible =
      (next in examples ? manual : health)?.models.filter(
        (m) => m.purposes.includes(next) && (!(next in examples) || m.manual),
      ) ?? [];
    const localModels = possible.filter((m) => m.deployment === "local");
    const m = localModels.find((m) => m.id === planner) ?? localModels[0];

    setAssist(undefined);
    setIntent("");
    setPurpose(next);
    setModel(m?.id ?? "");
    setLevel(undefined);
    omit(["peers"]);
    setFocusMode(p.focus);
    setSource("");
    setSecond("");
    setChoice({});
    setChosen([]);
    setEarlier([]);
    propose(next === "investigate" ? p : { ...p, materials: [] });
    if (!m)
      setError(
        "この方針で利用できる Local モデルがありません。利用可能な調査方法と送信先を確認してください。",
      );
  }
  const confirmLabel = planMode ? "AI に調査方法を相談" : "送信内容を確認";
  function startAssist(text: string, search = false) {
    reset();
    setAssist(
      search
        ? { type: "config", draft: configDraft(text) || undefined }
        : { type: "collection", text },
    );
  }
  const overPlanLimit =
    planMode && Array.from(question.normalize("NFKC")).length > 512;
  const ready = planMode
    ? !!question.trim() && !overPlanLimit
    : current &&
      groupValid &&
      (!guided ||
        !groupMode ||
        !expandedAllowed ||
        !health?.planning ||
        useEvidence) &&
      validOutput(current.generation, choice) &&
      !incompatible &&
      (current.free ? question.trim() : fixed) &&
      (isManual ||
        (source &&
          devices.length &&
          (!seed || row) &&
          (purpose !== "compare" || (second && second !== source))));
  const panel = useRef<HTMLDivElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  const questionRef = useRef<HTMLTextAreaElement>(null);
  const reply = useRef<HTMLElement>(null);
  const checking = !!preview?.preview_id;
  const drafting = !turn && !checking;
  const messageText = !planMode && current && !current.free ? fixed : question;
  const evidenceText =
    canInvestigate && !parent
      ? [findingsQuery, question, messageText].filter(Boolean).join(" ")
      : messageText;
  const evidenceSettings = useRef<HTMLDetailsElement>(null);
  const materialOptions = useRef<HTMLFieldSetElement>(null);
  const editEvidence = () => {
    if (!(canInvestigate || groupAvailable) || maximumLevel < 4 || busy) return;
    reset(true);
    if (groupAvailable && !chosen.length) setEarlier([]);
    if (level !== 4) {
      changeMaterials([]);
      setLevel(4);
      if (groupAvailable) setManualEvidence(false);
      omit(["peers"]);
    }
    if (canInvestigate && !investigation) setInvestigation("causes");
    requestAnimationFrame(() => {
      const needsFields =
        level === 4 && (!canAttach || !fields.includes("names"));
      const target = needsFields
        ? evidenceSettings.current
        : materialOptions.current;
      if (needsFields && evidenceSettings.current)
        evidenceSettings.current.open = true;
      target?.focus({ preventScroll: true });
      target?.scrollIntoView({ block: "start" });
    });
  };
  const compact = mode === docked;
  const focusInput = () =>
    requestAnimationFrame(() => questionRef.current?.focus());
  const canTypeNext = !!(
    current?.free ||
    (level && selectedModel?.free && selectedModel.deployment === "local")
  );
  const checkNext = useRef(false);
  const previewRetry = useRef(false);
  function prepareRetry(action: RetryChange | "edit" | "review" | "extend") {
    const timing = result.timing;
    retryOf(timing?.saved || saved ? turn : undefined);
    requestTime(
      action === "extend"
        ? Math.min(timing.timeout + 300, timing.selectable)
        : timing?.timeout || 0,
    );
    const change =
      action === "off" || action === "increase" ? action : undefined;
    setChoice(again(timing, current?.generation, change));
    reset(true);
    previewRetry.current = action === "review" || action === "off";
    if (!previewRetry.current) focusInput();
  }
  function reanalyze(target: Model) {
    if (!target || target.id === model || !turn || !terminal) return;
    setPending(undefined);
    const comparable = result?.state === "completed" && !stopped;
    conversation.current = undefined;
    setEarlier(
      comparable
        ? [
            {
              id: turn,
              saved: false,
              question: messageText,
              answer: result,
              comparison: current?.name || model,
            },
          ]
        : [],
    );
    reset();
    setChoice({});
    requestTime(0);
    retryOf(undefined);
    setNextText("");
    setModel(target.id);
    setLevel(undefined);
    omit(["peers"]);
    setFocusMode(focus || "all");
    setQuestion(
      isManual || (target.deployment === "local" && target.free)
        ? messageText
        : "",
    );
    setChosen(origins);
    propose(undefined);
    focusInput();
  }
  function continueChat(check: boolean, nextPart = false) {
    const next = investigation === "next_checks" ? "causes" : "next_checks";
    const carry =
      canInvestigate &&
      level === 4 &&
      selectedModel?.diagnostics &&
      investigation &&
      fields.includes("names");
    conversation.current = undefined;
    setEarlier((rows) => [
      ...rows,
      { id: turn, saved: false, question: messageText, answer: result },
    ]);
    reset(groupMode);
    if (groupMode) {
      setPreviousTurn(materials.length ? turn : "");
      setMaterials(materials.filter((k) => k !== "previous"));
      setFocusMode(focus || "all");
    }
    if (carry) {
      setPreviousTurn(turn);
      const keys = materials.filter((k) => k !== "previous");
      if (keys.length)
        remember({ keys, devices: additional, page: evidencePage });
    }
    retryOf(undefined);
    requestTime(0);
    setChoice({});
    setInvestigation(canInvestigate ? next : "");
    setQuestion(
      nextText || (canInvestigate ? health?.templates[next] || "" : ""),
    );
    setNextText("");
    setFollowTemplate("next_checks");
    if (nextPart) {
      setEvidencePage(evidencePage + 1);
      setQuestion(messageText);
    }
    checkNext.current = check;
    if (!check) focusInput();
  }
  // Confirm the new draft only after the parent and reset disclosure state have rendered.
  useEffect(() => {
    if (!drafting || !(checkNext.current || previewRetry.current)) return;
    const retrying = previewRetry.current;
    previewRetry.current = false;
    checkNext.current = false;
    if ((retrying || parent) && ready && !busy) void review();
    else focusInput();
  }, [drafting, parent, ready, busy]);
  const cancelReview = () => {
    reset(true);
    focusInput();
  };
  const scopeSummary = scoped && useEvidence && groupValid && (
    <InvestigationScope
      plan={plan}
      busy={busy}
      answered={terminal}
      add={(id) => {
        if (terminal) continueChat(false);
        else if (checking) editEvidence();
        // Only add the chosen device. Never reuse consent or attach the
        // preceding answer when the scope has changed.
        changeMaterials(materials.filter((key) => key !== "previous"));
        setCommands(commands);
        setAdditional([...additional, id]);
        setPreviousTurn("");
      }}
    />
  );
  const close = () => {
    if (
      running &&
      !window.confirm(
        "閉じても生成は停止しません。有効期限内は通知から再表示できます。閉じますか？",
      )
    )
      return;
    back();
  };
  useEffect(() => {
    if (checking) cancel.current?.focus();
    else if (terminal) reply.current?.focus();
    else panel.current?.focus({ preventScroll: mode !== embedded });
  }, [mode, checking, terminal]);
  useEffect(() => {
    if (!checking || busy) return;
    const timer = window.setTimeout(
      () => {
        reset(groupMode);
        setError("確認の期限が切れました。送信内容を再確認してください。");
      },
      Math.max(0, Date.parse(preview.expires_at) - Date.now()),
    );
    return () => window.clearTimeout(timer);
  }, [preview, busy]);
  const changePurpose = (next: Purpose) => {
    if (lock.current) return;
    if (next === purpose) {
      focusInput();
      return;
    }
    reset();
    setPending(undefined);
    setLevel(undefined);
    omit([]);
    retryOf(undefined);
    requestTime(0);
    setChoice({});
    setEarlier([]);
    setFocusMode("auto");
    propose(undefined);
    setIntent("");
    setPurpose(next);
    if (seed || parent) setQuestion("");
    setSource("");
    setSecond("");
    setModel("");
  };
  const prompts = (Object.keys(goals) as Purpose[]).filter(
    (k) => k !== "free" && !!(k in examples ? manual : health),
  );
  const example = isManual ? examples[purpose as keyof typeof examples] : fixed;
  const modeLabels = [
    [embedded, "専用ページ"],
    [docked, "右側に固定"],
    [fullscreen, "全画面"],
  ] as const;
  if (priorCheck || statusError || (terminal && rechecking)) {
    const blocked = priorCheck === "blocked";
    const message = priorCheck
      ? blocked
        ? "管理データが使用中で前の回答を確認できません。少し待って再取得してください。"
        : "質問を再送せず、前の回答を再確認しています。"
      : statusError || checkingStatus;
    return (
      <div
        id="ai-panel"
        className="ai-chat"
        data-mode={mode}
        aria-label="AI 相談"
      >
        <Chatbot
          displayMode={mode}
          isCompact={compact}
          ref={panel}
          ariaLabel="AI Chat"
        >
          <ChatbotContent isPrimary>
            <Alert
              isInline
              variant={blocked || statusError ? "warning" : "info"}
              title={message}
            >
              {blocked && (
                <Button
                  variant="secondary"
                  onClick={() => {
                    setPriorCheck("waiting");
                    retryPrior((revision) => revision + 1);
                  }}
                >
                  前の回答を再取得
                </Button>
              )}
              {!priorCheck && statusError && (
                <Button
                  variant="secondary"
                  onClick={() => {
                    setStatusError("");
                    setRechecking(true);
                    retryStatus((revision) => revision + 1);
                  }}
                >
                  回答の状態を再取得
                </Button>
              )}
              <Button variant="link" onClick={close}>
                AI Chat を閉じる
              </Button>
            </Alert>
          </ChatbotContent>
        </Chatbot>
      </div>
    );
  }
  return (
    <div
      id="ai-panel"
      className="ai-chat"
      data-mode={mode}
      role={
        mode === fullscreen
          ? "dialog"
          : mode === embedded
            ? "main"
            : "complementary"
      }
      aria-modal={mode === fullscreen || undefined}
      aria-label="AI 相談"
      onKeyDown={(e) => {
        if (
          e.key !== "Escape" ||
          e.defaultPrevented ||
          e.nativeEvent.isComposing ||
          busy
        )
          return;
        e.preventDefault();
        if (checking) cancelReview();
        else if (evidence) {
          setEvidence(undefined);
          citation.current?.focus();
        } else if (mode === fullscreen) change(embedded);
        else close();
      }}
    >
      <Chatbot
        displayMode={mode}
        isCompact={compact}
        ref={panel}
        ariaLabel="AI Chat"
      >
        <ChatbotHeader>
          <div className="ai-brand">
            <RhUiAiChatIcon />
            <strong>AI Chat</strong>
          </div>
          <div className="ai-tools">
            {modeLabels.map(
              ([m, label]) =>
                (m !== docked || fitsDock) && (
                  <Button
                    key={m}
                    variant={mode === m ? "secondary" : "link"}
                    size="sm"
                    aria-pressed={mode === m}
                    onClick={() => change(m)}
                  >
                    {label}
                  </Button>
                ),
            )}
            <Button
              variant="plain"
              aria-label="AI Chat を閉じる"
              isDisabled={busy}
              onClick={close}
            >
              ×
            </Button>
          </div>
        </ChatbotHeader>
        <ChatbotContent isPrimary>
          <MessageBox
            position="top"
            ariaLabel="会話と根拠"
            announcement={terminal ? "回答の処理が終了しました" : undefined}
            jumpButtonTopProps={{ "aria-label": "先頭へ" }}
            jumpButtonBottomProps={{ "aria-label": "末尾へ" }}
            jumpButtonTopTooltipProps={{ content: "先頭へ" }}
            jumpButtonBottomTooltipProps={{ content: "末尾へ" }}
          >
            <div className="ai-thread">
              <div className="ai-meta">
                {!(assist && assist.type !== "survey") &&
                (assist?.type === "survey" ? health : opts)?.auto_save ? (
                  <label>
                    <input
                      type="checkbox"
                      checked={!temporary}
                      disabled={busy || running || terminal}
                      onChange={(e) => makeTemporary(!e.target.checked)}
                    />{" "}
                    {temporary ? "一時会話" : "会話を自動保存"}（送信時）
                  </label>
                ) : (
                  <span>
                    {assist && assist.type !== "survey"
                      ? "ローカル処理（履歴対象外）"
                      : !(assist?.type === "survey" ? health : opts)
                        ? "保存設定を確認中"
                        : "手動保存（一時会話）"}
                  </span>
                )}
                {!drafting && current && (
                  <small>
                    {destination(current)} ・ {current.provider} ／{" "}
                    {current.name}
                  </small>
                )}
                {(!drafting || seed) && <strong>{goals[purpose]}</strong>}
                {seed && findingsQuery !== undefined ? (
                  <Button
                    variant="link"
                    isInline
                    isDisabled={busy || running || checking}
                    onClick={() => switchFinding(findingsQuery)}
                  >
                    Checklist を選び直す
                  </Button>
                ) : (
                  seed && (
                    <Button
                      variant="link"
                      isInline
                      isDisabled={busy}
                      onClick={close}
                    >
                      収集結果に戻る
                    </Button>
                  )
                )}
              </div>
              {error && <Alert variant="danger" title={error} isInline />}
              {pending && !checking && !running && (
                <section aria-label="続きの調査" className="ai-agent">
                  <strong>未着手の目的</strong>
                  {assist && (
                    <small>「質問に戻る」で次の目的を選べます。</small>
                  )}
                  {assist?.type === "survey" && !assist.agent && (
                    <p>
                      集計は一度に 1
                      項目です。「調べたいこと」を設定の集計に絞ってください。ほかの目的には元の質問を使えます。
                    </p>
                  )}
                  {pending.plan.additional?.map((route) =>
                    assist ? (
                      <span key={route}>{routesText[route]}</span>
                    ) : (
                      <div key={route}>
                        <Button
                          variant="secondary"
                          isDisabled={busy}
                          onClick={() =>
                            followPlan(
                              {
                                ...pending.plan,
                                route,
                                additional: pending.plan.additional?.filter(
                                  (r) => r !== route,
                                ),
                              },
                              pending.text,
                              pending.planner,
                            )
                          }
                        >
                          {routesText[route]}
                        </Button>
                      </div>
                    ),
                  )}
                  <small>
                    目的ごとに対象と資料を確認します。開いた目的はこの一覧から外れます。
                  </small>
                </section>
              )}
              {assist?.type === "findings" && (
                <AiFindings
                  key={JSON.stringify([project, scope])}
                  project={project}
                  scope={scope}
                  scopeTitle={health?.scope_title}
                  api={api}
                  text={assist.text}
                  ask={(target, text) => switchFinding(text, target)}
                  eligible={(id, fabric) =>
                    !!health?.results.some(
                      (r) =>
                        r.job === id &&
                        r.fabric === fabric &&
                        health.models.some(
                          (m) =>
                            m.purposes.includes("investigate") &&
                            (m.legacy_health ||
                              m.health_level > 0 ||
                              r.synthetic),
                        ),
                    )
                  }
                />
              )}
              {assist?.type === "survey" && (
                <AiSurvey
                  agent={assist.agent}
                  onEdit={(text) => {
                    if (assist.repeat) setNextText(text);
                    else if (!assist.continuation && !assist.live)
                      setQuestion(text);
                  }}
                  consult={
                    health?.planning && routes.length
                      ? (text) =>
                          setAssist({ type: "survey", agent: true, text })
                      : undefined
                  }
                  proposal={assist.proposal}
                  apply={followPlan}
                  checklist={(text) => setAssist({ type: "findings", text })}
                  key={JSON.stringify([project, scope, assist.agent])}
                  api={api}
                  project={project}
                  scope={scope}
                  scopeTitle={health?.scope_title}
                  routes={routes}
                  temporary={temporary}
                  selected={model}
                  text={assist.text}
                  liveTurn={assist.live}
                  continuation={assist.continuation}
                />
              )}
              {assist?.type === "config" && (
                <SavedConfigSearch
                  key={JSON.stringify([project, scope])}
                  project={project}
                  scope={scope}
                  request={api}
                  initial={assist.draft}
                />
              )}
              {assist?.type === "collection" && ctx.links && (
                <CollectionAssist
                  project={project}
                  scope={scope}
                  api={api}
                  initial={assist.text}
                  open={ctx.links.collect}
                  saved={ctx.links.saved}
                />
              )}
              {earlier.length > 0 && (
                <section aria-label="これまでの調査">
                  {earlier.map((p, i) => (
                    <details key={p.id} open={i === earlier.length - 1}>
                      <summary>
                        {p.comparison
                          ? "比較用・" + p.comparison + "（送信しません）"
                          : "質問 " + (i + 1)}
                        　
                        <span style={{ whiteSpace: "pre-wrap" }}>
                          {p.question}
                        </span>
                      </summary>
                      {p.answer && (
                        <dl>
                          {[
                            [isManual ? "回答" : "推定", p.answer.hypothesis],
                            [
                              isManual ? "一般提案" : "次の確認",
                              p.answer.suggestion,
                            ],
                            ["未確認", p.answer.unknown],
                          ].map(([k, v]) => (
                            <React.Fragment key={k}>
                              <dt>{k}</dt>
                              <dd>{v}</dd>
                            </React.Fragment>
                          ))}
                        </dl>
                      )}
                      {!!p.answer?.facts?.length && (
                        <details>
                          <summary>前の回答の判定と観測時刻</summary>
                          <SavedFacts
                            rows={p.answer.facts}
                            citations={p.answer.citations}
                          />
                        </details>
                      )}
                      <AnswerReferences answer={p.answer} />
                    </details>
                  ))}
                  <p>
                    {earlier.at(-1)?.comparison
                      ? "別のモデルで新しく質問します。元の回答と追加資料は送信しません。送信する質問と開示範囲を確認してください。"
                      : isManual
                        ? "前の質問と回答は送りません。送信前に今回の参照先を確認してください。"
                        : !seed
                          ? groupMode
                            ? "同じ保存結果と対象機器を使用します。選んだ質問の資料と今回の送信範囲を確認してください。前の回答は自動送信しません。"
                            : "同じ保存結果を使用します。前の回答やログは添付しません。対象やモデルを変えると別の会話になります。"
                          : "同じ保存結果を使用します。前の回答は「調査資料を追加」で選択した場合だけ送信します。対象やモデルを変えると別の会話になります。"}
                  </p>
                </section>
              )}
              {drafting && assist === undefined && (
                <fieldset disabled={busy}>
                  {!seed && (
                    <>
                      {purpose === "free" && (
                        <ChatbotWelcomePrompt
                          title="alred アシスタント"
                          description="何を確認しますか？"
                          isCompact={compact}
                          prompts={prompts.map((k) => ({
                            title: goals[k],
                            onClick: () => changePurpose(k),
                          }))}
                        />
                      )}
                      <div
                        className="ai-purposes"
                        role="group"
                        aria-label="質問の目的（任意）"
                      >
                        {(purpose === "free"
                          ? ["free" as const]
                          : (Object.keys(goals) as Purpose[])
                        ).map((k) => (
                          <Button
                            key={k}
                            size="sm"
                            variant={purpose === k ? "primary" : "secondary"}
                            aria-pressed={purpose === k}
                            isDisabled={
                              !(k in examples ? manual : health) &&
                              !(
                                k === "free" &&
                                health?.planning &&
                                routes.length
                              )
                            }
                            onClick={() => changePurpose(k)}
                          >
                            {goals[k]}
                          </Button>
                        ))}
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() =>
                            startAssist(
                              current && !current.free ? "" : question,
                            )
                          }
                        >
                          収集を依頼
                        </Button>
                        {!seed &&
                          (purpose === "free" || purpose === "inspect") &&
                          !source && (
                            <Button
                              size="sm"
                              variant="secondary"
                              onClick={survey}
                            >
                              保存資料を調査
                            </Button>
                          )}
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() => startAssist(question, true)}
                        >
                          保存済み Config を検索
                        </Button>
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={inspectChecklist}
                        >
                          Checklist を調査
                        </Button>
                      </div>
                      <small>
                        {groupFree
                          ? "質問に指定した機器名も推論先に送信します。保存結果にある対象を確認してください。"
                          : "推論なしで機器から収集する場合は「収集を依頼」を選びます。"}
                      </small>
                    </>
                  )}
                  {purpose === "free" &&
                    !parent &&
                    !mayPlan &&
                    !earlier.length &&
                    !draft &&
                    health && (
                      <small>
                        {health.planning
                          ? "AI に調査方法を任せるには、Local モデルの保存資料調査の委任が必要です。"
                          : "管理者が自由質問での AI 調査計画を停止しています。"}
                      </small>
                    )}
                  {mayPlan && (
                    <>
                      <label>
                        <input
                          type="checkbox"
                          checked={autoPlan}
                          onChange={(e) => enablePlan(e.target.checked)}
                        />{" "}
                        調査方法を AI に任せる
                      </label>
                      {autoPlan && (
                        <small>
                          初回の質問は Local
                          で目的と必要な資料を確認します。複数の希望を一緒に入力できます。計画の作成に推論を
                          1 回使います。
                        </small>
                      )}
                    </>
                  )}
                  {proposal && (
                    <>
                      {!current?.free && question && (
                        <p>
                          元の依頼　{question}
                          （次の送信には定型の質問を使います）
                        </p>
                      )}
                      <Proposal value={proposal} />
                      {proposal.route === "investigate" && (
                        <p>
                          {groupMode ? (
                            "実名を含む L4 が選択されています。保存結果と対象機器を選び、AI の提案を反映できます。"
                          ) : groupAvailable && maximumLevel === 4 ? (
                            <Button
                              variant="secondary"
                              onClick={() => {
                                reset();
                                omit(["peers"]);
                                setLevel(4);
                              }}
                            >
                              実名を含む L4 で資料を選ぶ
                            </Button>
                          ) : (
                            "保存ログを使うには、秘密値除去版の利用が許可されたモデルと実名を含む L4 が必要です。"
                          )}
                        </p>
                      )}
                    </>
                  )}
                  {isManual ? (
                    <p hidden={planMode}>
                      {purpose === "free" && current?.deployment === "cloud"
                        ? "質問だけを送信します。マニュアルや保存結果は参照しません。"
                        : "同版の公開マニュアルの抜粋のみを参照します。登録内容や実際の設定は未確認です。"}
                    </p>
                  ) : (
                    <>
                      <p>
                        操作範囲　保存済み Health
                        のみ。保存日時と観測時刻は異なります。現在の状態は分かりません。
                      </p>
                      {maximumLevel > 0 && (
                        <div className="ai-health-settings">
                          <label>
                            この質問で開示する範囲
                            <FormSelect
                              aria-label="この質問で開示する範囲"
                              value={legacy ? "legacy" : String(level)}
                              onChange={(_, value) => {
                                const next =
                                  value === "legacy" ? "legacy" : Number(value);
                                changeMaterials([]);
                                setLevel(next);
                                if (groupAvailable) {
                                  setManualEvidence(false);
                                  if (next === 4 && !chosen.length)
                                    setEarlier([]);
                                }
                                omit(["peers"]);
                                if (!next && !seed) {
                                  setEarlier([]);
                                  setSource("");
                                  setSecond("");
                                }
                              }}
                            >
                              {selectedModel?.legacy_health && (
                                <FormSelectOption
                                  value="legacy"
                                  label="従来の Local　仮名・判定と自由文"
                                />
                              )}
                              {[
                                "L0　合成データのみ",
                                "L1　仮名・判定・件数",
                                "L2　仮名・検査分類・実測値",
                                "L3　実名分析",
                                "L4　実名・保存原本の抜粋・前の回答",
                              ]
                                .slice(0, maximumLevel + 1)
                                .map((label, i) => (
                                  <FormSelectOption
                                    key={i}
                                    value={String(i)}
                                    label={label}
                                  />
                                ))}
                            </FormSelect>
                          </label>
                          {level >= 2 && (
                            <details ref={evidenceSettings} tabIndex={-1}>
                              <summary>送信項目をカスタマイズ</summary>
                              {Object.entries(columns)
                                .filter(
                                  ([k]) =>
                                    level >= 3 ||
                                    !["names", "peers"].includes(k),
                                )
                                .map(([k, title]) => (
                                  <label key={k}>
                                    <input
                                      type="checkbox"
                                      checked={fields.includes(k)}
                                      disabled={
                                        k === "peers" &&
                                        omitted.includes("names")
                                      }
                                      onChange={(e) => {
                                        changeMaterials([]);
                                        omit(
                                          e.target.checked
                                            ? omitted.filter((x) => x !== k)
                                            : [...omitted, k],
                                        );
                                      }}
                                    />{" "}
                                    {title}
                                  </label>
                                ))}
                            </details>
                          )}
                          {level > 0 && (
                            <small>
                              {customFollowup || groupFree
                                ? "この判定について下の質問欄を編集できます。"
                                : "保存した点検結果から定型質問で調べます。"}
                              {current?.deployment === "cloud"
                                ? "外部送信が発生します。"
                                : ""}
                              送信内容は次の画面で確認してください。
                            </small>
                          )}
                        </div>
                      )}
                      {intents.length > 0 && (
                        <label>
                          質問の種類
                          <FormSelect
                            aria-label="質問の種類"
                            value={template}
                            onChange={(_, id) =>
                              setIntent(opts?.templates[id] ?? "")
                            }
                          >
                            {[purpose, ...intents].map((id) => (
                              <FormSelectOption
                                key={id}
                                value={id}
                                label={
                                  (opts?.synthetic_questions?.[
                                    purpose
                                  ]?.includes(id)
                                    ? "合成例 ・ "
                                    : "") + (opts?.templates[id] ?? "")
                                }
                              />
                            ))}
                          </FormSelect>
                          <small>
                            選択した結果と機器だけを調べます。質問では対象を変更できません。
                          </small>
                        </label>
                      )}
                      {parent && !current?.free && !canInvestigate && (
                        <label>
                          追加質問の種類
                          <FormSelect
                            aria-label="追加質問の種類"
                            value={followTemplate}
                            onChange={(_, v) => setFollowTemplate(v)}
                          >
                            <FormSelectOption
                              value="next_checks"
                              label="次の確認手順"
                            />
                            {!seed && (
                              <FormSelectOption
                                value="causes"
                                label="原因候補と根拠"
                              />
                            )}
                            <FormSelectOption
                              value={seed?.status || purpose}
                              label={goals[purpose]}
                            />
                          </FormSelect>
                        </label>
                      )}
                      {seed ? (
                        row ? (
                          <section className="ai-source">
                            <div className="ai-brand">
                              <Label color={statusColor(row.status)}>
                                {row.status}
                              </Label>
                              <strong>判定表の {row.position + 1} 行目</strong>
                            </div>
                            <dl>
                              <dt>保存日時・結果</dt>
                              <dd>
                                {choices.find(([v]) => v === source)?.[1]}
                              </dd>
                              <dt>機器の別名</dt>
                              <dd>{row.device}</dd>
                              <dt>確認項目の別名</dt>
                              <dd>{row.check}</dd>
                            </dl>
                            <small>
                              この行の質問案を入力しました。送信前に対象と内容を確認してください。
                            </small>
                            {canInvestigate && (
                              <>
                                <label>
                                  この行で確認すること
                                  <select
                                    value={investigation}
                                    onChange={(e) => {
                                      const value = e.target.value;
                                      setInvestigation(value);
                                      changeMaterials([]);
                                      setQuestion(
                                        health?.templates[
                                          value || seed.status
                                        ] || "",
                                      );
                                      retryOf(undefined);
                                    }}
                                  >
                                    <option value="">判定の説明</option>
                                    <option value="causes">
                                      原因候補と根拠
                                    </option>
                                    <option value="next_checks">
                                      追加で確認する資料と順序
                                    </option>
                                  </select>
                                </label>
                                {canAttach ? (
                                  <fieldset
                                    className="ai-materials"
                                    ref={materialOptions}
                                    tabIndex={-1}
                                  >
                                    <legend>調査資料を追加（任意）</legend>
                                    <small>
                                      原本の閲覧権限が必要です。チェックした資料から送信できる内容を次の画面で確認します。
                                    </small>
                                    {level === 4 &&
                                      fields.includes("names") &&
                                      previousTurn &&
                                      lastSelection &&
                                      (!lastSelection.keys.some(expanded) ||
                                        expandedAllowed) && (
                                        <Button
                                          variant="secondary"
                                          onClick={() => {
                                            changeMaterials(lastSelection.keys);
                                            setAdditional(
                                              lastSelection.devices,
                                            );
                                            setEvidencePage(lastSelection.page);
                                          }}
                                        >
                                          前回の資料を再選択
                                        </Button>
                                      )}
                                    {expandedAllowed && (
                                      <Suggestions
                                        text={evidenceText}
                                        select={(keys) =>
                                          changeMaterials(
                                            keys.reduce(
                                              (list, k) =>
                                                toggleMaterial(list, k, true),
                                              materials,
                                            ),
                                          )
                                        }
                                      />
                                    )}
                                    {[
                                      [
                                        "counters",
                                        "ポート別エラーカウンター（累積・増分・初出）",
                                      ],
                                      ...(baseline
                                        ? [
                                            [
                                              "past",
                                              "過去の同じ検査と比較 ・ " +
                                                baseline.job.slice(0, 8),
                                            ],
                                          ]
                                        : []),
                                      ...(level === 4 &&
                                      fields.includes("names")
                                        ? [
                                            [
                                              "show",
                                              "show interface とエラーカウンターの抜粋",
                                            ],
                                            [
                                              "logging",
                                              "show logging のポート上下イベント",
                                            ],
                                            [
                                              "port_config",
                                              "対象ポートの設定抜粋",
                                            ],
                                            [
                                              "config",
                                              "running-config 全体から対応する設定を抜粋（他ポートを含む）",
                                            ],
                                            [
                                              "neighbor",
                                              "保存された LLDP 診断の対向情報",
                                            ],
                                            ...(expandedAllowed
                                              ? savedTypes
                                              : []),
                                            ...(previousTurn
                                              ? [
                                                  [
                                                    "previous",
                                                    "前の質問と回答（前回の資料と開示項目も選択）",
                                                  ],
                                                ]
                                              : []),
                                          ]
                                        : []),
                                    ].map(([k, label]) => (
                                      <label key={k}>
                                        <input
                                          type="checkbox"
                                          checked={materials.includes(k)}
                                          onChange={(e) =>
                                            changeMaterials(
                                              toggleMaterial(
                                                materials,
                                                k,
                                                e.target.checked,
                                              ),
                                            )
                                          }
                                        />{" "}
                                        {label}
                                      </label>
                                    ))}
                                    {level === 4 &&
                                      fields.includes("names") &&
                                      !expandedAllowed && (
                                        <small>
                                          秘密値除去版には「AI
                                          個別委任」でモデルごとの追加許可が必要です。
                                        </small>
                                      )}
                                    {useEvidence && row && (
                                      <EvidenceDevices
                                        api={api}
                                        path={
                                          base +
                                          "rows?refresh_results=true&" +
                                          new URLSearchParams({
                                            scope_id: scope,
                                            ref: source,
                                            offset: String(row.position),
                                            finding: row.row_ref,
                                            evidence_model: model,
                                          })
                                        }
                                        ids={additional}
                                        change={(ids) => {
                                          setAdditional(ids);
                                          setEvidencePage(1);
                                        }}
                                        page={evidencePage}
                                        setPage={setEvidencePage}
                                      />
                                    )}
                                    {!baseline && (
                                      <small>
                                        過去比較は Checklist
                                        の調査で比較元と対応する行を選択してください。
                                      </small>
                                    )}
                                    {maximumLevel < 4 && (
                                      <small>
                                        Config とログの追加には L4
                                        が必要です。このモデルの個別委任の上限は
                                        L{maximumLevel} です。
                                      </small>
                                    )}
                                    {level < 4 && maximumLevel >= 4 && (
                                      <small>
                                        設定やログの抜粋、前の回答には L4
                                        と実名の選択が必要です。
                                      </small>
                                    )}
                                  </fieldset>
                                ) : (
                                  <p>
                                    {selectedModel &&
                                      maximumLevel < 4 &&
                                      "このモデルでは現在 L4 を選べません。Config やログを添付するには、AI 設定の開示上限と「IAM と管理」→「AI 個別委任」で対象モデルの L4 を確認してください。"}
                                    {!selectedModel
                                      ? "推論先とモデルを選んでください。"
                                      : !investigation
                                        ? "調査資料の追加には「原因候補と根拠」または「追加で確認する資料と順序」を選んでください。"
                                        : !selectedModel.diagnostics
                                          ? "判定だけでは原因を絞れません。追加資料には L2 以上の開示上限と「AI 個別委任」での調査資料の許可が必要です。"
                                          : "資料の追加には原因または追加確認の質問、L2 以上、検査分類・測定値・インターフェースの選択が必要です。"}
                                  </p>
                                )}
                              </>
                            )}
                          </section>
                        ) : (
                          <p>
                            {source && !error
                              ? "判定行を確認中…"
                              : "参照できる判定行がありません"}
                          </p>
                        )
                      ) : (
                        <>
                          <Select
                            label="保存結果（保存日時）"
                            options={choices}
                            value={source}
                            onChange={(v) => {
                              reset();
                              setEarlier([]);
                              setSource(v);
                              setSecond("");
                            }}
                          />
                          {purpose === "compare" && (
                            <Select
                              label="比較先"
                              options={choices.filter(([v]) => v !== source)}
                              value={second}
                              onChange={(v) => {
                                reset();
                                setEarlier([]);
                                setSecond(v);
                              }}
                            />
                          )}
                          {source && (
                            <label>
                              対象の検査
                              <FormSelect
                                aria-label="対象の検査"
                                value={focusMode}
                                onChange={(_, v) => {
                                  reset();
                                  setFocusMode(v);
                                }}
                              >
                                <FormSelectOption
                                  value="auto"
                                  label={
                                    "自動 ・ " +
                                    (focusMode === "auto" && focus
                                      ? focusNames[focus]
                                      : "質問から判別")
                                  }
                                />
                                <FormSelectOption
                                  value="all"
                                  label="すべての検査"
                                />
                                {Object.entries(focusNames).map(
                                  ([id, name]) => (
                                    <FormSelectOption
                                      key={id}
                                      value={id}
                                      label={name}
                                    />
                                  ),
                                )}
                              </FormSelect>
                            </label>
                          )}
                          {purpose === "investigate" &&
                            !groupAvailable &&
                            selectedModel &&
                            source && (
                              <small>
                                通常の調査でログや設定を選ぶには「IAM
                                と管理」→「AI 個別委任」でこのモデルの L4
                                と秘密値除去版の追加許可が必要です。
                                {ctx.links?.grants && (
                                  <Button
                                    variant="link"
                                    isInline
                                    onClick={ctx.links.grants}
                                  >
                                    個別委任の設定へ
                                  </Button>
                                )}
                              </small>
                            )}
                          {groupAvailable && level < 4 && source && (
                            <Button variant="secondary" onClick={editEvidence}>
                              L4 に切り替えて資料を選ぶ
                            </Button>
                          )}
                          {groupMode && matchingFabrics.length > 0 && (
                            <div>
                              質問に該当する Fabric　
                              {choices
                                .filter(([id]) =>
                                  matchingFabrics.some((r) => r.ref === id),
                                )
                                .slice(0, 5)
                                .map(([id, label]) => (
                                  <Button
                                    key={id}
                                    variant="link"
                                    isDisabled={id === source}
                                    onClick={() => {
                                      reset();
                                      setEarlier([]);
                                      setSource(id);
                                    }}
                                  >
                                    {label}
                                  </Button>
                                ))}
                            </div>
                          )}
                          {groupMode && source && (
                            <fieldset
                              ref={materialOptions}
                              tabIndex={-1}
                              className="ai-materials"
                            >
                              <legend>保存資料を使った異常調査</legend>
                              {!catalog ? (
                                <p role="status">保存資料を確認中です。</p>
                              ) : catalog.error ? (
                                <Alert
                                  isInline
                                  variant="warning"
                                  title={catalog.error}
                                >
                                  {catalog.forbidden
                                    ? "原本の閲覧権限を確認してください。開示範囲を下げると判定のみで調査できます。"
                                    : "保存資料を確認できません。再読み込みしても解消しない場合は、保存結果を選び直してください。"}
                                  <Button
                                    variant="link"
                                    isInline
                                    onClick={() => {
                                      setError("");
                                      reloadRows((n) => n + 1);
                                      catalog.retry();
                                    }}
                                  >
                                    保存資料を再読み込み
                                  </Button>
                                </Alert>
                              ) : (
                                <>
                                  {!canAttach && (
                                    <p>
                                      資料を追加するには「送信項目をカスタマイズ」で検査分類、測定値、インターフェースを含めてください。
                                    </p>
                                  )}
                                  {expandedAllowed && health?.planning && (
                                    <div>
                                      <label>
                                        <input
                                          type="checkbox"
                                          checked={guided}
                                          onChange={(e) => {
                                            setGuided(e.target.checked);
                                            setEvidencePage(1);
                                            setConsent(false);
                                          }}
                                        />{" "}
                                        選択した資料で段階調査（最大 5 回）
                                      </label>
                                      {guided && (
                                        <p>
                                          AI
                                          が確認範囲から必要な資料を選びます。比較の依頼では「調査資料を自動選択」で他の保存結果を最大
                                          5 件調べます。
                                        </p>
                                      )}
                                    </div>
                                  )}
                                  {canAttach && origins.length > 0 && (
                                    <>
                                      {guided && (
                                        <div>
                                          <Button
                                            variant="secondary"
                                            onClick={() =>
                                              applyMaterials(
                                                {
                                                  materials: proposal?.materials
                                                    .length
                                                    ? proposal.materials
                                                    : [
                                                        "peers",
                                                        "config",
                                                        "logging",
                                                        "counters",
                                                      ],
                                                },
                                                true,
                                              )
                                            }
                                          >
                                            調査資料を自動選択
                                          </Button>
                                          {!relatedRef &&
                                            materials.some(expanded) &&
                                            choices.length > 1 && (
                                              <Button
                                                variant="link"
                                                onClick={() =>
                                                  findComparison(plan.picked)
                                                }
                                              >
                                                以前の PASS から比較元を選ぶ
                                              </Button>
                                            )}
                                          {comparisonNote && (
                                            <p role="status">
                                              {comparisonNote}
                                            </p>
                                          )}
                                          <p>
                                            質問と保存資料から対象を選びます。対向候補と設定の範囲を確認し、不要な資料は外してください。
                                          </p>
                                        </div>
                                      )}
                                      {!guided &&
                                        proposal &&
                                        proposal.materials.length > 0 && (
                                          <>
                                            <Button
                                              variant="secondary"
                                              onClick={() =>
                                                applyMaterials(proposal)
                                              }
                                            >
                                              AI が提案した資料を選択
                                            </Button>
                                            <small>
                                              参照できる候補だけを選びます。対向機器は同じ保存結果の
                                              LLDP
                                              観測先です。下で変更できます。
                                            </small>
                                          </>
                                        )}
                                      {choices.length > 1 && (
                                        <SupplementOptions
                                          choices={choices}
                                          source={source}
                                          other={other}
                                          compareNames={
                                            scoped
                                              ? plan.picked
                                                  .filter(
                                                    (d) =>
                                                      !supplements.includes(d),
                                                  )
                                                  .map((d) => d.name)
                                              : []
                                          }
                                          relatedRef={relatedRef}
                                          relatedIds={relatedIds}
                                          additional={additional}
                                          materials={materials}
                                          onChange={(ref, ids) => {
                                            setComparisonNote("");
                                            setRelatedRef(ref);
                                            setRelatedIds(ids);
                                            setEvidencePage(1);
                                            setConsent(false);
                                          }}
                                        />
                                      )}
                                    </>
                                  )}
                                  {scopeSummary}
                                  <InvestigationOptions
                                    scoped={!!scoped}
                                    allowMaterials={canAttach}
                                    devices={candidates}
                                    ids={origins}
                                    focus={focus}
                                    plan={plan}
                                    choose={(v) => {
                                      reset();
                                      setEarlier([]);
                                      setChosen(v);
                                    }}
                                    extra={additional}
                                    add={(v) => {
                                      setAdditional(v);
                                      setEvidencePage(1);
                                    }}
                                    keys={materials}
                                    auto={suggest}
                                    update={(keys) => {
                                      changeMaterials(
                                        keys.some(expanded) ? keys : [],
                                      );
                                      setCommands(
                                        materials.includes("sanitized_show")
                                          ? commands
                                          : plan.show,
                                      );
                                    }}
                                    recommend={() => {
                                      changeMaterials(plan.keys);
                                      setCommands(plan.commands);
                                    }}
                                    commands={commands}
                                    changeCommands={(v) => {
                                      changeMaterials(materials);
                                      setCommands(v);
                                    }}
                                    page={evidencePage}
                                    setPage={setEvidencePage}
                                  />
                                  {previousTurn && materials.some(expanded) && (
                                    <label>
                                      <input
                                        type="checkbox"
                                        checked={materials.includes("previous")}
                                        onChange={(e) => {
                                          setMaterials(
                                            toggleMaterial(
                                              materials,
                                              "previous",
                                              e.target.checked,
                                            ),
                                          );
                                          setConsent(false);
                                        }}
                                      />{" "}
                                      前の質問と回答を追加（同じ調査条件のみ）
                                    </label>
                                  )}
                                  {!groupValid && origins.length > 0 && (
                                    <Alert
                                      isInline
                                      variant="warning"
                                      title={
                                        wrongFabric
                                          ? "質問の Fabric に合う保存結果を選んでください。"
                                          : wrongTarget
                                            ? "質問と選択中の機器が一致しません。質問から選び直してください。"
                                            : origins.length > 32
                                              ? "一度に 32 台まで選んでください。"
                                              : materials.includes(
                                                    "sanitized_show",
                                                  ) && !commands.length
                                                ? "対象の show を選ぶか、show 出力を外してください。"
                                                : focus === "ospf"
                                                  ? "資料を追加するには OSPF の判定がある機器を選んでください。"
                                                  : "資料を追加するには、対象の検査に FAIL／WARN がある機器を選んでください。"
                                      }
                                    />
                                  )}
                                </>
                              )}
                            </fieldset>
                          )}
                          {devices.length > 0 && !groupMode && (
                            <details>
                              <summary>
                                機器を絞る（任意） ・ {chosen.length || "全"} 台
                              </summary>
                              {devices.map((d) => (
                                <label key={d}>
                                  <input
                                    type="checkbox"
                                    checked={chosen.includes(d)}
                                    onChange={() => {
                                      reset();
                                      setEarlier([]);
                                      setChosen(
                                        chosen.includes(d)
                                          ? chosen.filter((x) => x !== d)
                                          : [...chosen, d],
                                      );
                                    }}
                                  />{" "}
                                  {d}
                                </label>
                              ))}
                            </details>
                          )}
                          {!choices.length && (!current || realData) && (
                            <p>対象範囲に参照可能な保存結果がありません。</p>
                          )}
                          {health?.truncated && (
                            <p>直近の結果のみ表示中です。</p>
                          )}
                        </>
                      )}
                    </>
                  )}

                  {current && !isManual && !realData && (
                    <Alert
                      isInline
                      variant="info"
                      title={
                        incompatible || !choices.length
                          ? "この条件で送信できる保存結果がありません。"
                          : "登録済みの合成結果だけを選択できます。"
                      }
                    >
                      {maximumLevel
                        ? "L1 以上の開示範囲を選んでください。"
                        : "実際の点検結果を送るには「利用制限・開示」「推論先とモデル」の上限と「AI 個別委任」を確認してください。"}
                      モデル登録の合成試験とは別の設定です。自由質問の許可だけでは実データは送信できません。
                    </Alert>
                  )}
                  {current?.deployment === "cloud" && (
                    <p>
                      {isManual
                        ? "Cloud に外部送信します。社内情報・機密情報は入力しないでください。"
                        : ""}
                    </p>
                  )}
                  {(!current || current.free) &&
                    example &&
                    (!seed || question !== fixed) && (
                      <Button
                        variant="link"
                        isInline
                        onClick={() => {
                          if (
                            question &&
                            question !== example &&
                            !window.confirm("入力を質問例で置き換えますか？")
                          )
                            return;
                          reset();
                          setQuestion(example);
                          focusInput();
                        }}
                      >
                        例 ・ {example}
                      </Button>
                    )}
                </fieldset>
              )}
              {["unverified", "local"].includes(preview?.state) && (
                <Alert
                  isInline
                  variant={preview.state === "local" ? "info" : "warning"}
                  title={
                    (preview.state === "local"
                      ? "ご案内（推論なし） ・ "
                      : "未確認 ・ ") + preview.reason
                  }
                >
                  {preview.manual && (
                    <Manual
                      doc={{ ...preview.manual, version: preview.version }}
                    />
                  )}
                  {preview.suggestions?.map((q: string) => (
                    <p key={q}>
                      <Button
                        variant="link"
                        isInline
                        onClick={() => {
                          reset();
                          setQuestion(q);
                          focusInput();
                        }}
                      >
                        {q}
                      </Button>
                    </p>
                  ))}
                  <ManualHelp api={api} topic={preview.manual?.id} />
                </Alert>
              )}
              {!drafting && (
                <div className="ai-user">
                  <strong>あなた</strong>
                  <p>{preview?.question ?? messageText}</p>
                </div>
              )}
              {checking && (
                <section className="ai-review">
                  <Title headingLevel="h2">送信内容の確認</Title>
                  <strong>
                    {destination(preview)} ・ {preview.destination}
                    {preview.scheme === "http" && ":" + preview.port} →{" "}
                    {preview.upstream} ／ {preview.model}
                  </strong>
                  <p>
                    {preview.http_usage === "standard" && (
                      <strong>
                        API
                        Key、質問、保存判定、選択した資料、回答は平文で送信されます。盗聴・改ざんのおそれがあります。宛先と送信内容を確認してください。
                        <br />
                      </strong>
                    )}
                    上限　{preview.max_tokens.toLocaleString("ja-JP")} tokens ・{" "}
                    {usd(preview.max_cost)} USD
                  </p>
                  <OutputSummary preview={preview} />
                  {preview.guided_steps && (
                    <Alert
                      isInline
                      variant="info"
                      title="段階調査を許可します（最終回答を含め最大 5 回）"
                    >
                      初回は質問、判定、資料名と選択した過去回答を送信します。以降は、下の許可範囲から
                      AI
                      が選んだ抜粋と比較結果を同じ推論先に繰り返し送信します。同一機器の過去資料や照合に必要な両端の資料も一緒に読みます。
                      {scoped &&
                        "資料が不足した場合は、この範囲の未読資料を追加で選びます。同じ資料の同じ条件での再要求は読み飛ばし、最大 5 回の枠内で最終回答を 1 回だけ求めます。"}
                      機器操作は行いません。
                    </Alert>
                  )}
                  <TimeChoice
                    value={preview.timeout}
                    maximum={preview.max_timeout}
                    on={(timeout) => setPreview({ ...preview, timeout })}
                  />
                  <small>
                    {preview.auto_save && !temporary
                      ? "本人の会話履歴に保存します。"
                      : "一時会話です。"}
                  </small>
                  {preview.general ? (
                    <p>資料・引用なしの一般回答です。</p>
                  ) : preview.manual ? (
                    <>
                      <Manual doc={preview.manual} />
                      <ManualHelp api={api} topic={preview.manual.id} />
                    </>
                  ) : (
                    <>
                      {preview.health_level ? (
                        <Alert
                          isInline
                          variant="warning"
                          title={
                            "保存済み Health L" +
                            preview.health_level +
                            (preview.deployment === "cloud"
                              ? " ・ 外部送信と課金"
                              : "")
                          }
                        >
                          {preview.health_fields.includes("names")
                            ? "実際の識別情報を含む場合があります。"
                            : "質問ごとの仮名を使います。値や構成から再識別される可能性があります。"}
                          下表と件数、今回の質問を送ります。宛先・保持条件・費用を確認してください。送信後は取り消せません。
                        </Alert>
                      ) : (
                        <p>
                          検査内容や実測値は送信されません。判定傾向の説明に限られます。
                        </p>
                      )}
                      {!seed && (
                        <strong>
                          対象の検査　{focusNames[focus] || "すべて"} ・ 選択{" "}
                          {preview.items.length} 行
                        </strong>
                      )}
                      {scopeSummary}
                      <MissingEvidence
                        text={evidenceText}
                        data={preview.items[0]?.materials}
                        eligible={!!canInvestigate || groupAvailable}
                        level={level}
                        maximum={maximumLevel}
                        legacy={!!legacy}
                        sanitized={!!selectedModel?.sanitized_evidence}
                        initial={!parent && !groupAvailable}
                        busy={busy}
                        edit={editEvidence}
                      />
                      <Facts rows={preview.items} />
                      {preview.items[0]?.materials && (
                        <section className="ai-materials">
                          <strong>
                            {preview.guided_steps
                              ? "段階調査で送信を許可する資料"
                              : "実際に送信する追加資料"}
                          </strong>
                          <p>
                            以下にない項目は送信しません。記録の欠落や未対応の形式、秘密情報を除いた抜粋です。空欄は正常を意味しません。
                          </p>
                          {preview.evidence_slice && (
                            <EvidenceReview
                              meta={preview.evidence_slice}
                              move={(n) => {
                                reset(true);
                                setEvidencePage(n);
                                previewRetry.current = true;
                              }}
                            />
                          )}
                          <DiagnosticPreview
                            data={preview.items[0].materials}
                            requested={materials}
                          />
                          <label>
                            <input
                              type="checkbox"
                              checked={consent}
                              onChange={(e) => setConsent(e.target.checked)}
                            />{" "}
                            追加資料と送信先を確認しました
                          </label>
                        </section>
                      )}
                    </>
                  )}
                  <SelectionSummary summary={preview.summary} />
                  {preview.truncated && (
                    <p>
                      各結果から最大 {preview.row_limit ?? 8}{" "}
                      行を選択しました。除外された項目は推論に使用しません。
                    </p>
                  )}
                  {isManual && preview.deployment === "cloud" && (
                    <strong>
                      Cloud に
                      {preview.general ? "質問だけ" : "質問と上記の公開抜粋"}
                      を送信します。機密情報がないことを確認してください。
                    </strong>
                  )}
                  <p>
                    {!preview.general && "引用 ID を付けます。"}
                    {preview.items?.[0]?.materials
                      ? "ここに表示した追加資料だけを添付します。"
                      : "履歴・設定・ログは添付しません。"}
                  </p>
                  <small>
                    確認期限{"　"}
                    {new Date(preview.expires_at).toLocaleString("ja-JP", {
                      timeZoneName: "short",
                    })}
                  </small>
                </section>
              )}
              <div role="status" aria-live="polite">
                {running &&
                  (rechecking
                    ? checkingStatus
                    : stopped
                      ? "停止を確認中"
                      : progressText(result?.timing, !isManual) || "生成中…")}
                {busy && " 処理中…"}
              </div>
              {running && (
                <>
                  <Elapsed
                    {...wait}
                    timeout={result?.timing?.timeout ?? wait.timeout}
                  />
                  {result?.state === "running" && (
                    <WaitControls
                      key={turn}
                      timing={result.timing}
                      turn={turn}
                      api={api}
                    />
                  )}
                </>
              )}
              {running && !stopped && result?.state !== "cancelling" && (
                <Waiting id={turn} target="ai" paused={rechecking} />
              )}
              {terminal && result.state !== "completed" && (
                <div className="ai-time">
                  {saveAction}
                  {transportMessage(result) && (
                    <Button
                      onClick={() => prepareRetry("review")}
                      isDisabled={busy}
                    >
                      同じ条件で再確認
                    </Button>
                  )}
                  <Button
                    variant="secondary"
                    isDisabled={busy}
                    onClick={() => prepareRetry("edit")}
                  >
                    {transportMessage(result)
                      ? "質問を編集"
                      : "質問を編集・再実行"}
                  </Button>
                  {result.error === "AI_OUTPUT_LIMIT" && (
                    <OutputRetry
                      timing={result.timing}
                      generation={current?.generation}
                      usage={result.usage}
                      disabled={busy}
                      on={prepareRetry}
                    />
                  )}
                  {result.error === "AI_PROVIDER_TIMEOUT" &&
                    result.timing?.timeout < result.timing?.selectable && (
                      <Button
                        isDisabled={busy}
                        onClick={() => prepareRetry("extend")}
                      >
                        時間を延長して再確認
                      </Button>
                    )}
                </div>
              )}
              {terminal &&
                result &&
                (result.state === "completed" && !stopped ? (
                  <section ref={reply} tabIndex={-1} className="ai-answer">
                    <div className="ai-brand">
                      <RhUiAiChatIcon />
                      <Title headingLevel="h2">AI 生成の回答</Title>
                    </div>
                    {saveAction}
                    {result.general ? (
                      <small>
                        一般回答 ・ 同梱資料や保存結果による裏付けはありません。
                      </small>
                    ) : result.manual ? (
                      <small>
                        参照先　alred {result.manual.version} ・{" "}
                        {result.manual.heading} ・{" "}
                        <ManualHelp api={api} topic={result.manual.id} />
                      </small>
                    ) : (
                      <>
                        <details>
                          <summary>
                            AI に送信した判定表（{result.sent_facts.length} 行）
                          </summary>
                          <Facts rows={result.sent_facts} />
                        </details>
                        {!result.sent_facts.some(
                          (r: any) => r.values || r.category || r.interface,
                        ) && (
                          <small>
                            検査の分類・実測値・ポート情報は判定表に含まれていません。判定だけでは原因を特定できません。分類や測定値の送信には
                            L2 以上の許可と項目の選択が必要です。
                          </small>
                        )}
                        <SavedFacts
                          key={turn}
                          rows={result.facts}
                          citations={result.citations}
                        />
                        {!seed &&
                          result.facts.some((r: Row) =>
                            ["FAIL", "WARN"].includes(r.status),
                          ) && (
                            <details>
                              <summary>
                                判定を 1 行選んで追加資料を調べる
                              </summary>
                              <small>
                                別の調査を開きます。許可された資料を選び、送信前に確認できます。
                              </small>
                              {result.facts.map(
                                (
                                  r: Row & { fabric?: string; series: number },
                                ) =>
                                  ["FAIL", "WARN"].includes(r.status) && (
                                    <div key={r.row_ref}>
                                      <Button
                                        variant="link"
                                        onClick={() =>
                                          switchFinding(question, {
                                            id: r.job,
                                            ref: r.ref,
                                            fabric: r.fabric,
                                            artifact: r.artifact,
                                            status: r.status,
                                            position: r.position,
                                          })
                                        }
                                      >
                                        結果 {r.series} ・ {r.device} ／{" "}
                                        {r.check} （{r.status}）
                                      </Button>
                                    </div>
                                  ),
                              )}
                            </details>
                          )}
                        <SelectionSummary summary={result.summary} />
                        {result.truncated && (
                          <p>一部の行だけを参照しました。</p>
                        )}
                      </>
                    )}
                    <dl>
                      {[
                        [
                          result.general
                            ? "回答"
                            : isManual
                              ? "文書の説明"
                              : canInvestigate
                                ? "原因候補（推定）"
                                : "推定",
                          result.hypothesis,
                        ],
                        [
                          canInvestigate ? "次の確認" : "一般提案",
                          result.suggestion,
                        ],
                        ["未確認", result.unknown],
                      ].map(([k, v]) => (
                        <React.Fragment key={k}>
                          <dt>{k}</dt>
                          <dd>{v}</dd>
                        </React.Fragment>
                      ))}
                    </dl>
                    <AnswerReferences answer={result} />
                    <InvestigationReport value={result.investigation} />
                    {result.investigation && scopeSummary}
                    {result.citations.map((id: string, i: number) => (
                      <Button
                        variant="link"
                        key={id}
                        onClick={(event) => {
                          citation.current =
                            event.currentTarget as HTMLButtonElement;
                          void cite(id);
                        }}
                      >
                        根拠 {i + 1} を開く
                      </Button>
                    ))}
                    {evidence && (
                      <div>
                        {evidence.kind === "manual" ? (
                          <Manual doc={evidence} />
                        ) : (
                          <div className="ai-open-fact">
                            <p>
                              収集結果 {evidence.job.slice(0, 10)} ・{" "}
                              {evidence.position + 1} 行目 ／{" "}
                              {evidence.original.join(" ・ ")}
                            </p>
                            <Observation row={evidence} />
                          </div>
                        )}
                        <Button
                          variant="secondary"
                          onClick={() => {
                            setEvidence(undefined);
                            citation.current?.focus();
                          }}
                        >
                          根拠を閉じる
                        </Button>
                      </div>
                    )}
                  </section>
                ) : (
                  <Alert
                    isInline
                    variant="warning"
                    title={
                      (!stopped && transportMessage(result)) ||
                      (stopped
                        ? "停止"
                        : result.error === "AI_LIMIT"
                          ? "利用上限を超えました。本人の残り枠と推論先の予算を確認してください。"
                          : result.error === "AI_BUSY"
                            ? "同時実行数または毎分の上限に達しました。"
                            : result.error === "AI_PROVIDER_TIMEOUT"
                              ? "推論先との通信がタイムアウトしました。"
                              : result.error === "AI_UNKNOWN_OUTCOME"
                                ? "推論先の処理結果を確認できません。"
                                : responseGuidance[result.error]
                                  ? (result.schema_detail ||
                                      responseGuidance[result.error]) +
                                    "（" +
                                    result.error +
                                    "）"
                                  : result.error || result.state) +
                        " ・ 送信済みの処理や費用は取り消せません。再送前に利用量を確認してください。"
                    }
                  />
                ))}
              {sentTopic &&
                (running || (terminal && result.state !== "completed")) && (
                  <p>
                    質問に使用した資料は再送せずに確認できます。{" "}
                    <ManualHelp api={api} topic={sentTopic} />
                  </p>
                )}
              {terminal &&
                result.usage.some((u: any) => u.state !== "confirmed") && (
                  <p>
                    保留は予約した上限で、実際の消費量は未確定です。「自分の利用状況」と推論先の記録を照合してください。自動再送はしません。{" "}
                    <ManualHelp
                      api={api}
                      topic="timeout"
                      label="保留時の確認手順"
                    />
                  </p>
                )}
              {terminal && result.usage.length > 0 && (
                <section aria-label="この質問の利用量">
                  <strong>この質問の利用量</strong>
                  {result.usage.map(
                    (
                      u: ResponseInfo & {
                        tokens: number;
                        cost: number;
                        state: string;
                      },
                    ) => (
                      <p key={u.step}>
                        推論 {u.step} 回目　{u.tokens} tokens ・ {usd(u.cost)}{" "}
                        USD （{u.state === "confirmed" ? "確定" : "保留"}）
                        {breakdown(u) && (
                          <small style={{ display: "block" }}>
                            {breakdown(u)}
                          </small>
                        )}
                        {"finish_reason" in u && (
                          <small style={{ display: "block" }}>
                            終了理由 {u.finish_reason ?? "不明"}
                          </small>
                        )}
                      </p>
                    ),
                  )}
                </section>
              )}
            </div>
          </MessageBox>
        </ChatbotContent>
        <ChatbotFooter isCompact={compact}>
          <div className="ai-composer">
            {drafting && assist === undefined && (
              <fieldset disabled={busy}>
                {planMode ? (
                  <small>
                    次の画面で調査用の Local モデルと送信内容を確認します。
                  </small>
                ) : !models.length ? (
                  <Alert
                    variant="warning"
                    title={
                      opts?.reason ||
                      (!opts?.models.length
                        ? "この範囲で利用できるモデルがありません。個別委任の対象・期限とモデルの有効化を確認してください。"
                        : isManual
                          ? "この目的で自由文を送信できるモデルがありません。"
                          : "この目的に対応するモデルがありません。質問の目的を変更してください。")
                    }
                    isInline
                  >
                    {isManual && !opts?.reason && (
                      <>
                        {!!opts?.models.length && (
                          <div
                            style={{
                              maxHeight: "min(30vh, 16rem)",
                              overflowY: "auto",
                              overflowWrap: "anywhere",
                            }}
                          >
                            {opts.models.map((m) => (
                              <details
                                key={m.id}
                                open={opts.models.length === 1}
                              >
                                <summary>
                                  {m.provider} ／ {m.name}
                                </summary>
                                {m.deployment === "cloud" ? (
                                  <p>
                                    モデルの Cloud 質問の許可と目的、Project
                                    全体の期限付き個別委任を確認してください。
                                  </p>
                                ) : (
                                  <ul>
                                    {m.http_usage === "synthetic" && (
                                      <li>
                                        HTTP
                                        合成専用です。閉域で平文通信を許可できる場合のみ通常利用に変更し、再検証してください。
                                      </li>
                                    )}
                                    <li>
                                      モデルの自由文利用は
                                      {m.model_free ? "許可済み" : "未許可"}
                                      です。
                                    </li>
                                    <li>
                                      目的「{goals[purpose]}」は
                                      {m.manual_purposes.includes(purpose)
                                        ? "設定済み"
                                        : "未設定"}
                                      です。
                                    </li>
                                    <li>
                                      本人の自由文利用は
                                      {m.free_granted
                                        ? "許可済みです。"
                                        : "委任が必要です。"}
                                    </li>
                                    <li>
                                      本人のマニュアル相談は
                                      {m.manual_granted
                                        ? "許可済みです。"
                                        : "委任が必要です。"}
                                    </li>
                                    {m.scheme === "http" && (
                                      <li>
                                        {m.http_usage === "standard"
                                          ? "HTTP 通常利用のモデル別委任を確認済みです。"
                                          : "通常利用の有効化後にモデル別の委任が必要です。"}
                                      </li>
                                    )}
                                  </ul>
                                )}
                              </details>
                            ))}
                          </div>
                        )}
                        {!opts?.models.length && (
                          <p>
                            HTTP
                            通常利用では、設定変更後にモデル別の再委任が必要です。
                          </p>
                        )}
                      </>
                    )}
                    {ctx.links?.providers && (
                      <Button variant="link" onClick={ctx.links.providers}>
                        推論先の設定へ
                      </Button>
                    )}
                    {ctx.links?.grants && (
                      <Button variant="link" onClick={ctx.links.grants}>
                        個別委任の設定へ
                      </Button>
                    )}
                  </Alert>
                ) : (
                  <Select
                    label="推論先とモデル"
                    value={model}
                    options={models.map((m) => [
                      m.id,
                      `${destination(m)} ・ ${m.provider} ／ ${m.name}`,
                    ])}
                    onChange={(v) => {
                      if (
                        model &&
                        question &&
                        question !== fixed &&
                        !window.confirm("入力を破棄して推論先を変更しますか？")
                      )
                        return;
                      reset();
                      setLevel(undefined);
                      omit([]);
                      const target = models.find((m) => m.id === v);
                      if (
                        !seed &&
                        target &&
                        !target.legacy_health &&
                        !target.health_level
                      ) {
                        if (
                          !health?.results.some(
                            (r) => r.ref === source && r.synthetic,
                          )
                        )
                          setSource("");
                        if (
                          !health?.results.some(
                            (r) => r.ref === second && r.synthetic,
                          )
                        )
                          setSecond("");
                      }
                      retryOf(undefined);
                      requestTime(0);
                      setChoice({});
                      changeMaterials([]);
                      setPreviousTurn("");
                      setEarlier([]);
                      setModel(v);
                      if (model || seed) setQuestion(seed ? fixed : "");
                    }}
                  />
                )}
                {current && !planMode && (
                  <OutputChoice
                    generation={current.generation}
                    purpose={purpose}
                    value={choice}
                    on={setChoice}
                  />
                )}
              </fieldset>
            )}
            {assist !== undefined ? (
              <Button
                variant="secondary"
                onClick={() => {
                  setAssist(undefined);
                  focusInput();
                }}
              >
                質問に戻る
              </Button>
            ) : checking ? (
              <div className="ai-confirm">
                <Button
                  ref={cancel}
                  variant="secondary"
                  isDisabled={busy}
                  onClick={cancelReview}
                >
                  確認を取り消す
                </Button>
                <Button
                  isDisabled={
                    busy ||
                    (!!preview.items?.[0]?.materials && !consent) ||
                    !validTime(preview.timeout, preview.max_timeout)
                  }
                  onClick={send}
                >
                  {preview.http_usage === "standard"
                    ? "確認して平文で送信"
                    : (isManual || preview.health_level) &&
                        preview.deployment === "cloud"
                      ? "確認して Cloud に送信"
                      : "確認して送信"}
                </Button>
              </div>
            ) : terminal ? (
              <div className="ai-confirm">
                {models.some((m) => m.id !== model) && (
                  <details>
                    <summary>別のモデルで再分析</summary>
                    <small>
                      新しい推論です。元の回答や添付資料は引き継ぎません。送信先、開示範囲、費用を再確認します。
                    </small>
                    {models
                      .filter((m) => m.id !== model)
                      .map((m) => (
                        <Button
                          key={m.id}
                          variant="secondary"
                          isDisabled={busy}
                          onClick={() => reanalyze(m)}
                        >
                          {m.deployment === "cloud" ? "Cloud" : "Local"} ・{" "}
                          {m.provider} ／ {m.name}
                        </Button>
                      ))}
                  </details>
                )}
                {result?.state === "completed" && !stopped && (
                  <>
                    {groupMode && sentParts > evidencePage && (
                      <Button
                        variant="secondary"
                        isDisabled={busy}
                        onClick={() => continueChat(true, true)}
                      >
                        次の部分を確認（{evidencePage + 1} / {sentParts}）
                      </Button>
                    )}
                    {canTypeNext ? (
                      <div className="ai-followup">
                        <strong>追加質問</strong>
                        <MessageBar
                          displayMode={mode}
                          isCompact={compact}
                          aria-label="追加質問"
                          placeholder="続けて質問を入力してください"
                          value={nextText}
                          maxLength={2000}
                          hasAttachButton={false}
                          hasMicrophoneButton={false}
                          alwayShowSendButton
                          isDisabled={busy}
                          isSendButtonDisabled={busy || !nextText.trim()}
                          buttonProps={{
                            send: {
                              tooltipContent: "追加質問を確認",
                              props: {
                                "aria-label": "追加質問を確認",
                                children: "確認",
                              },
                            },
                          }}
                          onChange={(_, v) => setNextText(String(v))}
                          onSendMessage={() => {
                            if (nextText.trim() && !busy) continueChat(true);
                          }}
                        />
                        <small>
                          {nextText.length} / 2,000 文字 ・ Enter
                          で確認、Shift+Enter
                          で改行。前の発言や追加資料は自動送信しません。秘密情報・ログは入力しないでください。
                        </small>
                      </div>
                    ) : (
                      <small>追加質問には定型文を使います。</small>
                    )}
                    {groupMode && health?.planning && routes.length > 0 && (
                      <Button
                        variant="link"
                        isDisabled={busy}
                        onClick={() => {
                          continueChat(false);
                          setAssist({
                            type: "survey",
                            agent: true,
                            repeat: true,
                            text: nextText,
                          });
                        }}
                      >
                        追加調査を AI に相談
                      </Button>
                    )}
                    <Button
                      variant="secondary"
                      isDisabled={busy}
                      onClick={() => continueChat(false)}
                    >
                      {canInvestigate
                        ? "同じ行で追加質問"
                        : canTypeNext
                          ? "条件を編集"
                          : "追加質問を選ぶ"}
                    </Button>
                  </>
                )}
                <Button
                  isDisabled={busy}
                  onClick={() => {
                    reset();
                    retryOf(undefined);
                    requestTime(0);
                    setChoice({});
                    setEarlier([]);
                    setNextText("");
                    setChosen([]);
                    setFocusMode("auto");
                    propose(undefined);
                    setPending(undefined);
                    setIntent("");
                    setQuestion(
                      seed
                        ? health?.templates[investigation || seed.status] || ""
                        : "",
                    );
                    focusInput();
                  }}
                >
                  新しい質問
                </Button>
              </div>
            ) : (
              <>
                <MessageBar
                  displayMode={mode}
                  isCompact={compact}
                  aria-label="質問"
                  placeholder={
                    parent
                      ? "追加質問を入力してください"
                      : "質問を入力してください"
                  }
                  innerRef={questionRef}
                  isDisabled={
                    busy || running || (!planMode && !!current && !current.free)
                  }
                  maxLength={2000}
                  value={messageText}
                  hasAttachButton={false}
                  hasMicrophoneButton={false}
                  alwayShowSendButton
                  hasStopButton={running}
                  handleStopButton={stop}
                  isSendButtonDisabled={!ready || busy || running}
                  buttonProps={{
                    send: {
                      tooltipContent: confirmLabel,
                      props: {
                        "aria-label": confirmLabel,
                        children: "確認",
                      },
                    },
                    stop: {
                      tooltipContent: "生成停止",
                      props: {
                        "aria-label": "生成停止",
                        children: "停止",
                        isDisabled: busy || stopped,
                      },
                    },
                  }}
                  onChange={(_, v) => {
                    if (!customFollowup && !groupMode) reset();
                    else {
                      setPreview(undefined);
                      setConsent(false);
                      setError("");
                    }
                    setQuestion(String(v));
                  }}
                  onSendMessage={() => {
                    if (!ready || !drafting || busy) return;
                    if (planMode) consult();
                    else void review();
                  }}
                />
                <small>
                  {overPlanLimit && (
                    <strong role="alert">
                      計画用の質問を 512 文字以内にしてください。{" "}
                    </strong>
                  )}
                  {drafting &&
                    (planMode || current?.free) &&
                    (planMode
                      ? Array.from(messageText.normalize("NFKC")).length
                      : messageText.length) +
                      (planMode ? " / 512 文字 ・ " : " / 2,000 文字 ・ ")}
                  {running
                    ? "閉じても生成は停止しません。"
                    : planMode
                      ? "Enter で調査計画の確認へ進みます。秘密情報、IP、Config やログは入力しないでください。"
                      : groupFree
                        ? "Enter で確認、Shift+Enter で改行。秘密情報、IP、Config やログは入力しないでください。"
                        : "Enter で確認、Shift+Enter で改行。秘密情報、IP、機器名、Config やログは入力しないでください。"}
                </small>
              </>
            )}
            <small>
              AI
              生成の回答には誤りが含まれます。機器への接続・設定変更は行いません。
            </small>
          </div>
        </ChatbotFooter>
      </Chatbot>
    </div>
  );
}

function Elapsed({ started, timeout }: { started: number; timeout: number }) {
  const [seconds, set] = useState(0);
  useEffect(() => {
    const handle = setInterval(
      () => set(Math.floor((performance.now() - started) / 1000)),
      1000,
    );
    return () => clearInterval(handle);
  }, [started]);
  return (
    <p>
      <Spinner size="sm" aria-label="応答を待機中" />{" "}
      <WaitTimes elapsed={seconds} timeout={timeout} />
      <br />
      自動再送はしません。期限内はベルの通知から戻れます。
    </p>
  );
}

export function SelectionSummary({ summary }: { summary: any }) {
  if (!summary) return null;
  const comparison = summary.comparison;
  return (
    <section aria-label="判定の選択内訳">
      <strong>選択内訳（対象 ／ 選択 ／ 除外）</strong>
      {summary.counts.map(
        (
          counts: Record<
            string,
            { total: number; selected: number; excluded: number }
          >,
          i: number,
        ) => (
          <p key={i}>
            結果 {i + 1}　
            {Object.entries(counts)
              .map(
                ([status, c]) =>
                  `${status} ${c.total} ／ ${c.selected} ／ ${c.excluded}`,
              )
              .join(" ・ ")}
          </p>
        ),
      )}
      {comparison?.pairs && (
        <p>
          比較可能 {comparison.pairs} 組 ・ 結果 1 のみ {comparison.only_first}{" "}
          件 ・ 結果 2 のみ {comparison.only_second} 件 ・ 重複{" "}
          {comparison.ambiguous} 件。観測順は未確認です。
        </p>
      )}
    </section>
  );
}
