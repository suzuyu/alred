import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
} from "@patternfly/react-core";
import { downloadFile } from "./download";

/** Paged immutable CSV results, verified and filtered by the server. */
export function ArtifactTable({
  ident,
  file,
  request,
}: {
  ident: string;
  file?: { id: string; path: string };
  request: (path: string, body?: object) => Promise<any>;
}) {
  const searchId = React.useId();
  const [column, setColumn] = useState("");
  const [value, setValue] = useState("");
  const [filterDraft, setFilterDraft] = useState("");
  const [sort, setSort] = useState<{
    column: number;
    descending: boolean;
  } | null>(null);
  const [page, setPage] = useState(0),
    [query, setQuery] = useState(""),
    [draft, setDraft] = useState("");
  const [data, setData] = useState<any>(null),
    [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    setColumn("");
    setValue("");
    setFilterDraft("");
    setSort(null);
    setPage(0);
    setQuery("");
    setDraft("");
  }, [ident, file?.id]);
  const base = `jobs/${ident}/artifacts/${file?.id}`;
  useEffect(() => {
    let active = true;
    setData(null);
    setError("");
    if (!file) return;
    setBusy(true);
    request(
      `${base}?table=true&page=${page}&query=${encodeURIComponent(query)}&value=${encodeURIComponent(value)}${column !== "" ? "&column=" + column : ""}${sort ? "&sort_column=" + sort.column + "&descending=" + sort.descending : ""}`,
    )
      .then((v) => {
        if (active) setData(v.table);
      })
      .catch((e) => {
        if (active) setError(e.message);
      })
      .finally(() => {
        if (active) setBusy(false);
      });
    return () => {
      active = false;
    };
  }, [ident, file?.id, page, query, column, value, sort]);
  if (!file) return <p>この世代では表が生成されていません。</p>;
  return (
    <section aria-label="構成資料の表">
      <FormGroup label="表内を検索" fieldId={searchId}>
        <TextInput
          id={searchId}
          value={draft}
          onChange={(_, v) => setDraft(v)}
        />
        <Button
          isDisabled={busy}
          onClick={() => {
            setPage(0);
            setQuery(draft);
          }}
        >
          検索
        </Button>
      </FormGroup>
      {data && (
        <div className="alred-table-toolbar">
          <FormGroup label="絞り込む列">
            <FormSelect
              aria-label="絞り込む列"
              value={column}
              onChange={(_, v) => {
                setColumn(v);
                setPage(0);
              }}
            >
              <FormSelectOption value="" label="列を選択（絞り込みなし）" />
              {data.columns.map((v: string, i: number) => (
                <FormSelectOption key={i} value={String(i)} label={v} />
              ))}
            </FormSelect>
          </FormGroup>
          <FormGroup label="部分一致で絞り込み">
            <TextInput
              aria-label="列の部分一致フィルター"
              placeholder="列を選択して検索文字を入力"
              value={filterDraft}
              isDisabled={column === ""}
              onChange={(_, v) => {
                setFilterDraft(v);
              }}
            />
          </FormGroup>
          <Button
            isDisabled={busy}
            onClick={() => {
              setValue(filterDraft);
              setPage(0);
            }}
          >
            列条件を適用
          </Button>
          <Button
            variant="link"
            onClick={() => {
              setFilterDraft("");
              setColumn("");
              setValue("");
              setSort(null);
              setPage(0);
            }}
          >
            列条件を解除
          </Button>
        </div>
      )}
      {error && <Alert isInline variant="danger" title={error} />}
      {busy && <p role="status">表を読み込み中です。</p>}
      {data && (
        <>
          <p>
            {data.matched} 件 / 全 {data.total} 件（{page + 1} ページ）
          </p>
          {data.cells_truncated && (
            <Alert
              isInline
              variant="warning"
              title="長いセルは表示を省略しています。原本 CSV で確認できます。"
            />
          )}
          <div
            className="alred-table-scroll"
            role="region"
            aria-label="構成資料のスクロール領域"
            tabIndex={0}
          >
            <table className="alred-data-table" aria-label={file.path}>
              <thead>
                <tr>
                  {data.columns.map((v: string, i: number) => (
                    <th
                      scope="col"
                      aria-label={v}
                      key={i}
                      aria-sort={
                        sort?.column === i
                          ? sort.descending
                            ? "descending"
                            : "ascending"
                          : "none"
                      }
                    >
                      <Button
                        variant="link"
                        onClick={() => {
                          setPage(0);
                          setSort({
                            column: i,
                            descending: sort?.column === i && !sort.descending,
                          });
                        }}
                      >
                        {v}{" "}
                        {sort?.column === i
                          ? sort.descending
                            ? "▼"
                            : "▲"
                          : "↕"}
                      </Button>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {data.rows.map((row: string[], i: number) => (
                  <tr key={i}>
                    {row.map((v, n) => (
                      <td key={n}>{v}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {!data.rows.length && (
            <p>
              条件に一致する設定は記録されていません。取得元と未取得機器も確認してください。
            </p>
          )}
          <Button
            isDisabled={busy || page === 0}
            onClick={() => setPage(page - 1)}
          >
            前のページ
          </Button>
          <Button
            isDisabled={busy || !data.has_next}
            onClick={() => setPage(page + 1)}
          >
            次のページ
          </Button>
        </>
      )}
      <Button
        variant="link"
        onClick={() =>
          void downloadFile(request, base).catch((e) => setError(e.message))
        }
      >
        CSV をダウンロード
      </Button>
    </section>
  );
}
