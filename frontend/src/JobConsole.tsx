import React, { useEffect, useState, useRef } from "react";
import {
  Alert,
  Button,
  Checkbox,
  NumberInput,
  Title,
} from "@patternfly/react-core";
type Request = (path: string, body?: object) => Promise<any>;
export function JobConsole({
  ident,
  request,
}: {
  ident: string;
  request: Request;
}) {
  const [open, setOpen] = useState(false),
    [maximized, setMaximized] = useState(false);
  const [items, setItems] = useState<any[]>([]),
    [hosts, setHosts] = useState<string[]>([]);
  const [selected, setSelected] = useState<string[]>([]),
    [columns, setColumns] = useState(2);
  const [error, setError] = useState(""),
    [available, setAvailable] = useState(false);
  const [following, setFollowing] = useState(true),
    [updated, setUpdated] = useState<number | null>(null);
  const panes = useRef<Record<string, HTMLPreElement | null>>({});
  const automaticSelection = useRef(true);
  const liveSeen = useRef(false);
  const [automatic, setAutomatic] = useState(true);
  const [hostProgress, setHostProgress] = useState<Record<string, any> | null>(
    null,
  );
  const [displayEnded, setDisplayEnded] = useState(false);
  const [jobEnded, setJobEnded] = useState(false);
  const [height, setHeight] = useState(55);
  useEffect(() => {
    if (!open || !maximized) return;
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = previous;
    };
  }, [open, maximized]);
  useEffect(() => {
    if (!automaticSelection.current) return;
    if (!liveSeen.current || !hostProgress) {
      setSelected(hosts.slice(0, 4));
      return;
    }
    if (jobEnded) {
      setSelected([]);
      setDisplayEnded(true);
      return;
    }
    const active = hosts.filter((h) =>
      ["connecting", "collecting"].includes(hostProgress[h]?.state),
    );
    setSelected((old) =>
      [
        ...old.filter((h) => active.includes(h)),
        ...active.filter((h) => !old.includes(h)),
      ].slice(0, 4),
    );
    setDisplayEnded(
      Object.values(hostProgress).length > 0 &&
        Object.values(hostProgress).every((v) =>
          ["succeeded", "failed"].includes(v.state),
        ),
    );
  }, [hosts, hostProgress, automatic, jobEnded]);
  useEffect(() => {
    if (!open) return;
    let active = true;
    let source: EventSource | undefined;
    let reconnectTimer: ReturnType<typeof setTimeout> | undefined;
    let renewing = false;
    automaticSelection.current = true;
    liveSeen.current = false;
    setAutomatic(true);
    setHostProgress(null);
    setDisplayEnded(false);
    setJobEnded(false);
    setItems([]);
    setHosts([]);
    setSelected([]);
    setError("");
    setUpdated(null);
    function receive(value: any) {
      if (!active) return;
      clearTimeout(reconnectTimer);
      reconnectTimer = undefined;
      renewing = false;
      if (["queued", "running", "cancel_requested"].includes(value.state))
        liveSeen.current = true;
      if (value.caught_up) {
        if (value.progress?.hosts) setHostProgress(value.progress.hosts);
        setJobEnded(
          ["succeeded", "failed", "cancelled", "unknown"].includes(value.state),
        );
      }
      setAvailable(value.available);
      setError("");
      setUpdated(Date.now());
      if (value.items.length) {
        setItems((old) => [...old, ...value.items].slice(-300));
        const found = value.items.map((e: any) => e.host) as string[];
        setHosts((old) => [...new Set([...old, ...found])]);
      }
    }
    function clear(message: string) {
      if (!active) return;
      clearTimeout(reconnectTimer);
      reconnectTimer = undefined;
      setItems([]);
      setHosts([]);
      setSelected([]);
      setError(message);
    }
    async function connect() {
      try {
        const initial = await request(`jobs/${ident}/console?offset=0`);
        if (!active) return;
        receive(initial);
        source = new EventSource(
          `/api/v1/jobs/${encodeURIComponent(ident)}/console-stream?offset=${initial.next_offset}`,
        );
        source.addEventListener("console", (event) =>
          receive(JSON.parse((event as MessageEvent).data)),
        );
        source.addEventListener("complete", () => source?.close());
        source.addEventListener("renew", () => {
          renewing = true;
        });
        source.addEventListener("stream-error", (event) => {
          source?.close();
          const value = JSON.parse((event as MessageEvent).data);
          clear(`${value.message} [${value.code}]`);
        });
        source.onerror = () => {
          // A normal bounded SSE renewal is not an execution failure.
          // Keep received output; native EventSource resumes with Last-Event-ID.
          if (reconnectTimer !== undefined) return;
          reconnectTimer = setTimeout(
            () => {
              if (active)
                setError(
                  "コンソールを再接続中です。表示済みログは保持しています。機器操作は再実行しません。",
                );
            },
            renewing ? 10000 : 5000,
          );
        };
      } catch (e) {
        clear((e as Error).message);
      }
    }
    void connect();
    return () => {
      active = false;
      clearTimeout(reconnectTimer);
      source?.close();
    };
  }, [open, ident]);
  useEffect(() => {
    if (following)
      Object.values(panes.current).forEach((p) => {
        if (p) p.scrollTop = p.scrollHeight;
      });
  }, [items, following, selected]);
  function text(host: string) {
    return items
      .filter((e) => e.host === host)
      .map((e) =>
        [
          `#${e.sequence} ${new Date(e.recorded_at * 1000).toLocaleTimeString()} ${e.type.endsWith("started") ? "実行開始" : "応答受領"} ${e.status || ""}`,
          e.type.endsWith("started") && e.command
            ? `${e.prompt || host + "#"} ${e.command.trimStart()}`
            : "",
          e.response || "",
          e.type.endsWith("completed")
            ? e.status === "UNKNOWN"
              ? "[応答未確認：完了プロンプトは補完しません]"
              : e.prompt_after || ""
            : "",
          e.truncated
            ? "[表示本文を省略。完全な収集成果物を確認してください。]"
            : "",
        ]
          .filter(Boolean)
          .join("\n"),
      )
      .join("\n\n")
      .split("\n")
      .slice(-500)
      .join("\n");
  }
  function download() {
    const output =
      `job: ${ident}\n取得日時: ${new Date().toISOString()}\n選択機器・受信済み範囲のみ。実行完了と完全性を保証するログではありません。\n\n` +
      selected.map((h) => `=== ${h} ===\n${text(h)}`).join("\n\n");
    const url = URL.createObjectURL(
      new Blob([output], { type: "text/plain;charset=utf-8" }),
    );
    const a = document.createElement("a");
    a.href = url;
    a.download = `console-${ident}.txt`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return (
    <>
      <Button variant="secondary" onClick={() => setOpen(true)}>
        実行状況・ログを開く
      </Button>
      {open && (
        <section
          className={`job-console ${maximized ? "maximized" : ""}`}
          aria-label="実行コンソール"
          style={maximized ? undefined : { height: `${height}vh` }}
        >
          <div className="console-toolbar">
            <Title headingLevel="h2">実行状況・ログ</Title>
            <Button variant="secondary" onClick={() => setMaximized((v) => !v)}>
              {maximized ? "元の大きさ" : "最大化"}
            </Button>
            <Button variant="secondary" onClick={() => setOpen(false)}>
              コンソールを閉じる
            </Button>
          </div>
          <p>
            job: {ident} · 閲覧専用 ·{" "}
            {updated
              ? `最終受信 ${new Date(updated).toLocaleTimeString()}`
              : "接続中"}
          </p>
          <p>
            直近 300 イベント・各枠 500 行。「ホスト名 #
            コマンド」は送信内容から作る再現表示です。括弧内の設定モードも再現であり、実際の機器プロンプトや状態を保証しません。
          </p>
          {error && (
            <Alert isInline variant="danger" title={error}>
              表示が復帰しない場合は、認証・権限・通信を確認して開き直してください。
            </Alert>
          )}
          {!available && !error && (
            <p>実行開始前、またはコンソール記録がない実行です。</p>
          )}
          {automatic && displayEnded && (
            <p role="status">表示終了。完了ログは右の機器から選択できます。</p>
          )}
          {automatic &&
            liveSeen.current &&
            hostProgress &&
            !selected.length &&
            !displayEnded && <p>次の機器の開始を待っています。</p>}
          <div className="console-toolbar">
            <Checkbox
              id={`console-auto-${ident}`}
              label="実行中の機器へ自動切替"
              isChecked={automatic}
              onChange={(_, v) => {
                automaticSelection.current = v;
                setAutomatic(v);
              }}
            />
            <span>列数</span>
            <NumberInput
              value={columns}
              min={1}
              max={8}
              inputName="コンソール列数"
              inputAriaLabel="コンソール列数"
              onMinus={() => setColumns(Math.max(1, columns - 1))}
              onPlus={() => setColumns(Math.min(8, columns + 1))}
              onChange={(e) =>
                setColumns(
                  Math.max(
                    1,
                    Math.min(
                      8,
                      Number((e.target as HTMLInputElement).value) || 1,
                    ),
                  ),
                )
              }
            />
            {!maximized && (
              <label>
                パネルの高さ{" "}
                <input
                  type="range"
                  min="30"
                  max="95"
                  value={height}
                  onChange={(e) => setHeight(Number(e.target.value))}
                  aria-label="コンソールの高さ"
                />
              </label>
            )}
            <Checkbox
              id={`console-follow-${ident}`}
              label="表示を自動追従"
              isChecked={following}
              onChange={(_, v) => setFollowing(v)}
            />
            <Button
              variant="secondary"
              isDisabled={!items.length || !selected.length}
              onClick={download}
            >
              表示範囲を TXT で取得
            </Button>
          </div>
          <div className="console-body">
            <div
              className="console-panes"
              style={{
                gridTemplateColumns: `repeat(${Math.min(columns, selected.length || 1)}, minmax(0,1fr))`,
              }}
            >
              {selected.map((host) => (
                <section key={host} aria-label={`コンソール ${host}`}>
                  <strong>{host}</strong>
                  <pre
                    ref={(element) => {
                      panes.current[host] = element;
                    }}
                    tabIndex={0}
                  >
                    {text(host) || "応答待ち"}
                  </pre>
                </section>
              ))}
            </div>
            <aside aria-label="コンソールの対象機器">
              {hosts.map((host) => (
                <Checkbox
                  key={host}
                  id={`console-${host}-${ident}`}
                  label={host}
                  isChecked={selected.includes(host)}
                  onChange={(_, v) => {
                    automaticSelection.current = false;
                    setAutomatic(false);
                    setSelected((old) =>
                      v ? [...old, host] : old.filter((h) => h !== host),
                    );
                  }}
                />
              ))}
            </aside>
          </div>
        </section>
      )}
    </>
  );
}
