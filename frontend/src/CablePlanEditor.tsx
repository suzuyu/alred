import React, { useEffect, useState } from "react";
import { Alert, Button, Checkbox, TextInput } from "@patternfly/react-core";

const identity = [
  "CableID",
  "FromDeviceID",
  "FromPort",
  "ToDeviceID",
  "ToPort",
];
const fields = [
  ["PlannedFromSFP", "From SFP"],
  ["PlannedToSFP", "To SFP"],
  ["PlannedSpecification", "ケーブル規格"],
  ["PlannedCategory", "用途種別"],
  ["PlannedPatch", "パッチ経路"],
  ["PlannedLengthM", "長さ (m)"],
];
type Row = Record<string, string>;
export type CableDraft = { key: string; rows: Record<string, Row> };
export function cableCSV(rows: Row[]) {
  const columns = [...identity, ...fields.map(([key]) => key)];
  const cell = (s: string) => `"${s.replaceAll('"', '""')}"`;
  return (
    columns.join(",") +
    "\n" +
    rows.map((r) => columns.map((k) => cell(r[k] || "")).join(",")).join("\n") +
    "\n"
  );
}

export function CablePlanEditor({
  ident,
  file,
  group,
  request,
  draft,
  apply,
}: {
  ident: string;
  file?: { id: string };
  group: string;
  request: (path: string, body?: object) => Promise<any>;
  draft: React.MutableRefObject<CableDraft | null>;
  apply: (csv: string) => void;
}) {
  const [selected, setSelected] = useState<Record<string, Row>>(() =>
    draft.current?.key === ident ? draft.current.rows : {},
  );
  const [revision, setRevision] = useState(0);
  const [notice, setNotice] = useState("");
  const [saving, setSaving] = useState(false);
  const [cli, setCLI] = useState("");
  async function persist(save: boolean) {
    if (!file) return;
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const result = await request(
        `jobs/${ident}/cable-draft` +
          (save ? "" : `?artifact_id=${encodeURIComponent(file.id)}`),
        save
          ? {
              artifact_id: file.id,
              revision,
              csv: cableCSV(Object.values(selected)),
            }
          : undefined,
      );
      setRevision(result.revision);
      setCLI(result.cli);
      if (!save)
        setSelected(
          Object.fromEntries(result.rows.map((row: Row) => [row.CableID, row])),
        );
      setNotice(
        save
          ? `下書きを保存しました（版 ${result.revision}）。`
          : result.revision
            ? `保存済み下書きを読み込みました（版 ${result.revision}）。`
            : "保存済み下書きはありません。",
      );
    } catch (error) {
      setError((error as Error).message);
    } finally {
      setSaving(false);
    }
  }
  const [page, setPage] = useState(0),
    [query, setQuery] = useState(""),
    [search, setSearch] = useState("");
  const [data, setData] = useState<any>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  useEffect(() => {
    draft.current = { key: ident, rows: selected };
  }, [ident, selected]);
  useEffect(() => {
    setPage(0);
    setQuery("");
    setSearch("");
  }, [file?.id, group]);
  useEffect(() => {
    let active = true;
    setData(null);
    setError("");
    if (!file) {
      setBusy(false);
      return;
    }
    setBusy(true);
    void request(
      `jobs/${ident}/artifacts/${file.id}?table=true&page=${page}&cable_group=${encodeURIComponent(group)}&query=${encodeURIComponent(query)}`,
    )
      .then((v) => {
        if (active) {
          if (v.table.cells_truncated)
            throw new Error(
              "省略されたセルがあります。元の CSV を確認して計画してください。",
            );
          setData(v.table);
        }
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
  }, [ident, file?.id, group, page, query]);
  const rows: Row[] =
    data?.rows.map((r: string[]) =>
      Object.fromEntries(data.columns.map((c: string, i: number) => [c, r[i]])),
    ) || [];
  function choose(row: Row, yes: boolean) {
    setSelected((old) => {
      const value = { ...old };
      if (yes)
        value[row.CableID] = Object.fromEntries(
          [...identity, ...fields.map(([key]) => key)].map((k) => [
            k,
            row[k] || "",
          ]),
        );
      else delete value[row.CableID];
      return value;
    });
  }
  function submit() {
    const values = Object.values(selected);
    if (!values.length) return;
    for (const row of values) {
      const length = row.PlannedLengthM;
      if (
        length &&
        (!Number.isFinite(Number(length)) ||
          Number(length) <= 0 ||
          Number(length) > 100000)
      ) {
        setError("長さは 0 より大きく 100,000 m 以下にしてください。");
        return;
      }
    }
    const csv = cableCSV(values);
    if (new TextEncoder().encode(csv).length > 4 * 1024 ** 2) {
      setError("計画 CSV が 4 MiB を超えています。対象を分割してください。");
      return;
    }
    apply(csv);
  }
  return (
    <section aria-label="ケーブル工事計画の編集">
      <h3>工事計画の編集</h3>
      <p>
        観測値は変更しません。選択した行だけを今回の計画へ渡します。選択しない既存計画は自動継承しません。未確定候補の編集で接続が確定することはありません。
      </p>
      <p>
        規格の例: Cat6、Cat6A、OS2、OM4。用途種別の例:
        Service、Storage、Management。SFP
        未入力は観測値を照合に使用します。適合や工事完了の保証ではありません。
      </p>
      <Alert
        isInline
        variant="info"
        title="下書きは明示保存できます。保存前の編集はページ移動・再読込で失われます。別の観測世代へ自動で引き継ぎません。保存済みの版がある場合は先に読み込んでください。"
      />
      {error && <Alert isInline variant="danger" title={error} />}
      {notice && <Alert isInline variant="success" title={notice} />}
      <Button
        isDisabled={busy || saving || !file}
        isLoading={saving}
        onClick={() => void persist(true)}
      >
        工事計画の下書きを保存
      </Button>
      <Button
        isDisabled={busy || saving || !file}
        onClick={() => void persist(false)}
      >
        保存済み工事計画を読み込む
      </Button>
      {cli && (
        <details>
          <summary>同等の CLI（下書き読込）</summary>
          <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
            {cli}
          </pre>
          <Button
            onClick={() =>
              void navigator.clipboard
                .writeText(cli)
                .catch(() =>
                  setError(
                    "コピーできませんでした。表示コマンドを選択してコピーしてください。",
                  ),
                )
            }
          >
            CLI をコピー
          </Button>
        </details>
      )}
      <label>
        計画対象の検索
        <TextInput
          aria-label="計画対象の検索"
          value={search}
          onChange={(_, value) => setSearch(value)}
        />
      </label>
      <Button
        isDisabled={busy}
        onClick={() => {
          setQuery(search);
          setPage(0);
        }}
      >
        計画対象を検索
      </Button>
      <p>計画対象: {Object.keys(selected).length} 接続</p>
      <div
        className="alred-table-scroll"
        role="region"
        aria-label="工事計画のスクロール領域"
        tabIndex={0}
      >
        <table className="alred-data-table" aria-label="ケーブル工事計画">
          <thead>
            <tr>
              <th>計画対象</th>
              <th>接続（観測）</th>
              {fields.map(([key, label]) => (
                <th key={key}>{label}（計画）</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.CableID}>
                <td>
                  <Checkbox
                    id={`cable-plan-${r.CableID}`}
                    aria-label={`${r.CableID} を計画`}
                    isChecked={!!selected[r.CableID]}
                    isDisabled={saving}
                    onChange={(_, v) => choose(r, v)}
                  />
                </td>
                <td>
                  {r.FromHostname} {r.FromPort} → {r.ToHostname} {r.ToPort}
                  <br />
                  観測 SFP: {r.FromSFP} / {r.ToSFP}
                </td>
                {fields.map(([key, label]) => (
                  <td key={key}>
                    <TextInput
                      aria-label={`${r.CableID} ${label}`}
                      value={selected[r.CableID]?.[key] ?? r[key] ?? ""}
                      maxLength={120}
                      isDisabled={saving || !selected[r.CableID]}
                      onChange={(_, value) =>
                        setSelected((old) => ({
                          ...old,
                          [r.CableID]: { ...old[r.CableID], [key]: value },
                        }))
                      }
                    />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!busy && !rows.length && (
        <p>編集できる接続がありません。対象・収集情報を確認してください。</p>
      )}
      <Button isDisabled={busy || !page} onClick={() => setPage(page - 1)}>
        計画の前のページ
      </Button>
      <Button
        isDisabled={busy || !data?.has_next}
        onClick={() => setPage(page + 1)}
      >
        計画の次のページ
      </Button>
      <Button
        isDisabled={busy || saving || !Object.keys(selected).length}
        onClick={submit}
      >
        計画を一括更新の入力へ反映
      </Button>
    </section>
  );
}
