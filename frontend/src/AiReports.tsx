import { AnswerReferences, InvestigationReport } from "./AiSavedEvidence";
import { transportGuidance } from "./AiWait";
import { Report, relations, Proposal } from "./AiSurvey";
import { usd } from "./AiFields";
import React, { useEffect, useState } from "react";
import { Alert, Button, Label, Spinner } from "@patternfly/react-core";
import {
  goals,
  responseSummary,
  ResponseInfo,
  Facts,
  SavedFacts,
  SelectionSummary,
} from "./AiChat";
import {
  Row,
  toolIssue,
  Box,
  Entries,
  Field,
  Pick,
  when,
  stamp,
  useData,
  useManager,
} from "./AiFields";

const historyStates: Record<string, string> = {
  running: "実行中",
  queued: "待機中",
  cancel_requested: "停止要求中",
  succeeded: "完了",
  confirmation: "集計確認待ち",
  timeout: "タイムアウト",
  failed: "失敗",
  cancelled: "停止",
  aborted: "中止",
  interrupted: "中断",
  unknown: "結果不明",
  incomplete: "回答未保存",
};
// Only retain a verified list while refreshing the same query. A different
// account, project or device scope also remounts AiManagement in main.tsx.
function useHistoryList(path: string) {
  const { request } = useManager();
  const api = React.useRef(request);
  api.current = request;
  const reload = React.useRef<() => void>(() => {});
  const [view, set] = useState<{
    path: string;
    data?: { items: Row[]; history: Row };
    loading: boolean;
    error?: string;
  }>();
  useEffect(() => {
    if (!path) return;
    let live = true,
      pending = false,
      queued = false;
    const load = async () => {
      if (!live || pending) return;
      pending = true;
      set((v) => ({
        path,
        loading: true,
        data: v?.path === path ? v.data : undefined,
      }));
      try {
        const data = await api.current(path);
        if (live) set({ path, data, loading: false });
      } catch (e: any) {
        if (live)
          set({
            path,
            error: e.message || "取得に失敗しました。",
            loading: false,
          });
      } finally {
        pending = false;
        if (live && queued) {
          queued = false;
          void load();
        }
      }
    };
    // An edit completed during a read needs one fresh response afterwards.
    reload.current = () => {
      if (pending) queued = true;
      else void load();
    };
    const refresh = () => {
      if (!document.hidden) void load();
    };
    void load();
    window.addEventListener("focus", refresh);
    const interval = window.setInterval(refresh, 30000);
    return () => {
      live = false;
      window.removeEventListener("focus", refresh);
      window.clearInterval(interval);
    };
  }, [path]);
  const current = view?.path === path ? view : undefined;
  return {
    data: current?.data,
    error: current?.error,
    loading: current?.loading ?? !!path,
    reload: () => reload.current(),
  };
}

export function History() {
  const [search, filter] = useState(""),
    [state, choose] = useState("");
  const [expanded, expand] = useState("");
  const [editing, edit] = useState<Row>();
  const { project, scope, scopeName, ask, request, resume, fail } =
    useManager();
  const [purpose, select] = useState("");
  const [date, from] = useState("");
  const [offset, page] = useState(0);
  const [item, show] = useState<Row>();
  const [opening, setOpening] = useState(false);
  const ticket = React.useRef(0);
  const path = "ai/conversations";
  const key =
    path +
    "?" +
    new URLSearchParams({
      project,
      scope,
      purpose,
      since: String(stamp(date) || 0),
      threads: "true",
    });
  const { data, error, loading, reload } = useHistoryList(project && key);
  const threads = new Map<string, Row[]>();
  for (const r of (data?.items || []) as Row[]) {
    const rows = threads.get(r.thread) ?? [];
    rows.push(r);
    threads.set(r.thread, rows);
  }
  const list = [...threads.values()]
    .filter((rows) =>
      rows.some(
        (r) =>
          (!state || state === r.state) &&
          (r.title + " " + r.question)
            .toLowerCase()
            .includes(search.toLowerCase()),
      ),
    )
    .sort(
      (a, b) =>
        Number(b.some((r) => r.pinned)) - Number(a.some((r) => r.pinned)),
    );
  const start = Math.min(
    offset,
    Math.max(0, Math.floor((list.length - 1) / 20) * 20),
  );
  useEffect(() => {
    if (data && start !== offset) page(start);
  }, [data, start, offset]);
  useEffect(() => {
    if (error || (data && item && !data.items.some((r) => r.id === item.id))) {
      ticket.current++;
      show(undefined);
      edit(undefined);
    }
  }, [error, data, item]);
  function label(r: Row, title: string, pinned: boolean) {
    request(path + "/" + r.id + "/label", { title, pinned }, r.revision)
      .then(() => {
        edit(undefined);
        reload();
      })
      .catch(fail);
  }
  useEffect(() => {
    let live = true;
    const clear = () => {
      ticket.current++;
      show(undefined);
    };
    const check = () => {
      if (item)
        request(
          path + "/" + item.id + (item.purpose === "survey" ? "/check" : ""),
        ).catch(() => {
          if (live) clear();
        });
    };
    const timer = setInterval(check, 15000);
    window.addEventListener("focus", check);
    document.addEventListener("visibilitychange", clear);
    return () => {
      live = false;
      clearInterval(timer);
      window.removeEventListener("focus", check);
      document.removeEventListener("visibilitychange", clear);
    };
  }, [item]);
  const detail = (id: string, page = 0, index?: number, group = 0) => {
    const current = ++ticket.current;
    const params = new URLSearchParams({
      page: String(page),
      group: String(group),
    });
    if (index !== undefined) params.set("index", String(index));
    request(path + "/" + id + "?" + params)
      .then((v) => {
        if (ticket.current === current) show(v);
      })
      .catch((e) => {
        if (ticket.current === current) {
          show(undefined);
          fail(e);
        }
      });
  };
  const change = () => {
    ticket.current++;
    page(0);
    show(undefined);
  };
  return (
    <>
      <Box title={"会話履歴　" + scopeName}>
        <p>
          {data?.history && (
            <>
              新しい質問は最長 {data.history.days} 日、本人ごとに{" "}
              {data.history.questions} 件・{data.history.mib} MiB まで。
            </>
          )}
          現在も参照できる結果だけを表示します。再開時は内容を確認してから送信します。
        </p>
        <div className="am-grid">
          <Field
            label="タイトル・質問を検索"
            value={search}
            on={(v) => {
              filter(String(v));
              change();
            }}
          />
          <Pick
            label="実行状態"
            options={{ "": "すべて", ...historyStates }}
            value={state}
            on={(v) => {
              choose(v);
              change();
            }}
          />
          <Pick
            label="目的"
            options={{ "": "すべて", ...goals, survey: "保存資料の調査" }}
            value={purpose}
            on={(v) => {
              select(v);
              change();
            }}
          />
          <Field
            label="保存日時の開始"
            type="datetime-local"
            value={date}
            on={(v) => {
              from(v);
              change();
            }}
          />
        </div>
        {error && (
          <Alert
            isInline
            variant="warning"
            title="会話履歴を取得できませんでした"
          >
            {error} 「状態を更新」で再読み込みできます。
          </Alert>
        )}
        <div className="am-actions">
          {data && <span>{list.length} 会話</span>}
          {loading && (
            <span role="status">
              <Spinner size="sm" aria-hidden="true" />{" "}
              {data ? "更新中" : "会話履歴を読み込み中"}
            </span>
          )}
          <Button
            variant="link"
            onClick={reload}
            isDisabled={loading || !project}
          >
            状態を更新
          </Button>
          <Button
            variant="link"
            isDisabled={!start}
            onClick={() => page(start - 20)}
          >
            前へ
          </Button>
          <Button
            variant="link"
            isDisabled={!data || start + 20 >= list.length}
            onClick={() => page(start + 20)}
          >
            次へ
          </Button>
          <Button
            variant="link"
            isDanger
            onClick={() =>
              ask({
                simple: true,
                title: "本人の保存会話の全削除",
                impact:
                  "すべての Project と閲覧できなくなった会話を含め、本人の保存会話を削除します。収集結果は残ります。",
                path: path + "/clear",
                body: {},
                danger: true,
              })
            }
          >
            全範囲の保存会話を削除
          </Button>
        </div>
      </Box>
      {list.slice(start, start + 20).map((rows) => {
        const first = rows[rows.length - 1],
          latest = rows[0];
        const opened = expanded === latest.thread || !!state || !!search;
        return (
          <section key={latest.thread} className="ai-history-thread">
            <Box title={(first.pinned ? "★ " : "") + first.title}>
              <p>
                {rows.length} 質問 ・ {when(latest.created)} ・{" "}
                {historyStates[latest.state]}
              </p>
              <div className="am-actions">
                {rows.length > 1 && (
                  <Button
                    variant="secondary"
                    onClick={() => expand(opened ? "" : latest.thread)}
                  >
                    {opened ? "会話を折りたたむ" : "前の質問と回答を表示"}
                  </Button>
                )}
                <Button
                  variant="link"
                  onClick={() => label(first, first.title, !first.pinned)}
                >
                  {first.pinned ? "ピン留めを解除" : "ピン留め"}
                </Button>
                <Button variant="link" onClick={() => edit(first)}>
                  タイトルを変更
                </Button>
                {rows.length > 1 && (
                  <Button
                    variant="link"
                    isDanger
                    onClick={() =>
                      ask({
                        simple: true,
                        title: "会話を削除",
                        impact:
                          "この会話で一覧に取得した " +
                          rows.length +
                          " 件の質問と回答を削除します。元の収集結果は残ります。",
                        path: path + "/" + first.id + "/delete-thread",
                        body: {
                          revisions: Object.fromEntries(
                            rows.map((r) => [r.id, r.revision]),
                          ),
                        },
                        rev: first.revision,
                        danger: true,
                      })
                    }
                  >
                    この会話を削除（{rows.length} 件）
                  </Button>
                )}
              </div>
              {editing?.id === first.id && editing && (
                <div className="am-actions">
                  <Field
                    label="会話タイトル（秘密値は入力不可）"
                    value={editing.title}
                    on={(title) => edit({ ...editing, title })}
                  />
                  <Button
                    isDisabled={
                      !editing.title.trim() || editing.title.length > 80
                    }
                    onClick={() =>
                      label(editing, editing.title, editing.pinned)
                    }
                  >
                    タイトルを保存
                  </Button>
                  <Button variant="link" onClick={() => edit(undefined)}>
                    取消
                  </Button>
                </div>
              )}
              {(opened ? [...rows].reverse() : [latest]).map((r: Row) => (
                <Box
                  key={r.id}
                  title={
                    r.purpose === "survey"
                      ? "保存資料の調査" +
                        (r.relation ? " ・ " + relations[r.relation] : "")
                      : goals[r.purpose as keyof typeof goals]
                  }
                >
                  {r.question !== first.title && <p>{r.question}</p>}
                  <p>
                    <Label
                      color={
                        r.state === "succeeded"
                          ? "green"
                          : r.answered
                            ? "blue"
                            : "orange"
                      }
                    >
                      {historyStates[r.state] ?? r.state}
                    </Label>{" "}
                    {r.error} ・ 保存 {when(r.created)} ・ 期限{" "}
                    {when(r.expires)}
                  </p>
                  {r.schema_detail && <p>{r.schema_detail}</p>}
                  <div className="am-actions">
                    {r.live &&
                      r.can_resume &&
                      [
                        "running",
                        "queued",
                        "cancel_requested",
                        "confirmation",
                      ].includes(r.state) && (
                        <Button
                          onClick={() =>
                            request("ai/turns/" + r.id + "/resume")
                              .then(resume)
                              .catch(fail)
                          }
                        >
                          処理に戻る
                        </Button>
                      )}
                    {!r.answered &&
                      r.can_resume &&
                      !["running", "queued", "cancel_requested"].includes(
                        r.state,
                      ) && (
                        <Button
                          isDisabled={opening}
                          onClick={() => {
                            setOpening(true);
                            const route = path + "/" + r.id;
                            const action =
                              r.purpose === "survey"
                                ? request(route + "/retry", {
                                    request_key: crypto.randomUUID(),
                                  })
                                : request(route + "/resume");
                            action
                              .then(resume)
                              .catch(fail)
                              .finally(() => setOpening(false));
                          }}
                        >
                          質問を編集・再実行
                        </Button>
                      )}
                    {r.answered && r.followup && (
                      <Button
                        isDisabled={!r.can_resume}
                        onClick={() =>
                          request(path + "/" + r.id + "/resume")
                            .then((d) =>
                              resume({ ...d, continueInvestigation: true }),
                            )
                            .catch(fail)
                        }
                      >
                        {r.single_row ? "この判定で追加質問" : "追加質問"}
                      </Button>
                    )}
                    {r.answered && (
                      <Button variant="secondary" onClick={() => detail(r.id)}>
                        回答を表示
                      </Button>
                    )}
                    {r.purpose === "survey" &&
                      item?.id === r.id &&
                      item?.report && (
                        <Button
                          isDisabled={
                            !r.can_resume ||
                            !item.can_resume ||
                            opening ||
                            !item.report.matched
                          }
                          onClick={() => {
                            setOpening(true);
                            request(path + "/" + r.id + "/continue", {
                              request_key: crypto.randomUUID(),
                            })
                              .then(resume)
                              .catch(fail)
                              .finally(() => setOpening(false));
                          }}
                        >
                          該当 {item.report.matched} 台に続けて質問
                        </Button>
                      )}
                    {r.answered && (
                      <Button
                        isDisabled={!r.can_resume || r.narrowed}
                        onClick={() =>
                          request(path + "/" + r.id + "/resume")
                            .then(resume)
                            .catch(fail)
                        }
                      >
                        {r.relation === "agent"
                          ? "調査計画から再開"
                          : r.purpose === "survey"
                            ? "最新資料で再調査"
                            : "下書きとして再開"}
                      </Button>
                    )}
                    <Button
                      variant="link"
                      isDanger
                      onClick={() =>
                        ask({
                          simple: true,
                          title: "保存会話の削除",
                          impact:
                            when(r.created) +
                            " の保存会話を削除します。元の収集結果は残ります。",
                          path: path + "/" + r.id + "/delete",
                          body: {},
                          rev: r.revision,
                          danger: true,
                        })
                      }
                    >
                      この質問を削除
                    </Button>
                  </div>
                  {!r.can_resume && (
                    <p>
                      閲覧専用です。現在の AI
                      個別委任または推論先の設定では再開できません。
                    </p>
                  )}
                  {r.can_resume && r.reset_level && (
                    <p>
                      今回は L{r.reset_level}{" "}
                      で再開します。以前の質問文・回答・追加資料は引き継ぎません。質問を入力し、送信内容を確認してください。
                    </p>
                  )}
                  {r.narrowed && (
                    <p>
                      追加質問から対象を広げる場合は、最初の調査からやり直してください。
                    </p>
                  )}
                  {item?.id === r.id && r.purpose === "survey" && item && (
                    <>
                      {item.agent && (
                        <>
                          <Proposal value={item.agent} />
                        </>
                      )}
                      {item.report && (
                        <Report
                          data={item.report}
                          relation={item.relation}
                          show={(page, index, group) =>
                            detail(
                              r.id,
                              page,
                              index,
                              group ?? item.report.group_page,
                            )
                          }
                        />
                      )}
                      <Button
                        variant="link"
                        onClick={() => {
                          ticket.current++;
                          show(undefined);
                        }}
                      >
                        回答を閉じる
                      </Button>
                    </>
                  )}
                  {item?.id === r.id && r.purpose !== "survey" && (
                    <>
                      <p>
                        {item?.general
                          ? "一般回答（参照資料なし）"
                          : item?.manual?.heading || "保存時の判定"}
                      </p>
                      {!!item?.facts.length && (
                        <>
                          <details>
                            <summary>AI に送信した判定表</summary>
                            <Facts rows={item.sent_facts} />
                          </details>
                          <SavedFacts
                            key={r.id}
                            rows={item.facts}
                            citations={item.answer.citations}
                          />
                          <SelectionSummary summary={item.summary} />
                        </>
                      )}
                      <p>推定　{item?.answer.hypothesis}</p>
                      <p>一般提案　{item?.answer.suggestion}</p>
                      <p>未確認　{item?.answer.unknown}</p>
                      <AnswerReferences
                        answer={item?.answer}
                        rowCount={item?.sent_facts?.length}
                      />
                      <InvestigationReport value={item?.answer.investigation} />
                      <Button variant="link" onClick={() => show(undefined)}>
                        回答を閉じる
                      </Button>
                    </>
                  )}
                </Box>
              ))}
            </Box>
          </section>
        );
      })}
    </>
  );
}
const labels: Record<string, string> = {
  chat: "質問",
  mcp: "MCP",
  rejection: "拒否",
  management: "管理操作",
};
const statuses: Record<string, string> = {
  succeeded: "完了",
  success: "成功",
  failed: "失敗",
  active: "処理中",
  cancelled: "取消",
  denied: "拒否",
  unknown: "結果不明",
  confirmed: "確定",
  reserved: "予約中",
};
const groups = {
  provider: "推論先",
  model: "モデル",
  project: "Project",
  day: "日（UTC）",
  channel: "経路",
};
function Stats({ m }: { m: Row }) {
  return (
    <div className="am-stats">
      {[
        ["要求", m.requests],
        ["推論", m.inference],
        ["Tool", m.tools],
        ["確定 tokens", m.tokens],
        ["確定 USD", usd(m.cost ?? 0)],
        ["予約・保留 USD", usd(m.reserved ?? 0)],
      ].map(([k, v]) => (
        <div key={k}>
          <small>{k}</small>
          <strong>{v ?? 0}</strong>
        </div>
      ))}
    </div>
  );
}
function Reconcile({ r }: { r: Row }) {
  const { ask } = useManager();
  const [input, set] = useState("");
  const [output, put] = useState("");
  const [cached, setCached] = useState("");
  return (
    <details>
      <summary>
        {when(r.at)} ・ {r.turn} / {r.step}
      </summary>
      <div className="am-stack">
        <p>
          保留 {r.tokens} tokens ・ {usd(r.cost)}{" "}
          USD。発行元の記録と照合して確定します。不明な場合は保留を維持してください。
        </p>
        <div className="am-grid">
          <Field
            label="入力 tokens"
            type="number"
            min={0}
            value={input}
            on={set}
          />
          <Field
            label="出力 tokens"
            type="number"
            min={0}
            value={output}
            on={put}
          />
          {r.split && (
            <Field
              label="入力のうちキャッシュ tokens"
              type="number"
              min={0}
              value={cached}
              on={setCached}
              hint="入力の内数です。未通知なら空欄にします。"
            />
          )}
        </div>
        <Button
          isDisabled={input === "" || output === ""}
          onClick={() =>
            ask({
              title: "保留額の確定",
              path: "admin/ai/reconcile",
              proof: true,
              rev: r.tokens,
              body: {
                turn: r.turn,
                step: r.step,
                input,
                output,
                cached: cached || 0,
              },
              impact:
                "入力 " +
                input +
                (r.split ? "（うちキャッシュ " + (cached || 0) + "）" : "") +
                "、出力 " +
                output +
                " で元の単価・予約期間に確定します。再推論は行いません。",
            })
          }
        >
          照合を確認
        </Button>
      </div>
    </details>
  );
}
export function Reports({ audit }: { audit: boolean }) {
  const { ask, filter } = useManager();
  const [q, set] = useState<Row>({ provider: filter, group: "provider" });
  const [filters, search] = useState<Row>({ ...q });
  const [cursors, move] = useState<string[]>([]);
  const [tab, choose] = useState("requests");
  const base = audit ? "admin/ai/requests" : "ai/usage";
  const args = Object.fromEntries(
    Object.entries(filters).filter(([, v]) => v !== "" && v != null),
  );
  const data = useData(
    tab === "requests"
      ? base +
          "?" +
          new URLSearchParams({
            ...args,
            ...(cursors.length ? { cursor: cursors[cursors.length - 1] } : {}),
          })
      : "admin/ai/" + tab,
  );
  const fields: Record<string, string> = {
    provider: "推論先 ID",
    model: "モデル ID",
    project: "Project ID",
    ...(audit ? { subject: "利用者 ID", client: "端末 ID" } : {}),
  };
  const change = (k: string) => (value: any) => set({ ...q, [k]: value });
  return (
    <>
      <Box title={audit ? "管理者向け監査" : "本人の利用量"}>
        <p>
          {audit
            ? "直近 90 日の明細を検索できます。会話本文・秘密値は含みません。"
            : "現在の権限で表示できない対象は匿名で合算します。"}{" "}
          MCP
          の外部推論量と費用は取得できません。金額は上限単価による管理値です。
        </p>
        {audit && (
          <div className="am-actions">
            {Object.entries({
              requests: "要求明細",
              unsettled: "未確定の照合",
              daily: "日別保管分",
            }).map(([k, v]) => (
              <Button
                variant={tab === k ? "primary" : "secondary"}
                key={k}
                onClick={() => choose(k)}
              >
                {v}
              </Button>
            ))}
          </div>
        )}
        {tab === "requests" && (
          <>
            <div className="am-grid">
              <Pick
                label="集計単位"
                value={q.group}
                options={{ ...groups, ...(audit ? { subject: "利用者" } : {}) }}
                on={change("group")}
              />
              <Pick
                label="経路"
                value={q.channel || ""}
                options={{
                  "": "すべて",
                  ...(audit ? labels : { chat: "質問", mcp: "MCP" }),
                }}
                on={change("channel")}
              />
              <Pick
                label="結果"
                value={q.outcome || ""}
                options={{ "": "すべて", ...statuses }}
                on={change("outcome")}
              />
              {["since", "until"].map((k, i) => (
                <Field
                  key={k}
                  type="datetime-local"
                  label={i ? "終了未満" : "開始以降"}
                  value={q[k + "Date"]}
                  on={(v) => set({ ...q, [k + "Date"]: v, [k]: stamp(v) })}
                />
              ))}
              {audit && (
                <>
                  <Pick
                    label="推論基盤"
                    value={q.kind || ""}
                    on={change("kind")}
                    options={{
                      "": "すべて",
                      ollama: "Ollama",
                      splash: "Splash",
                      litellm: "LiteLLM Proxy",
                      openai: "OpenAI",
                    }}
                  />
                  <Pick
                    label="開示条件"
                    value={q.disclosure || ""}
                    on={change("disclosure")}
                    options={{
                      "": "すべて",
                      local: "閉域",
                      synthetic: "合成・定型",
                      cloud_question: "Cloud 質問",
                      health_v1_L1: "保存済み Health L1",
                      health_v1_L2: "保存済み Health L2",
                      health_v1_L3: "保存済み Health L3",
                      health_v1_L4: "保存済み Health L4",
                      external: "外部 MCP",
                    }}
                  />
                  <Pick
                    label="Tool 呼出し"
                    value={String(q.tool ?? "")}
                    on={(v) =>
                      change("tool")(v === "" ? undefined : v === "true")
                    }
                    options={{ "": "すべて", true: "あり", false: "なし" }}
                  />
                </>
              )}
              {Object.entries(fields).map(([k, v]) => (
                <Field key={k} label={v} value={q[k]} on={change(k)} />
              ))}
            </div>
            <div className="am-actions">
              <Button
                onClick={() => {
                  const { sinceDate, untilDate, ...rest } = q;
                  move([]);
                  search(rest);
                }}
              >
                集計する
              </Button>
              {audit && (
                <Button
                  variant="secondary"
                  isDisabled={!data || data.total > 500}
                  onClick={() =>
                    ask({
                      title: "監査明細の出力",
                      impact:
                        "集計済みの条件に一致する明細を最大 500 件、JSON で保存します。持出先と保管期間を確認してください。",
                      path: base + "/export",
                      body: { filters: args },
                    })
                  }
                >
                  集計済み明細を出力
                </Button>
              )}
            </div>
          </>
        )}
      </Box>
      {data && tab === "unsettled" && (
        <Box title="保留中の推論">
          <Entries items={data.items} render={(r) => <Reconcile r={r} />} />
          {data.truncated && <p>先頭 500 件を表示しています。</p>}
        </Box>
      )}
      {data && tab === "daily" && (
        <Box title="90 日経過後の集計（UTC）">
          <Entries
            items={data.items}
            render={(r) => (
              <details>
                <summary>
                  {r.day} ・ {r.provider || "—"} ・ {r.subject} ・ {r.outcome}
                </summary>
                <Stats m={r.metrics} />
              </details>
            )}
          />
          {data.truncated && <p>先頭 500 件を表示しています。</p>}
        </Box>
      )}
      {data && tab === "requests" && (
        <>
          <Box title="利用状況">
            <Stats m={data.metrics} />
            <p>
              未確定 {data.metrics.unknown || 0} 件 ・ 予約／保留{" "}
              {data.metrics.pending || 0} tokens ・ 外部利用量を取得できない要求{" "}
              {data.metrics.unavailable || 0} 件
            </p>
            {data.remaining && (
              <p>
                本人の全体枠の残り　日 {data.remaining.daily ?? "無制限"} ／ 月{" "}
                {data.remaining.monthly ?? "無制限"} tokens ・ 費用{" "}
                {data.remaining.budget == null
                  ? "無制限"
                  : usd(data.remaining.budget) + " USD"}
                。推論先とモデルの追加制限も適用されます。
              </p>
            )}
            <Entries
              items={Object.entries(data.groups).map(([id, m]) => ({ id, m }))}
              render={(r) => (
                <details>
                  <summary>
                    {r.id} ・ {r.m.requests} 件
                  </summary>
                  <Stats m={r.m} />
                </details>
              )}
            />
          </Box>
          <Box title={"明細　" + data.total + " 件"}>
            {data.items.map((r: Row, i: number) => (
              <details key={r.id || i}>
                <summary>
                  {when(r.at)} ・ {labels[r.channel]} ・{" "}
                  {r.operation === "model.test"
                    ? r.detail?.scenario === "manual"
                      ? "マニュアル相談の補助試験"
                      : "モデル合成試験"
                    : r.operation === "model.activate"
                      ? "検証結果の確認・有効化"
                      : r.operation}
                  　{r.detail?.scheme?.toUpperCase()}　
                  {r.detail?.http_usage === "standard"
                    ? "平文・通常利用 "
                    : r.detail?.http_usage === "synthetic"
                      ? "平文・合成専用 "
                      : ""}
                  <Label>{statuses[r.outcome] || r.outcome}</Label>
                </summary>
                <div className="am-stack">
                  <p>
                    推論先 {r.provider || "—"} ／ モデル {r.model || "—"} ／
                    Project {r.project || "—"}
                  </p>
                  <p>
                    処理時間 {r.elapsed ?? "—"} ms ・ 入力 {r.metrics.input} ／
                    出力 {r.metrics.output} tokens ・ {usd(r.metrics.cost)} USD
                    ・ 未確定 {r.metrics.unknown} 件
                  </p>
                  {audit && r.test_counts && (
                    <p>
                      絞り込み範囲で同じ試験条件の結果（今回を含む） ・ 成功{" "}
                      {r.test_counts.success ?? 0} 件 ・ 失敗{" "}
                      {r.test_counts.failed ?? 0} 件 ・ 結果不明{" "}
                      {r.test_counts.unknown ?? 0} 件 ・ 実行中{" "}
                      {r.test_counts.active ?? 0} 件
                    </p>
                  )}
                  {r.transport_error && (
                    <p>
                      {r.transport_error} ・{" "}
                      {toolIssue(r.detail?.tool_issue) ||
                        transportGuidance[r.transport_error] ||
                        "推論先の処理記録と利用量を確認してください。"}
                    </p>
                  )}
                  {r.timing && (
                    <p>
                      待機 {r.timing.queue_ms ?? "—"} ms ・ 推論{" "}
                      {r.timing.inference_ms ?? "—"} ms ・ 上限{" "}
                      {r.timing.initial_timeout} → {r.timing.timeout} 秒 ・ 延長{" "}
                      {r.timing.extensions ?? 0} 回
                    </p>
                  )}
                  {r.responses?.map((v: ResponseInfo) => (
                    <p key={v.step}>
                      第 {v.step} 回 ・ {responseSummary(v)}
                    </p>
                  ))}
                  {audit && (
                    <>
                      <p>
                        要求 {r.id} ・ 主体 {r.subject}
                      </p>
                      <dl>
                        {Object.entries(r.detail)
                          .filter(
                            ([key]) =>
                              key !== "responses" && key !== "tool_issue",
                          )
                          .map(([k, v]) => (
                            <React.Fragment key={k}>
                              <dt>{k}</dt>
                              <dd>{String(v ?? "—")}</dd>
                            </React.Fragment>
                          ))}
                      </dl>
                      {r.charges.map((c: Row) => (
                        <p key={c.step}>
                          推論 {c.step} ・ {statuses[c.state]} ・ {c.tokens}{" "}
                          tokens ／ {usd(c.cost)} USD ・ 料金版{" "}
                          {c.price_version}
                          {c.prices &&
                            " ・ USD / 100 万 tokens　入力 " +
                              c.prices.input / 1e6 +
                              "、出力 " +
                              c.prices.output / 1e6 +
                              "、キャッシュ " +
                              (c.prices.cached ?? c.prices.input) / 1e6 +
                              "（入力のうち " +
                              (c.cached ?? "未通知") +
                              " tokens）"}
                        </p>
                      ))}
                    </>
                  )}
                </div>
              </details>
            ))}
            <div className="am-actions">
              <Button
                variant="secondary"
                isDisabled={!cursors.length}
                onClick={() => move(cursors.slice(0, -1))}
              >
                前の 25 件
              </Button>
              <Button
                variant="secondary"
                isDisabled={!data.next}
                onClick={() => move([...cursors, data.next])}
              >
                次の 25 件
              </Button>
            </div>
          </Box>
        </>
      )}
    </>
  );
}
