import React, { useEffect, useRef, useState } from "react";
import { Alert, Button, Title } from "@patternfly/react-core";

type SearchMode = "command" | "prefix" | "contains" | "exact";
type Draft = { term: string; mode: SearchMode };

// Suggest editable literals only. Never submit the question itself.
export function configDraft(text: string): Draft | undefined {
  const question = text.trim();
  if (
    !/(?:config|コンフィグ|設定|\bfeature\b)/i.test(question) ||
    !/(?:config|コンフィグ|\bfeature\b|機器|ホスト|検索|探し|一覧|何台|設定され|設定してい)/i.test(
      question,
    ) ||
    !/(?:確認|探し|検索|調べ|一覧|ある|ない|ありますか|教えて|どれ|どこ|何台|有効|含む|機器|ホスト)/u.test(
      question,
    ) ||
    /(?:手順|方法|使い方|とは|やり方|するには|設定して(?:ください|下さい|ほしい|欲しい|$)|投入して|設定を変更)/u.test(
      question,
    )
  )
    return;
  const blank: Draft = { term: "", mode: "command" };
  if (question.length > 512 || /[\r\n]/u.test(question)) return blank;
  const quotes = Array.from(
    question.matchAll(/[「『"“\x60]([^」』"”\x60]+)[」』"”\x60]/gu),
  );
  if (
    quotes.length > 1 ||
    /(?:または|かつ|もしくは|および|と同時に)/.test(question)
  )
    return blank;
  const feature = question.match(
    /\bfeature(?:\s+|[ ]*[での]\s*)([a-z0-9][\w.-]*)/i,
  );
  const explicit = question.match(
    /(?:^|[にでからの\s])((?:no|default)\s+feature\s+[a-z0-9][\w.-]*)/i,
  );
  const value =
    quotes[0]?.[1] ??
    explicit?.[1] ??
    (feature
      ? "feature " + feature[1]
      : (question.match(
          /(?:config|コンフィグ|設定)\s*(?:に|から|で|内の|内で|中の|の)\s*([A-Za-z0-9_.:/-]+(?:[ \t]+[A-Za-z0-9_.:/-]+)*)/i,
        )?.[1] ??
        question.match(
          /^([A-Za-z0-9_.:/-]+(?:[ \t]+[A-Za-z0-9_.:/-]+)*)\s*(?:が|を|の|について|設定)/i,
        )?.[1] ??
        (question.includes("スパニングツリー") ? "stp" : "")));
  const term = value.trim();
  if (
    !term ||
    term.length > 256 ||
    /^(?:config|feature|running-config)$/i.test(term)
  )
    return blank;
  const stp = !quotes.length && /^(?:stp|spanning tree)$/i.test(term);
  const mode = question.includes("完全一致")
    ? "exact"
    : question.includes("前方一致")
      ? "prefix"
      : /部分一致|含む|含まれ/.test(question)
        ? "contains"
        : stp || term.includes(" ") || quotes.length
          ? "command"
          : "contains";
  return { term: stp ? "spanning-tree" : term, mode };
}

const labels = {
  configured: "設定行あり",
  modifier_only: "no / default のみ",
  unknown: "確認不能",
  missing: "未取得",
  no_match: "該当行なし",
};
type Status = keyof typeof labels;
type Item = {
  hostname: string;
  status: Status;
  positive: number | null;
  modifier: number | null;
  first_positive: number | null;
  first_modifier: number | null;
  collected_at: string | null;
  record_id: string | null;
  newer_unsuccessful: boolean;
};
const order = Object.keys(labels) as Status[];
function count(n: number | null, first: number | null) {
  return n === null
    ? "—"
    : first
      ? n + " 件（先頭 " + first + " 行目）"
      : "0 件";
}

export function SavedConfigSearch({
  project,
  scope,
  request,
  initial,
}: {
  project: string;
  scope: string;
  request: (path: string, body: object) => Promise<any>;
  initial?: Draft;
}) {
  const [busy, setBusy] = useState(false);
  const [items, setItems] = useState<Item[]>();
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("");
  const summary = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (items) summary.current?.scrollIntoView({ block: "nearest" });
  }, [items]);
  const [term, setTerm] = useState(initial?.term ?? "");
  const [mode, setMode] = useState<SearchMode>(initial?.mode ?? "command");
  const [sensitive, setSensitive] = useState(false);
  const canSearch =
    !!project && !!scope && !!term.trim() && term.length <= 256 && !busy;
  function clearResults() {
    setItems(undefined);
    setFilter("");
    setError("");
  }
  async function search() {
    if (!canSearch) return;
    setBusy(true);
    clearResults();
    try {
      const result: { items: Item[] } = await request(
        "projects/" + encodeURIComponent(project) + "/config-search",
        { scope_id: scope, term, mode, case_sensitive: sensitive },
      );
      setItems(
        [...result.items].sort(
          (a, b) => order.indexOf(a.status) - order.indexOf(b.status),
        ),
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : "検索できませんでした。");
    } finally {
      setBusy(false);
    }
  }
  return (
    <section
      className="ai-collect saved-config-search"
      aria-label="保存済み Config の検索"
    >
      <Title headingLevel="h3">保存済み Config の検索</Title>
      <p>
        ヘッダーで選択した範囲の全機器について、最新の収集成功時の Config
        を調べます。質問文や一覧の絞り込みは適用しません。機器への接続や AI
        への送信はありません。
      </p>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void search();
        }}
      >
        {initial && (
          <small>
            {initial.term
              ? "質問からの候補です。検索語と一致方式を確認・編集してください。"
              : "検索条件を特定できません。探したい設定行かキーワードを指定してください。"}
          </small>
        )}
        <div className="config-search-fields">
          <label>
            検索語
            <input
              value={term}
              disabled={busy}
              maxLength={256}
              autoComplete="off"
              spellCheck={false}
              placeholder="例　feature vpc、router bgp、ntp server"
              onChange={(e) => {
                clearResults();
                setTerm(e.target.value);
              }}
            />
          </label>
          <label>
            一致方式
            <select
              value={mode}
              disabled={busy}
              onChange={(e) => {
                clearResults();
                setMode(e.target.value as SearchMode);
              }}
            >
              <option value="command">コマンド一致</option>
              <option value="contains">部分一致</option>
              <option value="prefix">前方一致</option>
              <option value="exact">完全一致</option>
            </select>
          </label>
        </div>
        <label className="config-search-case">
          <input
            type="checkbox"
            checked={sensitive}
            disabled={busy}
            onChange={(e) => {
              clearResults();
              setSensitive(e.target.checked);
            }}
          />
          大文字・小文字を区別する
        </label>
        <small>
          {mode === "command"
            ? "行頭の語単位で照合し、no / default が付く行も別に数えます。"
            : mode === "contains"
              ? "説明文を含め、行の途中でも一致します。"
              : mode === "prefix"
                ? "行頭から文字列を照合します。"
                : "設定行全体を照合します。"}{" "}
          空白は整えて比較します。秘密値は入力しないでください。
        </small>
        <Button type="submit" isDisabled={!canSearch} isLoading={busy}>
          Config を検索
        </Button>
        {(!project || !scope) && <p>Project と対象範囲を選択してください。</p>}
      </form>
      {error && <Alert variant="danger" isInline title={error} />}
      {items && (
        <>
          <p ref={summary} role="status">
            対象 {items.length} 台 ・
            {order
              .map(
                (k) =>
                  labels[k] +
                  " " +
                  items.filter((i) => i.status === k).length +
                  " 台",
              )
              .join(" ・ ")}
          </p>
          {items.length > 0 && (
            <>
              {items.some(
                (i) => i.status === "unknown" || i.status === "missing",
              ) && (
                <p>
                  未取得・確認不能の機器は判定に含めていません。機器詳細で収集状況と
                  Config の形式、機器名を確認してください。
                </p>
              )}
              <label>
                検索結果の絞り込み
                <select
                  value={filter}
                  onChange={(e) => setFilter(e.target.value)}
                >
                  <option value="">すべて</option>
                  {order
                    .filter((k) => items.some((i) => i.status === k))
                    .map((k) => (
                      <option key={k} value={k}>
                        {labels[k]}
                      </option>
                    ))}
                </select>
              </label>
              <div
                className="ai-health-table"
                tabIndex={0}
                role="region"
                aria-label="機器別の Config 検索結果"
              >
                <table>
                  <thead>
                    <tr>
                      <th>機器</th>
                      <th>結果</th>
                      <th>設定行</th>
                      <th>no / default</th>
                      <th>取得日時</th>
                    </tr>
                  </thead>
                  <tbody>
                    {items
                      .filter((i) => !filter || filter === i.status)
                      .map((i) => (
                        <tr key={i.hostname}>
                          <td>{i.hostname}</td>
                          <td>{labels[i.status]}</td>
                          <td>{count(i.positive, i.first_positive)}</td>
                          <td>{count(i.modifier, i.first_modifier)}</td>
                          <td>
                            {i.collected_at ? (
                              <details>
                                <summary>
                                  {new Date(i.collected_at).toLocaleString(
                                    "ja-JP",
                                  )}
                                </summary>
                                記録 ID {i.record_id}
                              </details>
                            ) : (
                              "—"
                            )}
                            {i.newer_unsuccessful && (
                              <strong>直近の収集は未成功</strong>
                            )}
                          </td>
                        </tr>
                      ))}
                  </tbody>
                </table>
              </div>
              <small>
                行番号は「機器一覧」の機器詳細で同じ取得日時の秘密値を除いた
                Config
                を開いて確認してください。現在の稼働状態は判定していません。
              </small>
            </>
          )}
        </>
      )}
    </section>
  );
}
