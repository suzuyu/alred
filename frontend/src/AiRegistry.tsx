import React, { useState } from "react";
import { Button, Label, Alert } from "@patternfly/react-core";
import { goals } from "./AiChat";
import {
  Row,
  Budget,
  usd,
  Box,
  Entries,
  Check,
  Field,
  Pick,
  Multi,
  names,
  when,
  stamp,
  useData,
  useManager,
} from "./AiFields";
const kinds: Record<string, string> = {
  ollama: "Ollama",
  splash: "Splash",
  litellm: "LiteLLM Proxy",
  openai: "OpenAI",
};
const caps: Record<string, string> = {
  daily: "日次",
  monthly: "月次",
  user_daily: "本人の日次",
  user_monthly: "本人の月次",
  budget: "累積費用",
  user_budget: "本人の累積費用",
};
type Editor = { v: Row; set: (v: Row) => void };
function Limits({
  v,
  set,
  policy,
  system = false,
}: Editor & { policy: Row; system?: boolean }) {
  const [person, choose] = useState("");
  const persons = names(policy.users, "username");
  const individual = v.limits.individual || {};
  const override = individual[person] || {};
  const limits = v.limits;
  const change = (k: string, x: any) =>
    set({ ...v, limits: { ...limits, [k]: x } });
  const cap =
    limits.health_level ??
    (system
      ? 1
      : v.deployment === "cloud" || (!v.deployment && policy.cloudModel)
        ? 0
        : 1);
  return (
    <>
      <Pick
        label="保存済み Health の開示上限"
        value={String(cap)}
        options={{
          0: "L0　合成データのみ",
          1: "L1　仮名・判定・件数",
          2: "L2　仮名・検査分類・実測値",
          3: "L3　実名・IF・対応するピア IP",
          4: "L4　実名・保存原本の抜粋・前の回答",
        }}
        on={(value) => change("health_level", Number(value))}
      />
      <small>
        システム、推論先、モデルの最も低い上限を適用します。新しい列や Cloud
        への開示は個別委任と毎回の確認が必要です。L4
        は対応する設定やログの抜粋を含みます。原本全体の転送は行いません。
      </small>
      <details>
        <summary>利用上限と同時実行</summary>
        <div className="am-stack">
          <p>
            日次・月次は入出力合計 tokens、費用は
            USD。すべての上位制限と本人枠を適用します。禁止は
            0、無制限はこの枠の追加制限なし。未設定は上位を継承します。
          </p>
          <div className="am-grid">
            {Object.entries(caps).map(([k, title]) => {
              const value = limits[k];
              const mode =
                value === null
                  ? "none"
                  : typeof value === "number"
                    ? value
                      ? "cap"
                      : "off"
                    : "inherit";
              return (
                <div className="am-stack" key={k}>
                  <Pick
                    label={title}
                    value={mode}
                    on={(x) =>
                      change(
                        k,
                        x === "cap"
                          ? k.endsWith("budget")
                            ? 1000000
                            : 1
                          : x === "off"
                            ? 0
                            : x === "none"
                              ? null
                              : "inherit",
                      )
                    }
                    options={{
                      ...(!system ? { inherit: "未設定" } : {}),
                      none: "無制限",
                      off: "禁止",
                      cap: "上限を指定",
                    }}
                  />
                  {mode === "cap" && k.endsWith("budget") && (
                    <Budget
                      label={title + "の上限（USD）"}
                      positive
                      value={value}
                      on={(x) => change(k, x)}
                    />
                  )}
                  {mode === "cap" && !k.endsWith("budget") && (
                    <Field
                      label={title + "の上限"}
                      type="number"
                      min={1}
                      required
                      value={value}
                      on={(x) => change(k, x)}
                    />
                  )}
                </div>
              );
            })}
            <Field
              label="推論数 / 分（RPM）"
              type="number"
              min={1}
              max={120}
              required
              value={limits.rpm}
              on={(x) => change("rpm", x)}
            />
            <Field
              label="同時推論数"
              type="number"
              min={1}
              max={4}
              required
              value={limits.concurrent}
              on={(x) => change("concurrent", x)}
            />
          </div>
          <strong>利用者ごとの追加制限</strong>
          <small>
            空欄は追加制限なし。共通の本人枠は引き続き適用されます。
          </small>
          <Pick
            label="制限する利用者"
            options={{ "": "選択してください", ...persons }}
            value={person}
            on={choose}
          />
          {person && (
            <div className="am-grid">
              {Object.entries({
                daily: "日次 tokens",
                monthly: "月次 tokens",
                budget: "累積 USD",
                rpm: "RPM",
                concurrent: "同時数",
              }).map(([key, name]) =>
                key === "budget" ? (
                  <Budget
                    key={person + key}
                    label={name}
                    optional
                    value={override[key]}
                    on={(x) =>
                      change("individual", {
                        ...individual,
                        [person]: { ...override, [key]: x },
                      })
                    }
                  />
                ) : (
                  <Field
                    key={key}
                    label={name}
                    type="number"
                    min={["rpm", "concurrent"].includes(key) ? 1 : 0}
                    value={override[key]}
                    on={(x) =>
                      change("individual", {
                        ...individual,
                        [person]: { ...override, [key]: x === "" ? null : x },
                      })
                    }
                  />
                ),
              )}
            </div>
          )}
          {Object.keys(individual).map((uid) => (
            <div key={uid} className="am-actions">
              <Button variant="link" onClick={() => choose(uid)}>
                {persons[uid] || uid} の追加制限
              </Button>
              <Button
                variant="link"
                isDanger
                onClick={() => {
                  const rest = { ...individual };
                  delete rest[uid];
                  change("individual", rest);
                }}
              >
                追加制限を解除
              </Button>
            </div>
          ))}
        </div>
      </details>
    </>
  );
}
function Audience({
  v,
  set,
  policy,
  child,
}: Editor & { policy: Row; child: boolean }) {
  const a = v.audience;
  const update = (key: string, x: any) =>
    set({ ...v, audience: { ...a, [key]: x } });
  return (
    <>
      <Pick
        label="利用者"
        value={a.mode}
        on={(x) =>
          set({ ...v, audience: { ...a, mode: x, users: [], groups: [] } })
        }
        options={{
          disabled: "利用禁止",
          ...(child ? { inherit: "推論先を継承" } : {}),
          all: "個別委任を受けた全員",
          selected: "利用者・グループを指定",
        }}
      />
      <div className="am-grid">
        {a.mode === "selected" && (
          <>
            <Multi
              title="利用者名"
              options={names(policy.users, "username")}
              values={a.users}
              on={(v) => update("users", v)}
            />
            <Multi
              title="グループ"
              options={names(policy.groups, "name")}
              values={a.groups}
              on={(v) => update("groups", v)}
            />
          </>
        )}
        <Multi
          title="対象 Project ID・空なら制限なし"
          options={Object.fromEntries(
            policy.projects.map((id: string) => [id, id]),
          )}
          values={a.projects}
          on={(v) => update("projects", v)}
        />
      </div>
      <Limits policy={policy} v={v} set={set} />
    </>
  );
}
export function Policy() {
  const { ask, navigate, project } = useManager();
  const policy = useData("ai/policy");
  const [edit, set] = useState<Row>();
  const [g, group] = useState<Row>();
  const [job, jobId] = useState("");
  const [digest, hash] = useState("");
  if (!policy) return null;
  const v = edit || policy;
  const validHistory = Object.entries({
    days: 365,
    questions: 1000,
    mib: 1024,
  }).every(
    ([key, max]) =>
      Number.isInteger(v.history[key]) &&
      v.history[key] >= 1 &&
      v.history[key] <= max,
  );
  return (
    <>
      <Box title="提供する機能">
        <p>
          初期状態は両方無効です。推論先とモデルを検証後、Project の owner
          が個別に委任します。MCP は内蔵推論を使用しません。
        </p>
        <Check
          label="AI Chat を許可"
          value={v.chat}
          on={(chat) => set({ ...v, chat })}
        />
        <Check
          label="自由質問での AI 調査計画を許可（Local の保存資料調査の委任が必要）"
          value={v.planning}
          on={(planning) => set({ ...v, planning })}
        />
        <Check
          label="会話の自動保存を許可（送信時に一時会話を選択可能）"
          value={v.auto_save}
          on={(auto_save) => set({ ...v, auto_save })}
        />
        {!policy.save_configured && (
          <p>
            旧環境または復元後のため手動保存です。自動保存する場合は許可して変更を確定してください。
          </p>
        )}
        <div className="am-grid">
          {(
            [
              ["days", "保存期間（日）", 365],
              ["questions", "本人ごとの質問数", 1000],
              ["mib", "本人ごとの容量（MiB）", 1024],
            ] as const
          ).map(([key, label, max]) => (
            <Field
              key={key}
              label={label}
              type="number"
              min={1}
              max={max}
              required
              value={v.history[key]}
              on={(x) =>
                set({ ...v, history: { ...v.history, [key]: Number(x) } })
              }
            />
          ))}
        </div>
        <p>
          期間は新しい保存分に適用します。委任期限を超えて保持しません。上限を下げても既存の会話は削除されません。
        </p>
        <Check
          label="参照専用 MCP を許可"
          value={v.mcp}
          on={(mcp) => set({ ...v, mcp })}
        />
        <div className="am-grid">
          <Budget
            key={policy.revision}
            label="システムの有料予算（USD）"
            value={v.budget}
            on={(budget) => set({ ...v, budget })}
          />
          <Pick
            label="PAT の最長期間"
            value={String(v.pat_days)}
            on={(x) => set({ ...v, pat_days: +x })}
            options={{
              0: "発行しない",
              7: "7 日",
              30: "30 日",
              90: "90 日",
              180: "180 日",
              365: "365 日",
            }}
          />
        </div>
        <p>
          有効な資格{" "}
          {policy.active_tokens.reduce((n: number, x: Row) => n + x.n, 0)}{" "}
          件。上限を短縮すると超過する PAT は失効します。システムの日月境界は
          UTC です。
        </p>
        <Limits policy={policy} v={v} set={set} system />
        {!validHistory && (
          <p role="alert">
            保存期間は 1～365 日、質問数は 1～1,000 件、容量は 1～1,024 MiB
            の整数で入力してください。
          </p>
        )}
        <div className="am-actions">
          <Button
            isDisabled={!validHistory}
            onClick={() =>
              ask({
                title: "提供条件の変更",
                impact:
                  "Chat " +
                  (v.chat ? "許可" : "停止") +
                  " / AI 調査計画 " +
                  (v.planning ? "許可" : "停止") +
                  " / MCP " +
                  (v.mcp ? "許可" : "停止") +
                  " / 予算 " +
                  usd(v.budget) +
                  " USD / Health L" +
                  (v.limits.health_level ?? 1) +
                  " / PAT " +
                  v.pat_days +
                  " 日。委任と利用上限を再評価します。開示上限の引き下げは即時に適用し、引き上げ時も個別委任を自動拡大しません。会話は" +
                  (v.auto_save ? "自動保存" : "手動保存") +
                  "、最長 " +
                  v.history.days +
                  " 日、" +
                  v.history.questions +
                  " 件、" +
                  v.history.mib +
                  " MiB です。",
                path: "ai/policy",
                rev: v.revision,
                body: {
                  chat: !!v.chat,
                  mcp: !!v.mcp,
                  budget: v.budget,
                  pat_days: v.pat_days,
                  auto_save: v.auto_save,
                  planning: v.planning,
                  history: v.history,
                  limits: v.limits,
                },
              })
            }
          >
            変更を確認
          </Button>
          <Button variant="link" onClick={() => navigate("ai-providers")}>
            推論先とモデルへ
          </Button>
          {policy.has_key && (
            <Button
              variant="secondary"
              onClick={() =>
                ask({
                  title: "暗号鍵の交換",
                  path: "ai/keys/rotate",
                  body: {},
                  rev: v.revision,
                  impact:
                    "保存会話と推論先資格を再暗号化します。旧鍵は運用者が別途保全してください。",
                })
              }
            >
              暗号鍵を交換
            </Button>
          )}
        </div>
      </Box>
      <Box title="利用者グループ">
        <Entries
          items={policy.groups}
          render={(x) => (
            <div className="am-header">
              <strong>
                {x.name} ・ {x.members.length} 人
              </strong>
              <Button variant="link" onClick={() => group(x)}>
                編集
              </Button>
            </div>
          )}
        />
        {g ? (
          <>
            <Field
              label="グループ名"
              value={g.name}
              on={(name) => group({ ...g, name })}
              required
            />
            <Multi
              title="メンバー"
              options={names(policy.users, "username")}
              values={g.members}
              on={(members) => group({ ...g, members })}
            />
            <div className="am-actions">
              <Button
                isDisabled={!g.name}
                onClick={() =>
                  ask({
                    title: "グループの保存",
                    impact:
                      g.name +
                      " の " +
                      g.members.length +
                      " 人に対して推論先の利用条件を再評価します。",
                    path: "ai/groups",
                    rev: g.revision || 0,
                    body: { id: g.id, name: g.name, members: g.members },
                  })
                }
              >
                保存を確認
              </Button>
              <Button variant="link" onClick={() => group(undefined)}>
                キャンセル
              </Button>
            </div>
          </>
        ) : (
          <Button
            variant="secondary"
            onClick={() => group({ name: "", members: [] })}
          >
            グループを追加
          </Button>
        )}
      </Box>
      {project && (
        <Box title="合成データの開示">
          <details>
            <summary>隔離環境の世代を登録・解除</summary>
            <div className="am-stack">
              <p>
                運用者が合成専用の許可リストに登録した世代だけが対象です。商用データは登録できません。
              </p>
              <Field label="保存結果 ID" value={job} on={jobId} />
              <Field label="成果物 SHA-256" value={digest} on={hash} />
              <div className="am-actions">
                {[false, true].map((remove) => (
                  <Button
                    key={String(remove)}
                    variant="secondary"
                    isDisabled={!job || !/^[a-f0-9]{64}$/.test(digest)}
                    onClick={() =>
                      ask({
                        title: remove ? "合成対象の解除" : "合成対象の登録",
                        impact:
                          "対象 " +
                          job +
                          "。" +
                          (remove
                            ? "既存の委任からも除きます。"
                            : "Cloud・MCP の個別委任候補になります。"),
                        path: "projects/" + project + "/ai/synthetic",
                        body: { job, generation: digest, remove },
                        rev: v.revision,
                        danger: remove,
                      })
                    }
                  >
                    {remove ? "解除" : "登録"}
                  </Button>
                ))}
              </div>
            </div>
          </details>
        </Box>
      )}
    </>
  );
}
const defaults = {
  limits: {
    daily: "inherit",
    monthly: "inherit",
    user_daily: "inherit",
    user_monthly: "inherit",
    budget: "inherit",
    user_budget: "inherit",
    rpm: 30,
    concurrent: 2,
  },
  audience: { mode: "disabled", users: [], groups: [], projects: [] },
};
function httpNetwork(url: string) {
  const match = /^http:\/\/([0-9.]+)(?::([1-9][0-9]{0,4}))?\/v1\/?$/.exec(url);
  if (!match || Number(match[2] || 80) > 65535) return "";
  const parts = match[1].split(".");
  if (
    parts.length !== 4 ||
    parts.some((p) => String(Number(p)) !== p || Number(p) > 255)
  )
    return "";
  const [a, b] = parts.map(Number);
  if (a === 127) return "loopback";
  if (a === 100 && b >= 64 && b <= 127) return "shared";
  return a === 10 ||
    (a === 172 && b >= 16 && b <= 31) ||
    (a === 192 && b === 168)
    ? "private"
    : "";
}
const route = {
  ...defaults,
  label: "",
  kind: "ollama",
  deployment: "local",
  api: "chat_completions_v1",
  base_url: "",
  http_approved: false,
  http_usage: "synthetic",
  ip: "",
  upstream: "",
  timezone: "Asia/Tokyo",
  retention: "unknown",
  isolated: false,
  fixed_route: false,
  credential_kind: "bearer",
  timeout: 180,
  max_timeout: 900,
  allow_extension: true,
};
const model = {
  ...defaults,
  name: "",
  version: "",
  context: 16384,
  output: 4096,
  input_limit: 8192,
  cloud_questions: false,
  prices: null,
  reasoning_effort: "default",
  tools: false,
  structured: false,
  free: false,
  purposes: [],
  rate: 0,
  price_version: "",
};
const questionPurposes = ["free", "help", "improve"];
function scaled(value: string) {
  if (!/^\d{1,9}(?:\.\d{1,6})?$/.test(value)) return NaN;
  const [whole, fraction = ""] = value.split(".");
  return Number(whole) * 1e6 + Number(fraction.padEnd(6, "0"));
}
function prices(v: Row) {
  if (!v.prices) return null;
  const input = scaled(v.prices.input),
    output = scaled(v.prices.output);
  const cached = v.prices.cached === "" ? null : scaled(v.prices.cached);
  return input > 0 &&
    output > 0 &&
    Math.max(input, output) <= 1e14 &&
    (cached === null || cached <= input)
    ? { input, output, cached }
    : null;
}
function ceiling(v: Row) {
  const p = prices(v);
  if (!p)
    return v.prices
      ? null
      : (Number(v.input_limit) + Number(v.output)) * v.rate;
  if (!Number.isSafeInteger(v.input_limit) || !Number.isSafeInteger(v.output))
    return null;
  return Number(
    (BigInt(v.input_limit || 0) * BigInt(p.input) +
      BigInt(v.output || 0) * BigInt(p.output) +
      999999n) /
      1000000n,
  );
}
function clean(entry: Row, child: boolean) {
  let src = entry.config || (child ? model : route);
  if (!child && entry.config) {
    src = {
      ...src,
      max_timeout: src.max_timeout ?? src.timeout,
      base_url: src.scheme + "://" + src.host + ":" + src.port + "/v1",
      http_approved: false,
    };
  }
  return Object.fromEntries(
    Object.keys(child ? model : route).map((k) => [
      k,
      src[k] ?? (child ? (model as Row)[k] : undefined),
    ]),
  );
}
function Settings({
  v,
  set,
  parent,
  policy,
}: Editor & { parent?: Row; policy: Row }) {
  const field = (
    key: string,
    title: string,
    hint?: string,
    min?: number,
    max?: number,
  ) => (
    <Field
      label={title}
      value={v[key]}
      required
      hint={hint}
      type={min === undefined ? "text" : "number"}
      min={min}
      max={max}
      on={(x) => set({ ...v, [key]: x })}
    />
  );
  const check = (key: string, label: string) => (
    <Check label={label} value={v[key]} on={(x) => set({ ...v, [key]: x })} />
  );
  const cloud = parent?.config.deployment === "cloud";
  const plain = parent
    ? parent.config.scheme === "http"
    : v.base_url.startsWith("http://");
  const standard = plain && (parent?.config ?? v).http_usage === "standard";
  const network = !parent && plain ? httpNetwork(v.base_url) : "";
  const context = parent?.config.contexts?.[v.name];
  const needed = Math.max(9216, Number(v.input_limit) + Number(v.output));
  const cost = parent ? ceiling(v) : null;
  const calls = v.tools ? 2 : 1;
  const purposes = Object.fromEntries(
    Object.entries(goals).filter(([key]) =>
      ["free", "help", "improve"].includes(key)
        ? cloud
          ? v.cloud_questions
          : v.free && (!plain || standard)
        : v.tools,
    ),
  );
  return (
    <>
      {parent ? (
        <>
          <p>
            {parent.config.label} ・{" "}
            {cloud ? "Cloud（質問の外部送信は個別許可）" : "Local"}
            。モデル一覧への掲載だけでは能力を確認できません。
          </p>
          <div className="am-grid">
            <Pick
              label="モデル名・alias"
              value={v.name}
              on={(name) =>
                set({
                  ...v,
                  name,
                  version:
                    !v.version ||
                    v.version === v.name ||
                    v.version === parent.config.revisions?.[v.name]
                      ? (parent.config.revisions?.[name] ?? name)
                      : v.version,
                  output:
                    !v.name && v.output === 4096
                      ? Math.min(
                          4096,
                          Math.max(
                            1024,
                            (parent.config.contexts?.[name] ?? 16384) -
                              v.input_limit,
                          ),
                        )
                      : v.output,
                  context: Math.min(
                    16384,
                    parent.config.contexts?.[name] ?? 16384,
                  ),
                })
              }
              options={{
                "": "接続確認の候補から選択",
                ...Object.fromEntries(
                  parent.config.candidates.map((n: string) => [
                    n,
                    n +
                      (parent.config.contexts[n]
                        ? " ・ " + parent.config.contexts[n] + " tokens"
                        : ""),
                  ]),
                ),
              }}
            />
            {field(
              "version",
              "モデルのバージョン（管理用）",
              "選択時に通知された版またはモデル名を入力します。必要なら修正してください。API にはモデル名・alias を送ります。",
            )}
            {field(
              "context",
              "コンテキスト長",
              "必要長 " +
                needed.toLocaleString("ja-JP") +
                " 以上" +
                (context
                  ? " ・ 通知値 " + context
                  : "。実際の設定値を確認してください。"),
              needed,
              context,
            )}
            {field(
              "input_limit",
              "最大入力 tokens",
              "予約枠 8,192～65,536。質問の文字数制限は変わりません。",
              8192,
              65536,
            )}
            {v.tools && Number(v.input_limit) < 12288 && (
              <div>
                <Button
                  variant="link"
                  isInline
                  isDisabled={Number(v.context) < 12288 + Number(v.output)}
                  onClick={() => set({ ...v, input_limit: 12288 })}
                >
                  比較調査向けに最大入力を 12,288 にする
                </Button>
                <p>
                  必要なコンテキスト長は{" "}
                  {(12288 + Number(v.output)).toLocaleString("ja-JP")}{" "}
                  以上です。 予約量が増えます。段階調査では最大 5
                  回分の利用枠を確認してください。
                </p>
              </div>
            )}
            {field(
              "output",
              "最大出力 tokens",
              "上限 32,768。推論用 tokens を含みます。Chat はこの範囲で質問ごとに選べます。",
              1,
              32768,
            )}
            {parent.config.kind === "openai" && (
              <div>
                <Pick
                  label="推論強度"
                  value={v.reasoning_effort}
                  on={(reasoning_effort) => set({ ...v, reasoning_effort })}
                  options={{
                    default: "指定しない",
                    low: "low",
                    medium: "medium",
                    high: "high",
                    xhigh: "xhigh",
                    max: "max",
                  }}
                />
                <small>
                  対応を確認した値だけを指定してください。非対応の場合は要求が拒否されます。
                </small>
              </div>
            )}
            {!cloud && parent.config.kind === "splash" && (
              <Pick
                label="Thinking"
                value={v.reasoning_effort}
                on={(reasoning_effort) => set({ ...v, reasoning_effort })}
                options={{
                  default: "自動（調査・自由質問・使い方はオフを要求）",
                  none: "オフを要求（reasoning_effort: none）",
                }}
              />
            )}
            {cloud && (
              <Pick
                label="料金の指定"
                value={v.prices ? "split" : "flat"}
                on={(mode) =>
                  set({
                    ...v,
                    prices:
                      mode === "split"
                        ? { input: "", output: "", cached: "" }
                        : null,
                    rate: 0,
                  })
                }
                options={{
                  split: "入力・出力別（USD / 100 万 tokens）",
                  flat: "一律上限（従来方式）",
                }}
              />
            )}
            {cloud && v.prices
              ? Object.entries({
                  input: "入力単価",
                  output: "出力単価",
                  cached: "キャッシュ入力単価",
                }).map(([k, label]) => (
                  <Field
                    key={k}
                    label={label}
                    required={k !== "cached"}
                    value={v.prices[k]}
                    hint={
                      k === "cached"
                        ? "任意。空欄・利用量の通知なしは入力単価で計算。"
                        : "契約料金表の USD / 100 万 tokens。小数 6 桁まで。"
                    }
                    on={(x) => set({ ...v, prices: { ...v.prices, [k]: x } })}
                  />
                ))
              : field(
                  "rate",
                  "上限単価（USD / 100 万 tokens）",
                  cloud
                    ? "入力・出力の高い方を整数に切り上げます。"
                    : "Local は 0",
                  cloud ? 1 : 0,
                  cloud ? 1e8 : 0,
                )}
            <Field
              label="料金版"
              value={v.price_version}
              placeholder="自動採番"
              hint="料金表を識別する任意の名前です。空欄または単価だけを変更すると自動採番します。"
              on={(price_version) => set({ ...v, price_version })}
            />
          </div>
          <p>
            {cloud &&
              (cost === null
                ? "入力と出力は正の単価、キャッシュは 0 以上かつ入力単価以下を指定してください。"
                : "予約額は 1 回最大 " +
                  usd(cost) +
                  " USD、最大 " +
                  calls +
                  " 回で " +
                  usd(calls * cost) +
                  " USD です。")}
            {cloud &&
              v.prices &&
              "例　契約が入力 2 USD、出力 10 USD / 100 万 tokens の場合は 2 と 10 を入力します。"}
            {cloud &&
              "自由質問・資料相談は 1 回です。Tool Calling を使う合成試験や Health では最大 2 回分の枠が必要です。"}
            入力上限 {Number(v.input_limit).toLocaleString("ja-JP")}{" "}
            と出力を合わせ、1 回あたり最大{" "}
            {(Number(v.input_limit) + Number(v.output)).toLocaleString("ja-JP")}{" "}
            tokens を予約します。 最大 {calls} 回で合計{" "}
            {(
              (Number(v.input_limit) + Number(v.output)) *
              calls
            ).toLocaleString("ja-JP")}{" "}
            tokens、制限時間は全体で {parent.config.timeout}{" "}
            秒です。出力を増やす際は残り枠と推論先の制限時間を確認してください。
          </p>
          <small>
            Chat の既定は調査 2,048、自由質問・使い方 4,096、設定改善・状態確認
            8,192、異常調査・比較 16,384 tokens とモデル上限の小さい方です。
          </small>
          {parent.config.kind === "splash" && (
            <p>
              Thinking
              の指定はモデルやサーバー設定により無効な場合があります。マニュアル相談の補助試験で終了理由を確認できます。
            </p>
          )}
          {v.context < needed && !(context < 9216) && (
            <Alert
              isInline
              variant="warning"
              title="入力と出力の合計がコンテキスト長を超えています。最大出力を下げるか、実際の推論先の設定を確認してください。"
            />
          )}
          {context < 9216 && (
            <Alert
              isInline
              variant="warning"
              title="通知された文脈長が不足しています。推論先の設定変更後に接続確認をやり直してください。"
            />
          )}
          {plain && !standard && (
            <Alert
              isInline
              variant="warning"
              title="この推論先は合成試験と許可済みの合成 Health 専用です。自由文は送信できません。"
            />
          )}
          <Check
            label="Tool Calling を使用（Health に必須）"
            value={v.tools}
            on={(tools) =>
              set({
                ...v,
                tools,
                purposes: v.purposes.filter(
                  (p: string) =>
                    tools || ["free", "help", "improve"].includes(p),
                ),
              })
            }
          />
          {check("structured", "JSON Schema 対応（未対応でも応答を検証）")}
          {standard && (
            <Alert
              isInline
              variant="warning"
              title="Local HTTP（平文・通常利用）"
            >
              有効化には「自由文を許可」と質問の目的が必要です。設定後に合成試験を行ってください。
            </Alert>
          )}
          {cloud && (
            <>
              <Check
                label="Cloud への質問を許可"
                value={v.cloud_questions}
                on={(cloud_questions) =>
                  set({
                    ...v,
                    cloud_questions,
                    purposes: v.purposes.filter(
                      (p: string) =>
                        cloud_questions || !questionPurposes.includes(p),
                    ),
                  })
                }
              />
              <p>
                「自由に質問」は質問のみ、「alred
                の使い方」「設定を改善」は質問と公開抜粋を送ります。Health
                の実データは開示上限と別の委任が必要です。質問を許可する場合は目的を選び、有効化後に
                Project 全体で期限付きの個別委任を設定してください。
              </p>
            </>
          )}
          {!cloud && (!plain || standard) && (
            <Check
              label="自由文を許可（マニュアル相談に必須）"
              value={v.free}
              on={(free) =>
                set({
                  ...v,
                  free,
                  purposes: v.purposes.filter(
                    (p: string) =>
                      free || !["free", "help", "improve"].includes(p),
                  ),
                })
              }
            />
          )}
          {!cloud && !v.purposes.length && (
            <p>
              目的を選ばずに保存すると合成試験専用になります。有効化するには質問の目的を設定してください。
            </p>
          )}
          {Object.keys(purposes).length > 0 && (
            <Multi
              title="質問の目的"
              options={purposes}
              values={v.purposes}
              on={(purposes) => set({ ...v, purposes })}
            />
          )}
        </>
      ) : (
        <>
          <div className="am-grid">
            {field("label", "推論先名")}
            <Pick
              label="推論基盤"
              value={v.kind}
              on={(kind) =>
                set({
                  ...route,
                  label: v.label,
                  kind,
                  ...(kind === "litellm"
                    ? { credential_kind: "virtual" }
                    : kind === "openai"
                      ? {
                          base_url: "https://api.openai.com/v1",
                          ip: null,
                          upstream: "openai",
                          deployment: "cloud",
                          timeout: 90,
                          max_timeout: 300,
                          api: "responses_v1",
                        }
                      : {}),
                })
              }
              options={kinds}
            />
            {v.kind === "litellm" ? (
              <Pick
                label="実際の推論先の区分"
                value={v.deployment}
                options={{ local: "Local", cloud: "Cloud" }}
                on={(deployment) =>
                  set({
                    ...v,
                    deployment,
                    http_usage: "synthetic",
                    timeout: deployment === "cloud" ? 90 : 180,
                    max_timeout: deployment === "cloud" ? 300 : 900,
                    http_approved: false,
                    isolated: false,
                    fixed_route: false,
                  })
                }
              />
            ) : (
              <p>
                {v.deployment === "local" ? "Local" : "Cloud"} ・ {v.api}
              </p>
            )}
            {v.kind === "openai" ? (
              <>
                <p>
                  Base URL（固定）
                  <br />
                  {v.base_url}
                </p>
                <Pick
                  label="接続方式"
                  value={v.ip == null ? "dns" : "fixed"}
                  on={(mode) =>
                    set({
                      ...v,
                      ip: mode === "dns" ? null : "",
                      fixed_route: false,
                    })
                  }
                  options={{ dns: "DNS 自動解決（推奨）", fixed: "固定 IPv4" }}
                />
                {v.ip == null && (
                  <p>
                    接続のたびにサーバーが公式ホストの公開 IPv4 を確認します。IP
                    の入力は不要です。
                  </p>
                )}
              </>
            ) : (
              <Field
                label="Base URL"
                required
                value={v.base_url}
                hint={
                  v.deployment === "local"
                    ? "https://ホスト名/v1 または閉域用 http://固定IPv4:ポート/v1"
                    : "https://ホスト名/v1（Cloud は HTTPS 必須）"
                }
                on={(base_url) =>
                  set({
                    ...v,
                    base_url,
                    http_approved: false,
                    http_usage: "synthetic",
                  })
                }
              />
            )}
            {!plain &&
              (v.kind !== "openai" || v.ip != null) &&
              field(
                "ip",
                "固定 IPv4",
                v.kind === "openai"
                  ? "公式接続先の公開 IP"
                  : "接続先を固定し、証明書はホスト名で照合",
              )}
            {["splash", "ollama"].includes(v.kind) ? (
              <Pick
                label="認証方式"
                value={v.credential_kind}
                options={{ bearer: "Bearer", none: "認証なし（閉域のみ）" }}
                on={(credential_kind) =>
                  set({ ...v, credential_kind, http_approved: false })
                }
              />
            ) : (
              <p>
                認証方式　{v.kind === "litellm" ? "専用 Virtual Key" : "Bearer"}
              </p>
            )}
            <Field
              label="実際の推論先"
              required
              value={v.upstream}
              hint="固定経路の管理名（英数字で開始）。モデル ID は接続確認後に選択します。"
              on={(upstream) => set({ ...v, upstream, http_approved: false })}
            />
            {field(
              "timeout",
              "タイムアウト（秒）",
              v.deployment === "local"
                ? "Local は 1～1,800 秒（既定 180 秒）。Tool 往復を含む合計。自動再送なし"
                : "Cloud は 1～1,800 秒（既定 90 秒）。Tool 往復を含む合計。自動再送なし",
              1,
              1800,
            )}
            {field(
              "max_timeout",
              "利用者の最大推論時間（秒）",
              "既定のタイムアウト以上、1,800 秒以下",
              v.timeout,
              1800,
            )}
            {check("allow_extension", "AI Chat の実行中に延長を許可")}
            {field("timezone", "日・月の境界", "IANA タイムゾーン")}
            <Pick
              label="データ保持"
              value={v.retention}
              on={(retention) => set({ ...v, retention })}
              options={{
                unknown: "未確認",
                none: "保持なし",
                approved: "保持条件を承認済み",
              }}
            />
          </div>
          {plain &&
            (v.deployment === "cloud" ? (
              <Alert
                isInline
                variant="danger"
                title="Cloud は HTTPS を指定してください。"
              />
            ) : (
              <>
                <Alert
                  isInline
                  variant="warning"
                  title="HTTP は平文です。資格・質問・回答の盗聴や改ざんのおそれがあります。閉域でのみ使用してください。"
                />
                {!network && (
                  <Alert
                    isInline
                    variant="danger"
                    title="HTTP は固定 IPv4 の 10.0.0.0/8、172.16.0.0/12、192.168.0.0/16、100.64.0.0/10、127.0.0.0/8 で /v1 を指定してください。"
                  />
                )}
                {network === "loopback" && (
                  <p>
                    接続元は alred サーバーです。Web と worker
                    の実行環境で、指定した IP
                    とポートに同じ推論サービスが待ち受けていることを確認してください。
                  </p>
                )}
                {network === "shared" && (
                  <p>
                    共有アドレスです。通信事業者や VPN
                    の経路も確認してください。
                  </p>
                )}
                <Pick
                  label="HTTP の利用範囲"
                  value={standard ? "standard" : "synthetic"}
                  options={{
                    synthetic: "合成試験・合成結果のみ",
                    standard: "閉域で通常利用を許可",
                  }}
                  on={(http_usage) =>
                    set({ ...v, http_usage, http_approved: false })
                  }
                />
                {standard ? (
                  <p>
                    {v.credential_kind === "none"
                      ? "通常利用には認証が必要です。認証方式で Bearer を選択してください。"
                      : "有効期限付きの専用キーを使用してください。保存時に経路と平文リスクを確認します。"}
                  </p>
                ) : (
                  check(
                    "http_approved",
                    "この宛先で合成データに限り HTTP を許可する",
                  )
                )}
              </>
            ))}
          {v.kind === "litellm" && (
            <Alert
              isInline
              variant="warning"
              title="専用 Virtual Key のみ。Master Key 禁止。負荷分散・fallback・再試行・外部ログ・キャッシュを停止してください。"
            />
          )}
          {check(
            "fixed_route",
            v.kind === "openai" && v.ip == null
              ? "公式ホストへの HTTPS 接続と、自動転送・再試行・外部連携がないことを確認済み"
              : "経路を固定し、自動転送・再試行・外部連携がないことを確認済み",
          )}
          {v.deployment === "local" &&
            !standard &&
            check("isolated", "実際の推論先を含む全経路が閉域で外部転送なし")}
        </>
      )}
      <Audience
        child={!!parent}
        policy={{ ...policy, cloudModel: cloud }}
        v={v}
        set={set}
      />
    </>
  );
}

function audienceSummary(a: Row) {
  const modes: Record<string, string> = {
    disabled: "利用禁止",
    inherit: "推論先を継承",
    all: "個別委任を受けた全員",
    selected:
      "指定ユーザー " +
      a.users.length +
      " 人・グループ " +
      a.groups.length +
      " 件",
  };
  return (
    modes[a.mode] +
    (a.projects.length ? "（指定 Project " + a.projects.length + " 件）" : "")
  );
}

function Item({
  row,
  items,
  provider,
  canTest,
  edit,
}: {
  row: Row;
  items: Row[];
  provider?: Row;
  canTest: boolean;
  edit: (r: Row) => void;
}) {
  const { ask, usage, opened, access, navigate } = useManager();
  const [date, set] = useState("");
  const v = row.config,
    credential = row.credential;
  const child = row.type === "model";
  const parent = provider?.config;
  const anonymous = v?.credential_kind === "none";
  const name = v?.name || v?.label || row.id;
  const target = child ? "モデル" : "推論先";
  const path = "ai/" + row.type + "s/" + row.id + "/",
    rev = row.revision;
  const impact = child
    ? "対象モデルの利用可否を変更します。"
    : "配下のモデル " +
      row.dependents +
      " 件も変更の影響を受けます。資格・設定の変更後は再検証が必要です。";
  const command = (action: string, label: string, disabled = false) => (
    <Button
      variant={
        action === "enable" || action === "verify" ? "primary" : "secondary"
      }
      isDisabled={disabled}
      isDanger={action === "delete"}
      onClick={() =>
        ask({
          title: label,
          impact: name + (child ? " ・ " + v?.version : "") + " ・ " + impact,
          path: path + "state",
          body: { action },
          rev,
          proof:
            action === "verify" ? (child ? "model" : "provider") : undefined,
          danger: action === "delete" || action === "disable",
        })
      }
    >
      {label}
    </Button>
  );
  const needsKey = !child && !anonymous && (!credential || credential.expired);
  const routePending =
    !child &&
    v &&
    (!v.fixed_route ||
      v.retention === "unknown" ||
      (v.deployment === "local" && !v.isolated));
  const cloud = (child ? parent : v)?.deployment === "cloud";
  const estimate = row.cloud_test;
  const testBlocked = !canTest
    ? "「利用制限・開示」で AI Chat を許可してください。"
    : provider?.credential?.expired
      ? "推論先の API Key を更新してください。"
      : !parent?.checked_at
        ? "推論先で接続確認を行ってください。"
        : !parent.candidates.includes(v?.name)
          ? "候補にこのモデルがありません。接続確認とモデル設定を見直してください。"
          : cloud && child && !estimate && !row.enabled
            ? "認証情報と接続確認を見直してください。"
            : "";
  const standard = (child ? parent : v)?.http_usage === "standard";
  const report = row.diagnostic;
  const insufficientBudget =
    estimate && estimate.max_cost > row.remaining_budget;
  const budgetWarning = insufficientBudget
    ? "合成試験の最大予約額 " +
      usd(estimate.max_cost) +
      " USD に対し、システムの残りは " +
      usd(row.remaining_budget) +
      " USD です。「利用制限・開示」の有料予算と保留額を確認し、再読み込みしてください。"
    : "";
  const reviewLabel = "検証結果を確認して有効化";

  function status(): [string, string] {
    if (row.state === "blocked_http")
      return [
        "通信停止",
        "HTTP の宛先または設定が許可条件を満たしません。「詳細と操作」→「編集」で HTTPS または許可範囲の固定 IPv4 を設定してください。",
      ];
    if (!v) return ["再登録待ち", "旧形式。再登録が必要です。"];
    if (needsKey)
      return credential
        ? ["API Key 期限切れ", "「詳細と操作」で API Key を更新してください。"]
        : [
            "API Key 登録待ち",
            "「詳細と操作」で API Key と有効期限を登録してください。",
          ];
    if (routePending)
      return [
        "経路確認待ち",
        "「詳細と操作」から編集し、経路と保持条件を確認してください。",
      ];
    if (child && provider?.credential?.expired)
      return ["API Key 期限切れ", "推論先で API Key を更新してください。"];
    if (child && !parent?.checked_at)
      return [
        "接続確認待ち",
        "推論先で「接続確認・候補取得」を実行してください。",
      ];
    if (child && !parent?.candidates.includes(v.name))
      return [
        "モデル候補なし",
        "推論先のモデル一覧と登録したモデル名を確認してください。",
      ];
    if (row.enabled)
      return [
        "有効",
        v.audience.mode === "disabled" || parent?.audience.mode === "disabled"
          ? "「利用者」が「利用禁止」です。推論先とモデルの利用者設定を確認してください。"
          : child
            ? "「IAM と管理」→「AI 個別委任」で対象の利用者と範囲を確認してください。"
            : "続いて利用するモデルの検証と有効化を確認してください。",
      ];
    if (v.verified)
      return [
        "検証済み",
        "検証記録を登録しました。「" + target + "を有効化」を押してください。",
      ];
    if (child) {
      if (standard && !v.free)
        return [
          "モデル設定待ち",
          "「詳細と操作」→「編集」で自由文と質問の目的を設定し、合成試験を実行してください。",
        ];
      if (!v.purposes.length)
        return [
          "合成試験専用",
          "通常利用するには編集で質問の目的を設定してください。",
        ];
      return report && !testBlocked
        ? [
            "有効化待ち",
            "合成試験に成功しました。「" + reviewLabel + "」に進んでください。",
          ]
        : [
            "合成試験待ち",
            testBlocked ||
              budgetWarning ||
              "現在の設定で利用できる成功記録がありません。更新前の試験は引き継げません。未送信または前回の結果を確認済みなら「合成試験を実行」を押してください。",
          ];
    } else {
      if (!v.checked_at)
        return [
          "接続確認待ち",
          "「接続確認・候補取得」でモデル候補を取得してください。",
        ];
      if (!row.dependents)
        return [
          "モデル登録待ち",
          "接続確認済みです。「モデルを追加」で候補から選択してください。",
        ];
      return [
        "モデルから有効化",
        "利用するモデルで合成試験と確認を行うと、この推論先も同時に有効になります。",
      ];
    }
  }
  const [stage, reason] = status();
  const verificationBlocked = child
    ? !provider?.enabled ||
      !!provider?.credential?.expired ||
      !parent?.candidates.includes(v?.name)
    : !v?.checked_at || !!needsKey || !!routePending;
  return (
    <Box>
      <div className="am-header">
        <strong>
          {name} {child && v?.version}
        </strong>
        <Label color={stage === "有効" ? "green" : "grey"}>{stage}</Label>
      </div>
      {v && (
        <p>
          {child
            ? v.purposes
                .map((k: keyof typeof goals) => goals[k])
                .join(" ・ ") || "質問の目的は未設定です。"
            : [
                kinds[v.kind],
                v.deployment === "local" ? "Local" : "Cloud",
                v.api,
                v.scheme.toUpperCase(),
                v.host + ":" + v.port,
                "経路 " + v.upstream,
              ].join(" ・ ")}
        </p>
      )}
      <small>{reason}</small>
      {v && !row.enabled && v.audience.mode === "disabled" && (
        <small>
          利用者は「利用禁止」です。委任する場合は検証前に「詳細と操作」→「編集」で利用者を設定してください。
        </small>
      )}
      {!child && standard && (
        <small>
          Local
          HTTP（平文・通常利用）です。通常利用には対象モデルごとの個別委任が必要です。
        </small>
      )}
      {!child && v?.scheme === "http" && !standard && (
        <small>
          合成専用で有効化しても、許可済みの合成 Health
          と定型質問に限られます。保存判定や自由文を送るには、HTTPS
          または「編集」で閉域の通常利用を設定してください。
        </small>
      )}
      {v &&
        !row.enabled &&
        v.verified &&
        !standard &&
        (!child || v.purposes.length > 0) &&
        (child || !!v.checked_at) &&
        command("enable", target + "を有効化", verificationBlocked)}
      {child &&
        provider &&
        parent &&
        v?.purposes.length > 0 &&
        !row.enabled &&
        report &&
        (!standard || v.free) &&
        !testBlocked && (
          <Button
            onClick={() =>
              ask({
                title: provider.enabled
                  ? "モデルを有効化"
                  : "推論先とモデルを有効化",
                standardHttp: standard,
                cloud,
                path: path + "activate",
                rev,
                body: {
                  provider_revision: provider.revision,
                  test_id: report.id,
                },
                impact:
                  (provider.enabled
                    ? "有効な推論先は変更せず、このモデルを有効にします。"
                    : "この推論先と選択したモデルだけを有効にします。") +
                  "個別委任は変更しません。" +
                  (standard
                    ? "通常利用 ・ " +
                      parent.credential_kind +
                      " ・ 下記の宛先とデータ保持条件を再確認してください。"
                    : "") +
                  (parent.scheme === "http" && !standard
                    ? "HTTP は平文です。許可済みの合成 Health と定型質問に限られます。"
                    : ""),
                activation: [
                  [
                    "推論先",
                    parent.label +
                      " ・ " +
                      parent.scheme.toUpperCase() +
                      " ・ " +
                      parent.host +
                      ":" +
                      parent.port +
                      " → " +
                      parent.upstream,
                  ],
                  [
                    "認証・データ保持",
                    (parent.credential_kind === "none"
                      ? "認証なし"
                      : parent.credential_kind === "virtual"
                        ? "Virtual Key"
                        : "Bearer") +
                      " ・ " +
                      (parent.retention === "none"
                        ? "保持なし"
                        : "保持条件を承認済み"),
                  ],
                  ["モデル", name + " ・ " + v.version],
                  ...(cloud
                    ? [
                        [
                          "Cloud の利用条件",
                          "料金版 " +
                            v.price_version +
                            " ・ " +
                            (v.cloud_questions
                              ? "質問は期限付きのモデル別委任後に利用可能"
                              : "自由質問なし。保存済み Health は別途委任"),
                        ] as [string, string],
                      ]
                    : []),
                  [
                    "質問の目的",
                    v.purposes
                      .map((k: keyof typeof goals) => goals[k])
                      .join(" ・ "),
                  ],
                  [
                    "利用者",
                    "推論先 " +
                      audienceSummary(parent.audience) +
                      " ／ モデル " +
                      audienceSummary(v.audience),
                  ],
                  [
                    "接続確認",
                    when(parent.checked_at) + " ・ モデル候補に一致",
                  ],
                  [
                    "合成試験",
                    when(report.at) +
                      " ・ 推論 " +
                      report.calls +
                      " 回 ・ " +
                      (report.tools ? "Tool 往復成功 ・ " : "") +
                      (report.structured ? "JSON Schema 指定 ・ " : "") +
                      "JSON と引用を確認済み",
                  ],
                ],
              })
            }
          >
            {reviewLabel}
          </Button>
        )}
      {child &&
        !!row.enabled &&
        access?.owner &&
        v?.audience.mode !== "disabled" &&
        parent?.audience.mode !== "disabled" && (
          <Button variant="link" onClick={() => navigate("ai-grants")}>
            AI 個別委任へ
          </Button>
        )}
      {!child && v && (
        <small>
          推論上限 {v.timeout} 秒（最大 {v.max_timeout ?? v.timeout} 秒・
          {v.allow_extension ? "延長可" : "延長不可"}） ・ 候補{" "}
          {v.candidates.length} 件 ・{" "}
          {anonymous
            ? "認証なし"
            : credential
              ? credential.expired
                ? "API Key 期限切れ"
                : "API Key 登録済み"
              : "API Key 未登録"}
        </small>
      )}
      {!child && v && !row.enabled && (
        <Button
          variant={v.checked_at ? "secondary" : "primary"}
          isDisabled={needsKey || routePending}
          onClick={() =>
            ask({
              title: "接続確認",
              impact:
                v.scheme.toUpperCase() +
                " で " +
                v.host +
                ":" +
                v.port +
                (anonymous
                  ? " に認証なしで"
                  : v.scheme === "http"
                    ? " に資格を平文で送り"
                    : " に資格を送り") +
                " GET /v1/models を実行します。推論は行いません。既存の検証状態は解除されます。",
              rev,
              path: path + "probe",
              body: {},
            })
          }
        >
          接続確認・候補取得
        </Button>
      )}
      {child &&
        v &&
        parent?.deployment === "local" &&
        (row.enabled || v.tools) && (
          <Button
            variant="secondary"
            isDisabled={!!testBlocked}
            onClick={() =>
              ask({
                title: "マニュアル相談の補助試験",
                testTimeout: parent.timeout,
                testMaximum: parent.max_timeout ?? parent.timeout,
                nextStep: "有効化の判定と委任は変更していません。",
                path: path + "test",
                rev,
                body: { scenario: "manual" },
                impact:
                  parent.label +
                  " ／ " +
                  name +
                  " ・ " +
                  (parent.scheme === "http"
                    ? "HTTP（資格・本文は平文）"
                    : "HTTPS") +
                  " で架空のマニュアルと固定質問を送信します。Tool なしで推論 1 回、最大 " +
                  ((v.input_limit ?? 8192) + v.output) +
                  " tokens ・ 上限 " +
                  parent.timeout +
                  " 秒。利用枠を消費します。有効化には通常の合成試験が必要です。",
              })
            }
          >
            マニュアル相談の補助試験
          </Button>
        )}
      {!testBlocked && budgetWarning && reason !== budgetWarning && (
        <small>{budgetWarning}</small>
      )}
      {child && v && !row.enabled && parent && (
        <Button
          variant="secondary"
          isDisabled={!!testBlocked || !!insufficientBudget}
          onClick={() =>
            ask({
              title: "合成試験",
              cloud,
              testTimeout: parent.timeout,
              testMaximum: parent.max_timeout ?? parent.timeout,
              nextStep:
                !v.purposes.length || (standard && !v.free)
                  ? "試験専用モデルです。質問の目的と自由文の設定を確認し、変更後に再試験してください。"
                  : "次は「" +
                    name +
                    "」で「" +
                    reviewLabel +
                    "」を押してください。",
              path: path + "test",
              rev,
              body: cloud ? { cloud_test: estimate } : {},
              impact:
                parent.label +
                " ／ " +
                name +
                " ・ " +
                (parent.scheme === "http"
                  ? "HTTP（資格・本文は平文）"
                  : cloud
                    ? "Cloud HTTPS " +
                      parent.host +
                      ":" +
                      parent.port +
                      " → " +
                      parent.upstream +
                      " ・ " +
                      (parent.retention === "none"
                        ? "保持なし"
                        : "保持条件を承認済み")
                    : "HTTPS") +
                (cloud
                  ? "。送信内容は" +
                    (v.tools
                      ? "架空の判定と固定質問"
                      : "架空のマニュアルと固定質問") +
                    "です。"
                  : " で固定の合成データを送信します。") +
                (cloud
                  ? "最大予約額 " +
                    usd(estimate.max_cost) +
                    " USD ・ 料金版 " +
                    v.price_version +
                    "。"
                  : "") +
                (v.tools
                  ? "Tool Calling を含む最大 2 回"
                  : "マニュアル相談形式 1 回") +
                "、" +
                (v.structured ? "JSON Schema 指定あり" : "JSON 応答を検証") +
                "。最大 " +
                (cloud
                  ? estimate.max_tokens
                  : ((v.input_limit ?? 8192) + v.output) * (v.tools ? 2 : 1)
                ).toLocaleString("ja-JP") +
                " tokens ・ 上限 " +
                parent.timeout +
                " 秒。実際に推論し、以前のモデル検証を解除します。試験結果を記録します。有効化は別操作です。",
            })
          }
        >
          合成試験を実行
        </Button>
      )}
      {child &&
        v &&
        !row.enabled &&
        parent &&
        reason !== testBlocked &&
        testBlocked && <small>{testBlocked}</small>}
      <details open={opened === row.id}>
        <summary aria-label={name + " の詳細と操作"}>詳細と操作</summary>
        <div className="am-stack">
          <small>
            ID {row.id} ・ 版 {rev}
          </small>
          {v && (
            <p>
              {child
                ? "最大出力 " +
                  v.output +
                  " / " +
                  v.context +
                  " tokens ・ " +
                  (parent?.kind === "splash"
                    ? v.reasoning_effort === "none"
                      ? "Thinking オフを要求 ・ "
                      : "Thinking は質問の用途に合わせて自動選択 ・ "
                    : "") +
                  (v.prices
                    ? "入力 " +
                      v.prices.input / 1e6 +
                      " ／ 出力 " +
                      v.prices.output / 1e6 +
                      " ／ キャッシュ " +
                      (v.prices.cached ?? v.prices.input) / 1e6 +
                      " USD / 100 万 tokens"
                    : v.rate + " USD / 100 万 tokens") +
                  " ・ 料金版 " +
                  v.price_version +
                  (v.cloud_questions ? " ・ Cloud 質問許可" : "")
                : v.scheme.toUpperCase() +
                  " ・ " +
                  (v.ip ?? "DNS 自動解決") +
                  " / " +
                  v.port +
                  " ・ 最終確認 " +
                  when(v.checked_at) +
                  " ・ 候補 " +
                  v.candidates.length +
                  " 件"}
            </p>
          )}
          {v?.evidence && (
            <small>
              検証記録の SHA-256{" "}
              <code style={{ overflowWrap: "anywhere" }}>{v.evidence}</code>
            </small>
          )}
          {!child && v && (
            <>
              {v.scheme === "http" && (
                <Alert
                  isInline
                  variant="warning"
                  title={
                    standard
                      ? "通常利用の平文通信です。資格、質問、回答は暗号化されません。"
                      : "合成専用の平文通信です。資格も暗号化されずに送信されます。"
                  }
                />
              )}
              {anonymous ? (
                <p>認証なし</p>
              ) : (
                <>
                  <p>
                    API Key 管理 ID　
                    {credential
                      ? credential.id + " ・ 期限 " + when(credential.expires)
                      : "未登録"}
                  </p>
                  <small>
                    新しい有効期限を入力すると API Key を登録・更新できます。
                  </small>
                  <div className="am-actions">
                    <Field
                      label="API Key の有効期限"
                      type="datetime-local"
                      value={date}
                      on={set}
                    />
                    <Button
                      variant="secondary"
                      isDisabled={
                        !stamp(date) || Number(stamp(date)) <= Date.now() / 1000
                      }
                      onClick={() =>
                        ask({
                          title: "API Key の登録・更新",
                          impact:
                            name +
                            " ・ " +
                            (v.scheme === "http"
                              ? standard
                                ? "HTTP では平文で送信されます。期限付きの専用資格を使用してください。"
                                : "HTTP では平文で送信されます。短期の試験用資格を使用してください。"
                              : "") +
                            (v.kind === "litellm"
                              ? "専用 Virtual Key のみ。Master Key 禁止。"
                              : "専用 Bearer 資格。") +
                            impact,
                          path: path + "secret",
                          body: {
                            use: v.credential_kind,
                            expires: stamp(date),
                          },
                          rev,
                          secret: true,
                        })
                      }
                    >
                      API Key を登録・更新
                    </Button>
                    {credential && (
                      <Button
                        variant="link"
                        isDanger
                        onClick={() =>
                          ask({
                            title: "API Key の失効",
                            impact:
                              name +
                              " ・ " +
                              impact +
                              " 発行元でも失効してください。",
                            path: path + "secret",
                            rev,
                            body: { use: "revoke" },
                            danger: true,
                          })
                        }
                      >
                        API Key を失効
                      </Button>
                    )}
                  </div>
                </>
              )}
            </>
          )}
          {cloud &&
            v &&
            !row.enabled &&
            !v.verified &&
            (child ? !!v.purposes.length : !!v.checked_at) && (
              <details>
                <summary>外部の検証記録を利用する場合</summary>
                <p>
                  外部で検証済みの記録を使う場合だけ、推論先、モデルの順で記録と有効化を行います。合成試験から進める場合は不要です。
                </p>
                {command(
                  "verify",
                  target + "の検証を記録",
                  verificationBlocked,
                )}
              </details>
            )}
          <div className="am-actions">
            {row.state === "blocked_http" && credential && (
              <Button
                variant="link"
                isDanger
                onClick={() =>
                  ask({
                    title: "API Key の失効",
                    impact:
                      name + " ・ " + impact + " 発行元でも失効してください。",
                    path: path + "secret",
                    rev,
                    body: { use: "revoke" },
                    danger: true,
                  })
                }
              >
                API Key を失効
              </Button>
            )}
            <Button
              variant="secondary"
              isDisabled={child && !parent}
              onClick={() => edit(row)}
            >
              編集
            </Button>
            {row.enabled
              ? command("disable", "無効化")
              : command("delete", "削除", !!row.dependents)}
            {!child && (
              <Button variant="link" onClick={() => usage(row.id)}>
                推論先の利用履歴
              </Button>
            )}
          </div>
        </div>
      </details>
      {!child && (
        <>
          <div className="am-header">
            <strong>モデル（{row.dependents}）</strong>
            <Button
              variant="secondary"
              isDisabled={!v?.candidates.length || !!needsKey}
              onClick={() => edit({ provider: row.id, type: "model" })}
            >
              モデルを追加
            </Button>
          </div>
          {v && !v.candidates.length && (
            <small>
              候補がないため追加できません。接続確認が成功すると候補を選択できます。
            </small>
          )}
          {items
            .filter((i) => i.provider === row.id)
            .map((x) => (
              <Item
                key={x.id}
                row={x}
                items={[]}
                provider={row}
                canTest={canTest}
                edit={edit}
              />
            ))}
        </>
      )}
    </Box>
  );
}
export function Registry() {
  const { navigate, ask, clear } = useManager();
  const list = useData("ai/providers");
  const policy = useData("ai/policy");
  const [item, choose] = useState<Row>();
  const [v, set] = useState<Row>({});
  const edit = (r: Row) => {
    clear();
    choose(r);
    const next = clean(r, !!r.provider);
    const server = list?.items.find((i: Row) => i.id === r.provider)?.config;
    if (r.provider && server?.deployment === "cloud") {
      if (!r.id) next.prices = { input: "", output: "", cached: "" };
      else if (next.prices)
        next.prices = Object.fromEntries(
          ["input", "output", "cached"].map((k) => [
            k,
            next.prices[k] == null ? "" : String(next.prices[k] / 1e6),
          ]),
        );
    }
    if (r.provider && server?.kind !== "splash" && server?.kind !== "openai")
      next.reasoning_effort = "default";
    if (
      r.provider &&
      list?.items.find((i: Row) => i.id === r.provider)?.config?.http_usage ===
        "synthetic"
    ) {
      next.free = false;
      next.purposes = next.purposes.filter(
        (k: string) => !["free", "help", "improve"].includes(k),
      );
    }
    set(next);
    document.querySelector<HTMLElement>("main.content")?.scrollTo(0, 0);
  };
  if (!list || !policy) return null;
  const rows: Row[] = list.items;
  if (item) {
    const parent = rows.find((r) => r.id === item.provider);
    const plain = !parent && v.base_url?.startsWith("http://");
    const standard = plain && v.http_usage === "standard";
    const before = !parent && item.config ? clean(item, false) : undefined;
    // The server also checks all non-time fields before preserving evidence.
    const timeOnly =
      !!before &&
      Object.keys(before).every(
        (k) =>
          [
            "timeout",
            "max_timeout",
            "allow_extension",
            "http_approved",
          ].includes(k) || JSON.stringify(before[k]) === JSON.stringify(v[k]),
      );
    const original = item.config && clean(item, !!parent);
    const operational =
      original &&
      Object.keys(original).every(
        (k) =>
          (parent
            ? [
                "limits",
                "audience",
                "output",
                "prices",
                "price_version",
                "rate",
              ]
            : [
                "label",
                "limits",
                "audience",
                "timeout",
                "max_timeout",
                "allow_extension",
                "http_approved",
              ]
          ).includes(k) || JSON.stringify(original[k]) === JSON.stringify(v[k]),
      );
    const defaultLevel = (parent?.config ?? v).deployment === "cloud" ? 0 : 1;
    const timingText = (r: Row) =>
      r.timeout +
      " 秒（最大 " +
      r.max_timeout +
      " 秒・" +
      (r.allow_extension ? "延長可" : "延長不可") +
      "）";
    return (
      <Box
        title={(parent ? "モデル" : "推論先") + (item.id ? "を編集" : "を登録")}
      >
        <form
          className="am-stack"
          onSubmit={(e) => {
            e.preventDefault();
            ask({
              title: "設定の保存",
              standardHttp: standard,
              initialKey:
                !parent && !item.id && v.credential_kind !== "none"
                  ? v.credential_kind
                  : undefined,
              path: parent ? "ai/models" : "ai/providers",
              body: {
                id: item.id,
                ...(!parent && item.id
                  ? {
                      time_revision: item.time_revision ?? 0,
                      time_only: timeOnly,
                    }
                  : {}),
                provider: item.provider,
                config: parent
                  ? {
                      ...v,
                      prices: prices(v),
                      price_version: v.price_version || "auto",
                    }
                  : plain
                    ? {
                        ...v,
                        ip: undefined,
                        http_usage: standard ? "standard" : "synthetic",
                        ...(standard
                          ? { isolated: true, http_approved: true }
                          : {}),
                      }
                    : { ...v, http_usage: undefined },
              },
              rev: item.revision || 0,
              impact:
                timeOnly && before
                  ? v.label +
                    " の推論時間 " +
                    timingText(before) +
                    " → " +
                    timingText(v) +
                    "。接続確認・モデルの検証と有効状態・個別委任を維持します。次の質問から適用します。受付済みの時間は変わりません。" +
                    (plain ? " HTTP のため、資格と本文は平文です。" : "")
                  : operational
                    ? (v.label || v.name) +
                      " ・ 保存済み Health の上限 L" +
                      (original.limits.health_level ?? defaultLevel) +
                      " → L" +
                      (v.limits.health_level ?? defaultLevel) +
                      "。接続確認・候補・有効な検証結果を維持します。利用対象と上限を再評価し、拡大分は個別委任が必要です。変更前の送信確認はやり直してください。" +
                      (plain ? " HTTP のため、資格と本文は平文です。" : "") +
                      (parent
                        ? " 次回の推論から出力と料金条件を再計算します。"
                        : "")
                    : (v.label || v.name) +
                      " を無効の状態で保存します。保存済み Health の上限 L" +
                      (v.limits.health_level ??
                        ((parent?.config ?? v).deployment === "cloud"
                          ? 0
                          : 1)) +
                      "。拡大時も別途委任してください。" +
                      (v.kind === "openai"
                        ? " " +
                          v.base_url +
                          " ・ " +
                          (v.ip == null
                            ? "DNS 自動解決"
                            : "固定 IPv4 " + v.ip) +
                          "。"
                        : "") +
                      (standard
                        ? " 通常利用 ・ " +
                          v.base_url +
                          " → " +
                          v.upstream +
                          " ・ " +
                          v.credential_kind +
                          " ・ " +
                          (v.retention === "none"
                            ? "保持なし"
                            : "保持条件を承認済み") +
                          "。"
                        : "") +
                      (parent
                        ? ""
                        : (v.base_url.startsWith("http://")
                            ? " HTTP のため、API Key も本文も平文です。隔離環境で専用の短期キーを使用してください。"
                            : "") +
                          (item.id
                            ? "接続先・接続方式・認証方式・HTTP 用途の変更で API Key を解除します。保存すると配下のモデル " +
                              (item.dependents || 0) +
                              " 件の検証を取り消します。"
                            : v.kind === "litellm"
                              ? "専用 Virtual Key のみ登録できます。Master Key は入力禁止です。"
                              : "")) +
                      " 保存だけでは通信しません。",
            });
          }}
        >
          <Settings v={v} set={set} parent={parent} policy={policy} />
          {!parent && !item.id && v.credential_kind !== "none" && (
            <p>
              次の確認画面で API Key
              と期限を登録できます。保存後に「詳細と操作」から登録・更新することもできます。
            </p>
          )}
          <div className="am-actions">
            <Button
              type="submit"
              isDisabled={
                (!!parent &&
                  (!v.name ||
                    (parent.config.deployment === "cloud" &&
                      (!v.purposes.length ||
                        (v.cloud_questions &&
                          !v.purposes.some((p: string) =>
                            questionPurposes.includes(p),
                          )) ||
                        (v.prices && !prices(v)))) ||
                    v.context <
                      Math.max(
                        9216,
                        Number(v.input_limit) + Number(v.output),
                      ) ||
                    v.output > 32768 ||
                    parent.config.contexts[v.name] < 9216)) ||
                (!parent &&
                  v.base_url.startsWith("http://") &&
                  (v.deployment === "cloud" ||
                    !httpNetwork(v.base_url) ||
                    (standard
                      ? v.credential_kind === "none"
                      : !v.http_approved || !v.isolated) ||
                    !v.fixed_route ||
                    v.retention === "unknown")) ||
                (v.audience.mode === "selected" &&
                  !v.audience.users.length &&
                  !v.audience.groups.length)
              }
            >
              保存を確認
            </Button>
            <Button variant="link" onClick={() => choose(undefined)}>
              キャンセル
            </Button>
          </div>
        </form>
      </Box>
    );
  }
  return (
    <>
      <Box title="利用開始までの手順">
        <p>
          Local　提供条件 → 推論先と認証 → 接続確認 → モデル登録 → 合成試験 →
          検証結果を確認して有効化 → AI 個別委任
        </p>
        <p>
          Cloud　有料予算 → 推論先と認証 → 経路と接続の確認 →
          モデル登録（料金・質問の許可と目的）→ 費用を確認して合成試験 →
          検証結果を確認して有効化 → 期限付きの AI 個別委任
        </p>
        <p>
          試験成功後の有効化で検証記録を自動作成します。既存の Cloud
          モデルで自由質問を使う場合は、モデルの「詳細と操作」→「編集」で「Cloud
          への質問を許可」と目的を選びます。再検証後は Project
          全体でモデル別の「Cloud 質問を許可」を設定してください。
        </p>
        <div className="am-actions">
          <Button
            isDisabled={!policy.has_key}
            onClick={() => edit({ type: "provider" })}
          >
            推論先を追加
          </Button>
          <Button variant="link" onClick={() => navigate("ai-policy")}>
            利用制限・開示へ
          </Button>
        </div>
        {!!policy.has_key && !policy.chat && (
          <Alert
            isInline
            variant="info"
            title="合成試験は「利用制限・開示」で AI Chat を許可している間だけ実行できます。"
          />
        )}
        {!policy.has_key && (
          <Alert
            isInline
            variant="info"
            title="最初に提供条件で AI Chat を許可し、保護鍵を準備してください。AI Chat の一般利用には個別委任が必要です。"
          />
        )}
      </Box>
      <Entries
        items={rows.filter((r) => !r.provider)}
        render={(row) => (
          <Item row={row} items={rows} canTest={!!policy.chat} edit={edit} />
        )}
      />
    </>
  );
}
