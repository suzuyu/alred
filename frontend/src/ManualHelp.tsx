import React, { useEffect, useRef, useState } from "react";
import { Button } from "@patternfly/react-core";
import "./reader.css";

type Chapter = {
  id: string;
  book: string;
  heading: string;
  level: number;
  terms: string[];
  blocks: ([string, string] | ["table", string[][]])[];
};
type Book = { version: string; chapters: Chapter[] };
const normalized = (s: string) =>
  s.normalize("NFKC").toLowerCase().replace(/\s/g, "");

const related: Record<string, string[]> = {
  restore: ["switch"],
  switch: ["restore"],
  backup: ["restore"],
  "provider-overview": ["provider", "model", "local-http", "grant", "timeout"],
  "cli-examples": ["hosts", "bastion"],
  results: ["insights", "check-exceptions"],
  "check-exceptions": ["results", "insights"],
  insights: ["results"],
  collect: ["bastion", "hosts"],
  provider: ["model", "grant"],
  model: ["timeout", "output"],
};

function Text({ s, word }: { s: string; word: string }) {
  const token = word.trim().replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const pattern = token ? new RegExp("(" + token + ")", "gi") : null;
  const mark = (part: string) =>
    pattern
      ? part
          .split(pattern)
          .map((v, i) => (i % 2 ? <mark key={i}>{v}</mark> : v))
      : part;
  return (
    <>
      {s
        .split(/(`[^`]+`|\*\*[^*]+\*\*)/g)
        .map((v, i) =>
          i % 2 === 0 ? (
            <React.Fragment key={i}>{mark(v)}</React.Fragment>
          ) : v.startsWith("`") ? (
            <code key={i}>{mark(v.slice(1, -1))}</code>
          ) : (
            <strong key={i}>{mark(v.slice(2, -2))}</strong>
          ),
        )}
    </>
  );
}

function Example({ code }: { code: string }) {
  const [notice, set] = useState("");
  return (
    <div className="reader-example">
      <pre>
        <code>{code}</code>
      </pre>
      <Button
        size="sm"
        variant="secondary"
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(code);
            set("コピーしました");
          } catch {
            set("コードを選択してコピーしてください。");
          }
        }}
      >
        コードをコピー
      </Button>{" "}
      <span role="status">{notice}</span>
    </div>
  );
}

export function ManualHelp({
  api,
  topic,
  label,
  footer = false,
}: {
  api: (path: string) => Promise<any>;
  topic?: string;
  label?: string;
  footer?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null),
    article = useRef<HTMLElement>(null);
  const [query, setQuery] = useState(""),
    [doc, setDoc] = useState<Book>(),
    [error, setError] = useState(""),
    [current, setCurrent] = useState(""),
    [wide, setWide] = useState(footer);
  const generation = useRef(0);
  const word = normalized(query);
  const priority = (c: Chapter) =>
    c.terms.some((t) => normalized(t) === word)
      ? 0
      : normalized(c.heading).includes(word)
        ? 1
        : 2;
  const matches =
    doc?.chapters.filter(
      (c) =>
        !word ||
        normalized(
          [c.heading, ...c.terms, ...c.blocks.flat(4)].join(" "),
        ).includes(word),
    ) || [];
  if (word) matches.sort((a, b) => priority(a) - priority(b));
  const chapter = matches.find((c) => c.id === current) || matches[0];
  const groups = [...new Set(matches.map((c) => c.book))];
  async function open(id?: string) {
    const ticket = ++generation.current;
    setQuery("");
    setError("");
    setCurrent(id || "");
    setWide(footer);
    setDoc(undefined);
    ref.current?.showModal();
    try {
      const result: Book = await api("help/reader");
      if (ticket !== generation.current) return;
      if (id && !result.chapters.some((c) => c.id === id))
        setError(
          "この版に指定された章は収録されていません。目次から選び直してください。",
        );
      setDoc(result);
    } catch (e: any) {
      if (ticket === generation.current) setError(e.message);
    }
  }
  useEffect(() => {
    if (!footer) return;
    const id = location.hash.match(/^#help\/([a-z0-9-]{1,64})$/)?.[1];
    if (id) void open(id);
  }, []);
  useEffect(() => {
    article.current?.scrollTo(0, 0);
  }, [chapter?.id]);
  const choose = (id: string) => {
    setQuery("");
    setCurrent(id);
    setError("");
  };
  const title = (c: Chapter) =>
    c.id === "provider"
      ? "推論先の登録と API Key"
      : c.heading.replace(/[`*]/g, "");
  const pos = doc?.chapters.findIndex((c) => c.id === chapter?.id) ?? -1;
  return (
    <>
      <Button variant="link" isInline onClick={() => void open(topic)}>
        {label || (topic ? "ヘルプで読む" : "ヘルプ")}
      </Button>
      <dialog
        aria-label="alred ヘルプ"
        className={"alred-reader" + (wide ? " wide" : "")}
        ref={ref}
        onKeyDown={(e) => {
          e.stopPropagation();
          if (e.key === "Escape" && !e.nativeEvent.isComposing) {
            e.preventDefault();
            ref.current?.close();
          }
        }}
        onClose={() => {
          ++generation.current;
          setDoc(undefined);
          if (footer && location.hash.startsWith("#help/"))
            history.replaceState(null, "", location.pathname + location.search);
        }}
      >
        <header>
          <strong>alred ヘルプ {doc?.version}</strong>
          <Button variant="link" isInline onClick={() => setWide(!wide)}>
            {wide ? "右側に固定" : "専用ページ"}
          </Button>
          {chapter && (
            <a
              href={location.pathname + "#help/" + chapter.id}
              target="_blank"
              rel="noopener noreferrer"
            >
              新しいタブで開く
            </a>
          )}
          <Button
            variant="secondary"
            size="sm"
            onClick={() => ref.current?.close()}
          >
            ヘルプを閉じる
          </Button>
        </header>
        {error && <p role="alert">{error}</p>}
        {doc ? (
          <div className="reader-body">
            <nav aria-label="ヘルプ目次">
              {footer && (
                <Button
                  variant="link"
                  isInline
                  onClick={() => choose("cli-examples")}
                >
                  目的別 CLI コマンド例
                </Button>
              )}
              <input
                type="search"
                aria-label="ヘルプを検索"
                placeholder="章や操作を検索"
                value={query}
                maxLength={80}
                onChange={(e) => {
                  setQuery(e.target.value);
                  setCurrent("");
                  setError("");
                }}
              />
              <label>
                該当する資料（{matches.length} 件）
                <select
                  value={chapter?.id ?? ""}
                  onChange={(e) => setCurrent(e.target.value)}
                >
                  {groups.map((g) => (
                    <optgroup label={g} key={g}>
                      {matches
                        .filter((c) => c.book === g)
                        .map((c) => (
                          <option key={c.id} value={c.id}>
                            {title(c)}
                          </option>
                        ))}
                    </optgroup>
                  ))}
                </select>
              </label>
              <div className="reader-index">
                {groups.map((g) => (
                  <section key={g}>
                    <strong>{g}</strong>
                    {matches
                      .filter((c) => c.book === g)
                      .map((c) => (
                        <button
                          type="button"
                          key={c.id}
                          aria-current={c === chapter ? "location" : undefined}
                          onClick={() => setCurrent(c.id)}
                        >
                          {c.level === 1 ? (
                            "概要"
                          ) : (
                            <Text s={title(c)} word={query} />
                          )}
                        </button>
                      ))}
                  </section>
                ))}
              </div>
            </nav>
            <article ref={article} tabIndex={0}>
              {chapter ? (
                <React.Fragment key={chapter.id}>
                  {chapter.book !== chapter.heading && (
                    <small>{chapter.book}</small>
                  )}
                  <h2>
                    <Text s={title(chapter)} word={query} />
                  </h2>
                  {chapter.blocks.map(([kind, data], i) =>
                    typeof data !== "string" ? (
                      <div className="reader-table" key={i}>
                        <table className="alred-data-table">
                          <thead>
                            <tr>
                              {data[0].map((v, j) => (
                                <th key={j}>
                                  <Text s={v} word={query} />
                                </th>
                              ))}
                            </tr>
                          </thead>
                          <tbody>
                            {data.slice(1).map((r, k) => (
                              <tr key={k}>
                                {r.map((v, j) => (
                                  <td key={j}>
                                    <Text s={v} word={query} />
                                  </td>
                                ))}
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    ) : kind === "code" ? (
                      <Example key={i} code={data} />
                    ) : (
                      <p className={"reader-" + kind} key={i}>
                        <Text s={data} word={query} />
                      </p>
                    ),
                  )}
                  {doc.chapters
                    .slice(pos + 1)
                    .filter(
                      (c) =>
                        c.book === chapter.book &&
                        c.level === chapter.level + 1 &&
                        doc.chapters
                          .slice(pos + 1, doc.chapters.indexOf(c))
                          .every((s) => s.level > chapter.level),
                    )
                    .map((c) => (
                      <p key={c.id}>
                        <Button
                          variant="link"
                          isInline
                          onClick={() => choose(c.id)}
                        >
                          {title(c)}
                        </Button>
                      </p>
                    ))}
                  {doc.chapters
                    .filter((c) => related[chapter.id]?.includes(c.id))
                    .map((c) => (
                      <p key={c.id}>
                        <Button
                          variant="link"
                          isInline
                          onClick={() => choose(c.id)}
                        >
                          関連　{title(c)}
                        </Button>
                      </p>
                    ))}
                  <div className="reader-next">
                    {[pos - 1, pos + 1].map(
                      (k) =>
                        doc.chapters[k] && (
                          <Button
                            key={k}
                            variant="link"
                            isInline
                            onClick={() => choose(doc.chapters[k].id)}
                          >
                            {k < pos ? "前へ　" : "次へ　"}
                            {title(doc.chapters[k])}
                          </Button>
                        ),
                    )}
                  </div>
                </React.Fragment>
              ) : (
                <p role="status">
                  該当する資料がありません。検索語を短くしてください。
                </p>
              )}
            </article>
          </div>
        ) : (
          !error && <p role="status">資料を読み込んでいます…</p>
        )}
      </dialog>
    </>
  );
}
