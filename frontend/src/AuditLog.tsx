import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Form,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";

type Filters = {
  start: string;
  end: string;
  actor: string;
  action: string;
  outcome: string;
};
type Event = {
  id: number;
  at: string;
  actor: string | null;
  username: string | null;
  action: string;
  outcome: string;
  detail: string;
};
type Result = {
  items: Event[];
  snapshot_id: number;
  snapshot_hash: string;
  next_before_id: number | null;
  source: string;
  cli: Record<string, string>;
};
type Props = {
  busy: boolean;
  request: (path: string, body?: object) => Promise<any>;
};
export function AuditLog({ busy, request }: Props) {
  const [filters, setFilters] = useState<Filters>({
    start: "",
    end: "",
    actor: "",
    action: "",
    outcome: "",
  });
  const [data, setData] = useState<Result | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [format, setFormat] = useState("csv");
  const [history, setHistory] = useState<(number | null)[]>([null]);
  const [cli, setCli] = useState(false),
    [source, setSource] = useState(false);
  const generation = useRef(0);
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  function queryFilters() {
    return Object.fromEntries(
      Object.entries(filters)
        .filter(([, v]) => v)
        .map(([k, v]) => [
          k,
          k === "start" || k === "end" ? new Date(v).toISOString() : v,
        ]),
    );
  }
  function update(name: keyof Filters, value: string) {
    generation.current++;
    setFilters((previous) => ({ ...previous, [name]: value }));
    setData(null);
    setNotice("");
    setError("");
    setHistory([null]);
    setCli(false);
    setSource(false);
  }
  async function load(
    before: number | null = null,
    nextHistory: (number | null)[] = [null],
    reuse = false,
  ) {
    const ticket = ++generation.current;
    const anchor: Record<string, string> =
      reuse && data
        ? {
            snapshot_id: String(data.snapshot_id),
            snapshot_hash: data.snapshot_hash,
          }
        : {};
    setData(null);
    setError("");
    setNotice("");
    try {
      const result = await request(
        "admin/audit?" +
          new URLSearchParams({
            ...queryFilters(),
            ...anchor,
            ...(before !== null ? { before_id: String(before) } : {}),
          }),
      );
      if (ticket === generation.current) {
        setData(result);
        setHistory(nextHistory);
      }
    } catch (e) {
      if (ticket === generation.current) setError((e as Error).message);
    }
  }
  useEffect(() => {
    void load();
    return () => {
      generation.current++;
    };
  }, []);
  async function download() {
    if (!data) return;
    const ticket = generation.current;
    setError("");
    setNotice("");
    try {
      const result = await request("admin/audit/export", {
        ...queryFilters(),
        format,
        snapshot_id: data.snapshot_id,
        snapshot_hash: data.snapshot_hash,
      });
      if (ticket !== generation.current) return;
      const content = Uint8Array.from(atob(result.content_base64), (c) =>
        c.charCodeAt(0),
      );
      const url = URL.createObjectURL(new Blob([content]));
      const a = document.createElement("a");
      a.href = url;
      a.download = result.filename;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      setNotice(`${result.count} 件を取得しました。SHA-256: ${result.sha256}`);
    } catch (e) {
      if (ticket === generation.current) {
        setError((e as Error).message);
        setData(null);
      }
    }
  }
  return (
    <Card>
      <CardBody>
        <Title headingLevel="h1">監査ログ</Title>
        <p>
          システム管理者向けの全 WebUI の記録です。ヘッダーの
          Project・基盤・機器範囲では絞り込みません。
        </p>
        <p>
          日時入力は端末の timezone（{timezone}）、記録の表示は UTC
          です。終了日時はその時刻を含みません。
        </p>
        <Form
          style={{
            display: "grid",
            gridTemplateColumns:
              "repeat(auto-fit, minmax(min(100%, 18rem), 1fr))",
            gap: "1rem",
            alignItems: "end",
          }}
          onSubmit={(e) => {
            e.preventDefault();
            void load();
          }}
        >
          {(
            [
              ["start", "開始日時"],
              ["end", "終了日時"],
              ["actor", "実行者（部分一致）"],
              ["action", "操作（部分一致）"],
            ] as [keyof Filters, string][]
          ).map(([name, label]) => (
            <FormGroup key={name} label={label} fieldId={"audit-" + name}>
              <TextInput
                id={"audit-" + name}
                type={
                  name === "start" || name === "end" ? "datetime-local" : "text"
                }
                value={filters[name]}
                maxLength={128}
                isDisabled={busy}
                onChange={(_, v) => update(name, v)}
              />
            </FormGroup>
          ))}
          <FormGroup label="結果" fieldId="audit-outcome">
            <FormSelect
              id="audit-outcome"
              value={filters.outcome}
              isDisabled={busy}
              onChange={(_, v) => update("outcome", v)}
            >
              <FormSelectOption value="" label="すべて" />
              {[
                "success",
                "failed",
                "denied",
                "rejected",
                "restricted",
                "rate_limited",
              ].map((value) => (
                <FormSelectOption key={value} value={value} label={value} />
              ))}
            </FormSelect>
          </FormGroup>
          <Button type="submit" isDisabled={busy} isLoading={busy}>
            検索・更新
          </Button>
        </Form>
        {error && <Alert isInline variant="danger" title={error} />}
        {notice && <Alert isInline variant="success" title={notice} />}
        {data && (
          <>
            <p>
              表示 {data.items.length} 件（50
              件ずつ・新しい順）。新しい記録は「検索・更新」で取得します。
            </p>
            {!data.items.length ? (
              <p>検索条件に一致する記録はありません。</p>
            ) : (
              <div
                className="account-table-scroll"
                tabIndex={0}
                style={{ maxHeight: "32rem", overflow: "auto" }}
              >
                <table
                  className="account-table"
                  aria-label="監査記録"
                  style={{ minWidth: "60rem" }}
                >
                  <thead>
                    <tr>
                      {[
                        "ID",
                        "日時（UTC）",
                        "実行者",
                        "操作",
                        "結果",
                        "記録内容",
                      ].map((s) => (
                        <th key={s}>{s}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {data.items.map((event) => (
                      <tr key={event.id}>
                        <th scope="row">{event.id}</th>
                        <td>{event.at}</td>
                        <td>
                          {event.username || event.actor || "未認証／システム"}
                          {event.username && (
                            <details>
                              <summary>actor ID</summary>
                              {event.actor}
                            </details>
                          )}
                        </td>
                        <td>{event.action}</td>
                        <td>{event.outcome}</td>
                        <td>
                          <details>
                            <summary>詳細を表示</summary>
                            <pre
                              style={{
                                whiteSpace: "pre-wrap",
                                overflowWrap: "anywhere",
                                maxWidth: "30rem",
                              }}
                            >
                              {event.detail || "追加情報なし"}
                            </pre>
                          </details>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <Button
              variant="secondary"
              isDisabled={busy || history.length < 2}
              onClick={() => {
                const previous = history.slice(0, -1);
                void load(previous[previous.length - 1], previous, true);
              }}
            >
              前のページ
            </Button>
            <span> {history.length} ページ </span>
            <Button
              variant="secondary"
              isDisabled={busy || data.next_before_id === null}
              onClick={() =>
                void load(
                  data.next_before_id,
                  [...history, data.next_before_id],
                  true,
                )
              }
            >
              次のページ
            </Button>
            <Title headingLevel="h2">検索条件の記録をダウンロード</Title>
            <p>
              現在のページだけでなく、検索時点の上限 ID
              までの保存中の記録を取得します。上限は 10,000 件・8 MiB
              です。保持期間で削除済みの記録は取得できません。
            </p>
            <FormGroup label="取得形式" fieldId="audit-format">
              <FormSelect
                id="audit-format"
                value={format}
                isDisabled={busy}
                onChange={(_, v) => setFormat(v)}
              >
                <FormSelectOption value="csv" label="CSV" />
                <FormSelectOption value="jsonl" label="JSONL" />
              </FormSelect>
            </FormGroup>
            <Button isDisabled={busy} onClick={() => void download()}>
              監査ログをダウンロード
            </Button>
            <div>
              <Button variant="link" onClick={() => setCli(!cli)}>
                同等の CLI
              </Button>
            </div>
            {cli && (
              <>
                <p>
                  サーバーの管理データ所有者が実行します。既存の出力ファイルは上書きしません。
                </p>
                <pre
                  style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                >
                  {data.cli[format]}
                </pre>
              </>
            )}
            <Button variant="link" onClick={() => setSource(!source)}>
              表示ソースデータ
            </Button>
            {source && (
              <p style={{ overflowWrap: "anywhere" }}>{data.source}</p>
            )}
          </>
        )}
      </CardBody>
    </Card>
  );
}
