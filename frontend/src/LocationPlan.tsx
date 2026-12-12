import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
} from "@patternfly/react-core";
import { CliCode, InlineJob } from "./OfflineAnalysis";
import { downloadFile } from "./download";
const fields = [
  "Region",
  "DataCenterName",
  "Floor",
  "Room",
  "Rack",
  "Start-Unit-Number",
  "End-Unit-Number",
  "Power-A",
  "Power-B",
];
const columns = ["DeviceID", "Hostname", ...fields];
const labels: Record<string, string> = {
  Region: "リージョン",
  DataCenterName: "Datacenter",
  Floor: "フロア",
  Room: "機器室",
  Rack: "ラック",
  "Start-Unit-Number": "開始 U",
  "End-Unit-Number": "終了 U",
  "Power-A": "A 系電源",
  "Power-B": "B 系電源",
};
export type LocationDraft = {
  key: string;
  rows: any[];
  selected: string[];
  mode: string;
  uploaded: string;
  job: string;
  preview: any;
  result: any;
};
type Request = (path: string, body?: object) => Promise<any>;
function csv(rows: any[]) {
  return (
    columns.join(",") +
    "\n" +
    rows
      .map((r) =>
        columns
          .map((c) => '"' + String(r[c] ?? "").replaceAll('"', '""') + '"')
          .join(","),
      )
      .join("\n") +
    "\n"
  );
}
export function LocationPlan({
  project,
  scope,
  baseline,
  files,
  request,
  draft,
  onApply,
}: {
  project: string;
  scope: string;
  baseline: string;
  files: any[];
  request: Request;
  draft: React.MutableRefObject<LocationDraft | null>;
  onApply?: (job: string) => void;
}) {
  const draftKey = `${project}/${scope}/${baseline}`;
  const saved = draft.current?.key === draftKey ? draft.current : null;
  const [filter, setFilter] = useState(""),
    [page, setPage] = useState(0);
  const [rows, setRows] = useState<any[]>(saved?.rows || []),
    [selected, setSelected] = useState<string[]>(saved?.selected || []);
  const [mode, setMode] = useState(saved?.mode || "form"),
    [uploaded, setUploaded] = useState(saved?.uploaded || "");
  const [preview, setPreview] = useState<any>(saved?.preview || null),
    [job, setJob] = useState(saved?.job || "");
  const [result, setResult] = useState<any>(saved?.result || null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [showCli, setShowCli] = useState(false);
  const [history, setHistory] = useState<any[]>([]),
    [historyChoice, setHistoryChoice] = useState("");
  const [historyCursor, setHistoryCursor] = useState<number | null>(null);
  const historyBase = `jobs?project_id=${encodeURIComponent(project)}&scope_id=${encodeURIComponent(scope)}&kind=location-plan`;
  const base = `projects/${project}/location-plan`;
  useEffect(() => {
    draft.current = {
      key: draftKey,
      rows,
      selected,
      mode,
      uploaded,
      job,
      preview,
      result,
    };
  }, [draftKey, rows, selected, mode, uploaded, job, preview, result]);
  useEffect(() => {
    let active = true;
    void request(historyBase)
      .then((v) => {
        if (active) {
          setHistory(
            v.items.filter(
              (r: any) => r.result?.location_plan?.baseline_job === baseline,
            ),
          );
          setHistoryCursor(v.next_before);
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    const file = files.find((f) => f.path === "report/physical-locations.json");
    if (file)
      void request(`jobs/${baseline}/artifacts/${file.id}`)
        .then((v) => {
          const text = new TextDecoder("utf-8", { fatal: true }).decode(
            Uint8Array.from(atob(v.content_base64), (c) => c.charCodeAt(0)),
          );
          if (active && !saved?.rows.length)
            setRows(
              JSON.parse(text).rows.map((r: any) =>
                Object.fromEntries(columns.map((c) => [c, String(r[c])])),
              ),
            );
        })
        .catch((e) => {
          if (active) setError(e.message);
        });
    return () => {
      active = false;
    };
  }, [baseline]);
  function changed() {
    setPreview(null);
    setShowCli(false);
    setResult(null);
    setJob("");
  }
  async function prepare() {
    const value = await request(base + "-preview", {
      scope_id: scope || null,
      baseline_job: baseline,
      locations_csv:
        mode === "csv"
          ? uploaded
          : csv(rows.filter((r) => selected.includes(r.Hostname))),
    });
    setPreview(value);
    return value;
  }
  async function action(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const matching = rows.filter((r) =>
    r.Hostname.toLowerCase().includes(filter.toLowerCase()),
  );
  return (
    <section aria-label="設置計画と Config 生成">
      <h2>設置計画と Config 生成</h2>
      <p>
        入力中の計画は、この画面内のタブ切替では保持します。ページの再読込・移動や生成元の変更では保持しません。生成済み
        Config は履歴から開けます。
      </p>
      <FormGroup
        label="この設置リストから生成した Config"
        fieldId="location-plan-history"
      >
        <FormSelect
          id="location-plan-history"
          value={historyChoice}
          onChange={(_, v) => setHistoryChoice(v)}
        >
          <FormSelectOption value="" label="選択してください" />
          {history.map((v) => (
            <FormSelectOption
              key={v.id}
              value={v.id}
              label={`${v.id} / ${v.updated_at}`}
            />
          ))}
        </FormSelect>
      </FormGroup>
      <Button
        isDisabled={!historyChoice || busy}
        onClick={() =>
          void action(async () => {
            const v = await request(`jobs/${historyChoice}/artifacts`);
            setResult(v);
            setJob(historyChoice);
          })
        }
      >
        保存済み Config 計画を開く
      </Button>
      {historyCursor && (
        <Button
          isDisabled={busy}
          onClick={() =>
            void action(async () => {
              const v = await request(historyBase + `&before=${historyCursor}`);
              setHistory((old) => [
                ...old,
                ...v.items.filter(
                  (r: any) =>
                    r.result?.location_plan?.baseline_job === baseline &&
                    !old.some((o) => o.id === r.id),
                ),
              ]);
              setHistoryCursor(v.next_before);
            })
          }
        >
          以前の計画を読み込む
        </Button>
      )}
      <p>
        観測値をコピーした計画欄です。保存済みの観測値は変更しません。対象を選び、9
        項目を入力してください。UNKNOWN のままでは Config を生成できません。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <fieldset
        disabled={busy || (!!job && !result)}
        style={{ border: 0, padding: 0, minWidth: 0 }}
      >
        <FormGroup label="計画値の入力方法" fieldId="location-plan-mode">
          <FormSelect
            id="location-plan-mode"
            value={mode}
            onChange={(_, v) => {
              setMode(v);
              changed();
            }}
          >
            <FormSelectOption value="form" label="画面で入力" />
            <FormSelectOption value="csv" label="計画 CSV をアップロード" />
          </FormSelect>
        </FormGroup>
        {mode === "form" && (
          <>
            <FormGroup
              label="計画欄のホスト名フィルター"
              fieldId="location-plan-filter"
            >
              <TextInput
                id="location-plan-filter"
                value={filter}
                onChange={(_, v) => {
                  setFilter(v);
                  setPage(0);
                }}
              />
            </FormGroup>
            <p>
              {matching.length} 台 / 選択 {selected.length} 台（1 ページ 50 台）
            </p>
            <Button
              variant="secondary"
              onClick={() => {
                setSelected([
                  ...new Set([...selected, ...matching.map((r) => r.Hostname)]),
                ]);
                changed();
              }}
            >
              表示条件の機器をすべて選択
            </Button>
            <Button
              variant="secondary"
              onClick={() => {
                setSelected([]);
                changed();
              }}
            >
              選択を解除
            </Button>
            <Button isDisabled={!page} onClick={() => setPage((p) => p - 1)}>
              前の機器
            </Button>
            <Button
              isDisabled={(page + 1) * 50 >= matching.length}
              onClick={() => setPage((p) => p + 1)}
            >
              次の機器
            </Button>
          </>
        )}
        {mode === "form" ? (
          <div
            className="alred-table-scroll"
            role="region"
            aria-label="設置計画の入力表"
            tabIndex={0}
          >
            <table className="alred-data-table alred-input-table">
              <thead>
                <tr>
                  <th scope="col">対象</th>
                  <th scope="col">ホスト名</th>
                  {fields.map((k) => (
                    <th scope="col" key={k}>
                      {labels[k]}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {matching.slice(page * 50, (page + 1) * 50).map((row) => (
                  <tr key={row.Hostname}>
                    <td>
                      <Checkbox
                        id={`location-target-${row.Hostname}`}
                        label={`${row.Hostname} を計画`}
                        isChecked={selected.includes(row.Hostname)}
                        onChange={(_, yes) => {
                          setSelected(
                            yes
                              ? [...selected, row.Hostname]
                              : selected.filter((h) => h !== row.Hostname),
                          );
                          changed();
                        }}
                      />
                    </td>
                    <td>{row.Hostname}</td>
                    {fields.map((k) => (
                      <td key={k}>
                        <TextInput
                          aria-label={`${row.Hostname} ${labels[k]}`}
                          value={row[k]}
                          onChange={(_, v) => {
                            setRows((old) =>
                              old.map((r) =>
                                r.Hostname === row.Hostname
                                  ? { ...r, [k]: v }
                                  : r,
                              ),
                            );
                            changed();
                          }}
                        />
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <FormGroup
            label="設置計画 CSV（4 MiB 以下）"
            fieldId="location-plan-upload"
          >
            <input
              id="location-plan-upload"
              type="file"
              accept=".csv"
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f)
                  void action(async () => {
                    if (f.size > 4 * 1024 ** 2)
                      throw Error("4 MiB 以下にしてください。");
                    setUploaded(await f.text());
                    changed();
                  });
                e.target.value = "";
              }}
            />
          </FormGroup>
        )}
        <Button
          variant="secondary"
          onClick={() => {
            try {
              if (
                rows.some((r) =>
                  columns.some((c) =>
                    /^[=+\-@]/.test(String(r[c]).trimStart()),
                  ),
                )
              )
                throw Error(
                  "表計算式に見える値があります。コードを確認してください。",
                );
              const url = URL.createObjectURL(
                new Blob([csv(rows)], { type: "text/csv;charset=utf-8" }),
              );
              const a = document.createElement("a");
              a.href = url;
              a.download = "location-plan-template.csv";
              a.click();
              setTimeout(() => URL.revokeObjectURL(url), 1000);
            } catch (e) {
              setError((e as Error).message);
            }
          }}
        >
          計画 CSV のひな形を取得
        </Button>
        <Button
          onClick={() =>
            void action(async () => {
              await prepare();
            })
          }
        >
          計画値を確認
        </Button>
        <Button
          variant="secondary"
          onClick={() =>
            void action(async () => {
              if (!preview) await prepare();
              setShowCli((v) => !v);
            })
          }
        >
          同等の CLI
        </Button>
        {showCli && preview && (
          <CliCode code={preview.cli} label="location Config 生成" />
        )}
        {preview && (
          <>
            <p>
              対象: {preview.changed_hosts.join(", ")}。投入用と切り戻し用の ZIP
              を分けて生成します。
            </p>
            <Button
              onClick={() =>
                void action(async () => {
                  const v = await request(base + "-jobs", {
                    scope_id: scope || null,
                    confirmation: preview.confirmation,
                    request_key: crypto.randomUUID(),
                  });
                  setJob(v.id);
                  setResult(null);
                })
              }
            >
              ホスト別 Config を生成
            </Button>
          </>
        )}
      </fieldset>
      {job && (
        <InlineJob
          ident={job}
          request={request}
          showResult={false}
          onFinished={() =>
            void action(async () => {
              const v = await request(`jobs/${job}`);
              if (v.state === "succeeded") {
                setResult(await request(`jobs/${job}/artifacts`));
                setHistory((old) => [v, ...old.filter((r) => r.id !== v.id)]);
              } else {
                setError(
                  v.error ||
                    "生成は完了しませんでした。入力を確認してください。",
                );
                setJob("");
              }
            })
          }
        />
      )}
      {result && (
        <>
          <h3>生成した変更</h3>
          <Button isDisabled={!onApply} onClick={() => onApply?.(job)}>
            生成元を引き継いで直接 Config 投入へ
          </Button>
          <p>
            対象 Fabric
            を選んだ状態で利用できます。移動だけでは投入しません。変更予約・接続認証・投入確認が必要です。
          </p>
          <p>
            機器には投入していません。投入用 ZIP を解凍し、「直接 Config
            投入」で対象ホスト・完全一致・suffix .cfg
            を指定して確認できます。投入直前の location
            と変更前の値が一致することを確認してください。
          </p>
          {result.data.changes.map((r: any) => (
            <section key={r.device_id}>
              <h4>
                {r.hostname}
                {r.changed ? "" : "（変更なし）"}
              </h4>
              <p>変更前: {r.before ?? "未設定"}</p>
              <p>変更後: {r.after}</p>
            </section>
          ))}
          {result.files.map((f: any) => (
            <p key={f.id}>
              <Button
                variant="link"
                onClick={() =>
                  void action(async () => {
                    await downloadFile(
                      request,
                      `jobs/${job}/artifacts/${f.id}`,
                    );
                  })
                }
              >
                {f.path.replace("report/", "")} をダウンロード
              </Button>
            </p>
          ))}
        </>
      )}
    </section>
  );
}
