import { AskRow } from "./AiChat";
import { ManualHelp } from "./ManualHelp";
import { RuleAssessment, useAssessmentSummary } from "./CheckRuleControls";
import { CheckExceptionPreview } from "./CheckExceptionPreview";
import { SavedInsights } from "./SavedInsights";
import { VniResources } from "./VniResources";
import { CheckEvidence } from "./CheckEvidence";
import { HealthLogComparison } from "./HealthLogComparison";
import { ChecklistOverview } from "./ChecklistOverview";
import { downloadFile } from "./download";
import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  FormSelect,
  FormSelectOption,
  Button,
  Tab,
  Tabs,
  TabTitleText,
  TextInput,
  Title,
} from "@patternfly/react-core";

type Request = (path: string, body?: object) => Promise<any>;
type Artifact = { id: string; sha256: string; path: string; size: number; category?: string };
const labels = {
  checklist: "Checklist",
  devices: "機器一覧",
  vni: "VNI-MAP",
  raw: "raw",
  download: "ダウンロード",
};
type View = keyof typeof labels;

export function HealthResult({
  ident,
  value,
  request,
}: {
  ident: string;
  value: any;
  request: Request;
}) {
  const [tab, setTab] = useState<View>("checklist");
  const [fabric, setFabric] = useState("");
  if (value.fabric_results) {
    const results = value.latestFabric
      ? value.fabric_results.filter((r: any) => r.id === value.latestFabric)
      : value.fabric_results;
    const chosen = results.find((r: any) => r.id === fabric) || results[0];
    return (
      <section aria-label="Fabric 別の収集結果">
        <Title headingLevel="h2">Fabric 別の収集結果</Title>
        <p>
          判定は Fabric
          ごとに独立しています。全体を一つの正常性判定にはまとめません。{value.scoped_batch ? "選択範囲内の結果のみ表示しています。一括 ZIP は基盤と機器範囲を「すべて」に戻して取得してください。" : "一括 ZIP は、選択中の Fabric に限らず今回の全 Fabric を含みます。"}
        </p>
        {results.some((r: any) => r.state !== "succeeded") && (
          <Alert
            isInline
            variant="warning"
            title={`${results.filter((r: any) => r.state !== "succeeded").length} Fabric の収集に失敗しました。成功した Fabric の結果は確認できます。`}
          />
        )}
        {!value.latestFabric && <FormSelect
          aria-label="結果の Fabric"
          value={chosen?.id || ""}
          onChange={(_, v) => setFabric(v)}
        >
          {value.fabric_results.map((r: any) => (
            <FormSelectOption
              key={r.id}
              value={r.id}
              label={`${r.name} / ${r.state === "succeeded" ? "収集結果あり" : "収集失敗"}`}
            />
          ))}
        </FormSelect>}
        {chosen?.state === "succeeded" ? (
          <HealthResult
            key={chosen.id}
            ident={ident}
            request={request}
            value={{
              ...value,
              fabric_results: null,
              exceptionSiblings: value.fabric_results,
              comparison_fabric: chosen.id,
              health_views: chosen.health_views,
              data: chosen.data,
              files: value.files.filter((file: Artifact) =>
                file.path.startsWith(`fabrics/${chosen.id}/`),
              ),
            }}
          />
        ) : (
          <Alert
            isInline
            variant="danger"
            title={`この Fabric の収集は失敗しました。${chosen?.error || ""}`}
          />
        )}
      </section>
    );
  }

  return (
    <>
      {value.data?.maintenance && <section aria-label="計画停止を考慮した通常点検">
        <Title headingLevel="h3">計画停止を考慮した通常点検</Title>
        <p>停止考慮後 {value.data.maintenance.result} ／ 元の Checklist {value.data.result}</p>
        <p>{Object.entries(value.data.maintenance.counts).map(([status, count]) =>
          (status === "not_applicable" ? "N/A" : status.toUpperCase()) + " " + count).join(" ／ ")}</p>
        {value.data.maintenance.skipped.length > 0 && <p>収集を省略した機器：{value.data.maintenance.skipped.join("、")}</p>}
        {value.data.maintenance.checks.length > 0 && (
          <div className="alred-table-scroll">
            <table className="alred-data-table" aria-label="計画停止として扱った隣接">
              <thead><tr>{["稼働側の機器", "アドレスファミリー", "計画停止の peer と観測状態", "元の判定", "停止考慮後"].map(h => <th key={h}>{h}</th>)}</tr></thead>
              <tbody>{value.data.maintenance.checks.map((c: any) => <tr key={c.host + c.family}>
                <th scope="row">{c.host}</th><td>{c.family}</td>
                <td>{c.peers.map((p: any) => <div key={p.peer}>{p.peer}　{p.state}</div>)}</td>
                <td>{c.raw}</td><td>{c.result === "NOT_APPLICABLE" ? "N/A（全隣接が計画停止）" : c.result}</td>
              </tr>)}</tbody>
            </table>
          </div>)}
      </section>}
      {value.observation && (
        <section aria-label="固定した正常性確認対象">
          <Title headingLevel="h3">正常性確認の観測範囲</Title>
          <p>
            診断対象 {value.observation.base.length} 台 ／ 正常性確認{" "}
            {value.observation.targets.length}{" "}
            台。収集前に固定した観測条件です。
          </p>
          {value.observation.warnings.map((w: string) => (
            <Alert key={w} isInline variant="warning" title={w} />
          ))}
          <details>
            <summary>対象・追加理由</summary>
            <ul>
              {value.observation.items.map((item: any) => (
                <li key={item.hostname}>
                  {item.hostname}：{item.reasons.join("、")}
                </li>
              ))}
            </ul>
          </details>
        </section>
      )}
      <Tabs
        id={`health-tabs-${ident}`}
        activeKey={tab}
        onSelect={(_, key) => setTab(key as View)}
        tabListAriaLabel="正常性確認の結果表示"
      >
        {(Object.keys(labels) as View[]).map((key) => (
          <Tab
            key={key}
            eventKey={key}
            title={<TabTitleText>{labels[key]}</TabTitleText>}
          >
            {tab === key &&
              (key === "vni" ? (
                <HealthVniResult
                  key={`${ident}-${key}`}
                  ident={ident}
                  value={value}
                  request={request}
                />
              ) : (
                <HealthPanel
                  key={`${ident}-${key}`}
                  ident={ident}
                  value={value}
                  request={request}
                  view={key}
                />
              ))}
          </Tab>
        ))}
      </Tabs>
    </>
  );
}

/** Same immutable VNI reader as collection results, with no implicit latest lookup. */
export function HealthVniResult({
  ident,
  value,
  request,
}: {
  ident: string;
  value: any;
  request: Request;
}) {
  const [fabric, setFabric] = useState("");
  const [mode, setMode] = useState<"resources" | "state" | "diff">("resources");
  if (value.fabric_results) {
    const chosen =
      value.fabric_results.find((r: any) => r.id === fabric) ||
      value.fabric_results[0];
    return (
      <section aria-label="Fabric 別の VNI-MAP">
        <FormSelect
          aria-label="VNI-MAP の Fabric"
          value={chosen?.id || ""}
          onChange={(_, v) => setFabric(v)}
        >
          {value.fabric_results.map((r: any) => (
            <FormSelectOption
              key={r.id}
              value={r.id}
              label={`${r.name} / ${r.state}`}
            />
          ))}
        </FormSelect>
        {chosen?.state === "succeeded" ? (
          <HealthVniResult
            key={chosen.id}
            ident={ident}
            request={request}
            value={{
              ...value,
              fabric_results: null,
              health_views: chosen.health_views,
              data: chosen.data,
              files: value.files.filter((f: Artifact) =>
                f.path.startsWith(`fabrics/${chosen.id}/`),
              ),
            }}
          />
        ) : (
          <p>
            この Fabric の VNI-MAP は未生成です。別の Fabric
            の情報で補完しません。
          </p>
        )}
      </section>
    );
  }
  return (
    <section>
      <label htmlFor={`vni-result-mode-${ident}`}>VNI-MAP の表示内容</label>
      <FormSelect
        id={`vni-result-mode-${ident}`}
        value={mode}
        onChange={(_, next) => setMode(next as "resources" | "state" | "diff")}
      >
        <FormSelectOption value="resources" label="VNI・VRF ごとの一覧" />
        <FormSelectOption value="state" label="機器別 CSV 表" />
        <FormSelectOption value="diff" label="保存済み前後差分" />
      </FormSelect>
      <HealthPanel
        key={`${ident}-${mode}`}
        ident={ident}
        value={value}
        request={request}
        view="vni"
        vniMode={mode}
      />
    </section>
  );
}

function HealthPanel({
  ident,
  value,
  request,
  view,
  vniMode = "state",
}: {
  ident: string;
  value: any;
  request: Request;
  view: View;
  vniMode?: "resources" | "state" | "diff";
}) {
  const [exceptionMode, setExceptionMode] = useState("original");
  const [origin, setOrigin] = useState<string[] | null>(null);
  const [bulk,setBulk] = useState(false);
  const [picked, setPicked] = useState<{ref: string; group: string}[]>([]);
  const [checklistRevision, setChecklistRevision] = useState(0);
  function refreshChecklist() {
    // Row references belong to the session that fetched this page.
    setPicked([]);
    setTable(null);
    setChecklistRevision((n) => n + 1);
  }
  const [checkInfo, setCheckInfo] = useState<any>(null);
  const [checkFilters, setCheckFilters] = useState(["", "", ""]);
  const [table, setTable] = useState<any>(null),
    [error, setError] = useState("");
  const [textPage, setTextPage] = useState<any>(null);
  const [reportCLI, setReportCLI] = useState("");
  const [text, setText] = useState(""),
    [path, setPath] = useState("");
  const [busy, setBusy] = useState(false),
    [source, setSource] = useState(false);
  const [query, setQuery] = useState(""),
    [page, setPage] = useState(0);
  const generation = useRef(0);
  const [located, locate] = useState<number | null>(null);
  const target = useRef<HTMLTableRowElement>(null);
  const pendingFocus = useRef(false);
  useEffect(() => {
    if (pendingFocus.current && !busy && target.current) {
      pendingFocus.current = false;
      target.current.focus();
      target.current.scrollIntoView({ block: "center" });
    }
  }, [table, busy, located, checkFilters, origin, exceptionMode]);
  const views = value.health_views;
  const reports =
    views[view === "vni" && vniMode === "diff" ? "vni_diff" : view] || {};
  const csv = reports.csv as Artifact | undefined;
  const tableFile =
    view === "checklist" ? (reports.json as Artifact | undefined) : csv;
  const canPreview = view === "checklist" && value.exceptionAccess && value.can_read_raw && tableFile;
  const assessmentRoot = canPreview
    ? value.resource_base.split("/saved-results/")[0] + "/check-exceptions"
    : view === "checklist" && value.inspectionProject && tableFile
      ? `projects/${encodeURIComponent(value.inspectionProject)}/check-exceptions`
      : "";
  const assessmentPost = canPreview ? value.exceptionAccess.post : request;
  const assessmentBody = {
    ident, artifact: tableFile?.id, generation: tableFile?.sha256,
    scope_id: canPreview ? value.exceptionAccess.scope : value.inspectionProject,
  };
  const summary = useAssessmentSummary(assessmentRoot, assessmentPost, assessmentBody);
  const statusFilter = summary?.operational
    ? (["WARN","FAIL"].includes(checkFilters[2]) ? "op."+checkFilters[2] : checkFilters[2])
    : checkFilters[2].startsWith("op.") ? "" : checkFilters[2];
  useEffect(() => {
    if (summary && !summary.available && checkFilters[2].startsWith("op.")) {
      setCheckFilters(([host, profile]) => [host, profile, ""]);
      setPage(0);
    }
  }, [summary, checkFilters[2]]);
  useEffect(() => {
    let active = true;
    let timer: number;
    if (tableFile && !(view === "vni" && vniMode === "resources")) {
      setBusy(true);
      setError("");
      setTable(null);
      timer = window.setTimeout(() => {
        void request(
          `${value.resource_base || `jobs/${ident}`}/artifacts/${tableFile.id}?table=true&page=${page}&query=${encodeURIComponent(query)}&host=${encodeURIComponent(checkFilters[0])}&profile=${encodeURIComponent(checkFilters[1])}&status=${encodeURIComponent(statusFilter)}`,
        )
          .then((result) => {
            if (active) {
              setTable(result.table);
              if (result.table.summary) setCheckInfo(result.table);
            }
          })
          .catch((e) => {
            if (active) {
              setCheckInfo(null);
              setError(e.message);
            }
          })
          .finally(() => {
            if (active) setBusy(false);
          });
      }, 200);
    }
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [ident, tableFile?.id, page, query, ...checkFilters, statusFilter, checklistRevision]);
  useEffect(
    () => () => {
      generation.current++;
    },
    [ident, view],
  );
  async function artifact(
    file?: Artifact,
    download = false,
    offset = 0,
    history: number[] = [],
  ) {
    const ticket = ++generation.current;
    setBusy(true);
    setError("");
    if (!download) {
      setText("");
      setPath("");
    }
    try {
      if (!file || download) {
        await downloadFile(
          request,
          file
            ? `${value.resource_base || `jobs/${ident}`}/artifacts/${file.id}`
            : `${value.resource_base || `jobs/${ident}`}/download`,
        );
        return;
      }
      const result = await request(
        `${value.resource_base || `jobs/${ident}`}/artifacts/${file.id}?text=true&offset=${offset}`,
      );
      if (ticket !== generation.current) return;
      setText(result.text);
      setPath(file.path);
      setTextPage({ ...result, file, history });
    } catch (e) {
      if (ticket === generation.current) setError((e as Error).message);
    } finally {
      if (ticket === generation.current) setBusy(false);
    }
  }
  const columns: string[] = table?.columns || [];
  const rows: string[][] = table?.rows || [];
  const matched = table?.matched || 0;
  const files: Artifact[] = view === "raw" ? views.raw : value.files;
  const sourceFiles = Object.values(reports).filter(
    (f: any) => f && typeof f.path === "string",
  ) as Artifact[];
  const tableView = ["checklist", "devices", "vni"].includes(view);
  if (value.can_read_raw === false && ["raw", "download"].includes(view))
    return (
      <Alert
        isInline
        variant="info"
        title="原文の閲覧・取得には機密情報の権限が必要です。機器一覧からは秘密値を除去した Config・収集ログを取得できます。"
      />
    );
  return (
    <div className="health-result-panel">
      <Title headingLevel="h2">
        {view === "devices"
          ? "機器一覧（Device Summary）"
          : view === "vni" && vniMode === "diff"
            ? "保存済み VNI 前後差分"
            : labels[view]}
      </Title>
      {error && <Alert isInline variant="danger" title={error} />}
      {busy && <p role="status">読み込み中…</p>}
      {tableView && (
        <>
          <p>
            {view === "vni" && vniMode === "diff"
              ? "選択した結果と固定 before から生成済みの差分です。表示時には再比較しません。表示件数は field の差分行数であり、VNI 数や正常性判定ではありません。"
              : view === "checklist"
                ? value.purpose === "rollback"
                  ? "before と rollback 後の比較判定です。"
                  : value.purpose === "after"
                    ? "before と after の比較判定です。"
                : assessmentRoot
                  ? "元の判定と、除外ルールを適用した後の要対応を分けて表示します。"
                  : "この入力ログの単体判定です。"
                : value.purpose === "after"
                  ? "after 時点の保存済みデータです。比較元 before の情報で補完しません。"
                  : "この実行で生成した保存済みデータです。"}
          </p>
          <div className="health-result-actions">
            <Button variant="secondary" onClick={() => setSource(!source)}>
              表示ソースデータ
            </Button>
            {value.saved_result &&
              tableFile &&
              (
                [
                  ["csv", "CSV"],
                  ["markdown", "Markdown"],
                ] as const
              ).map(([format, label]) => (
                <Button
                  key={format}
                  variant="secondary"
                  isDisabled={busy}
                  onClick={() => {
                    setError("");
                    void downloadFile(
                      request,
                      `${value.resource_base}/artifacts/${tableFile.id}/report/${format}`,
                    ).catch((e) => setError(e.message));
                  }}
                >
                  秘密値を除去した {label} をダウンロード
                </Button>
              ))}
            {(
              [
                ["markdown", "Markdown"],
                ["csv", "CSV"],
                ["json", "JSON"],
              ] as const
            ).map(
              ([key, label]) =>
                reports[key] &&
                value.can_export_raw !== false && (
                  <Button
                    key={key}
                    variant="secondary"
                    isDisabled={busy}
                    onClick={() => void artifact(reports[key], true)}
                  >
                    {label} をダウンロード
                  </Button>
                ),
            )}
          </div>
          {value.saved_result && tableFile && (
            <details>
              <summary>レポート取得の同等 CLI</summary>
              {(["csv", "markdown"] as const).map((format) => (
                <Button
                  key={format}
                  variant="link"
                  onClick={() =>
                    void request(
                      `${value.resource_base}/artifacts/${tableFile.id}/report/${format}?info=true`,
                    )
                      .then((result) => setReportCLI(result.cli))
                      .catch((e) => setError(e.message))
                  }
                >
                  {format} のコマンドを表示
                </Button>
              ))}
              {reportCLI && (
                <>
                  <textarea
                    aria-label="レポート取得の CLI コマンド"
                    readOnly
                    value={reportCLI}
                    style={{ width: "100%", minHeight: 120 }}
                  />
                  <Button
                    onClick={() =>
                      void navigator.clipboard
                        .writeText(reportCLI)
                        .catch(() =>
                          setError(
                            "コピーできませんでした。コマンド欄を選択してコピーしてください。",
                          ),
                        )
                    }
                  >
                    コマンドをコピー
                  </Button>
                </>
              )}
            </details>
          )}
          {source &&
            (sourceFiles.length ? (
              <ul>
                {sourceFiles.map((file) => (
                  <li key={file.id}>
                    <code className="health-source-path">{file.path}</code>
                  </li>
                ))}
              </ul>
            ) : (
              <p>対象ファイルは未生成です。</p>
            ))}
          {assessmentRoot && <RuleAssessment
            root={assessmentRoot}
            post={assessmentPost}
            body={assessmentBody}
            summary={summary}
            allowSimulation={!!canPreview}
            mode={exceptionMode} setMode={setExceptionMode}
            locate={(index)=>{pendingFocus.current=true;setQuery("");setCheckFilters(["","",""]);setPage(Math.floor(index/100));locate(index)}}/>}
          {(!assessmentRoot || exceptionMode==="original") && <>
          {view === "checklist" && (
            <p>
              Checklist CSV は未対応です。Markdown／JSON で全件を取得できます。
            </p>
          )}
          {view === "checklist" && tableFile && value.saved_result && value.resource_base && (
            <>
            {canPreview && origin !== null && <CheckExceptionPreview {...value.exceptionAccess} siblings={value.exceptionSiblings}
              get={request} base={value.resource_base} origins={origin} generation={tableFile.sha256} artifact={tableFile.id}
              changed={() => {
                refreshChecklist();
                value.exceptionAccess.changed?.();
              }}
              refreshChecklist={refreshChecklist}
              close={(index) => {
                setOrigin(null);
                if (index === undefined) return;
                pendingFocus.current = true;
                setQuery("");
                setCheckFilters(["", "", ""]);
                setPage(Math.floor(index / 100));
                locate(index);
              }} />}
            <SavedInsights
              key={ident + "/" + tableFile.id}
              request={request}
              base={value.resource_base}
              artifact={tableFile.id}
              locate={(index) => {
                pendingFocus.current = true;
                setQuery("");
                setCheckFilters(["", "", ""]);
                setPage(Math.floor(index / 100));
                locate(index);
              }}
            />
            </>
          )}
          {view === "checklist" && (
            <ChecklistOverview
              ident={ident}
              result={value.data.result}
              maintenanceReview={Boolean(value.data.maintenance)}
              showOriginal={!!assessmentRoot}
              operation={summary?.operational}
              filterCard={status=>{setCheckFilters(["","",status]);setQuery("");setPage(0)}}
              info={checkInfo}
              filters={checkFilters}
              change={(index, next) => {
                setCheckFilters((old) =>
                  old.map((v, i) => (i === index ? next : v)),
                );
                setPage(0);
              }}
              clear={() => {
                setCheckFilters(["", "", ""]);
                setQuery("");
                setPage(0);
              }}
            />
          )}
          {tableFile && !(view === "vni" && vniMode === "resources") && (
            <>
              <label htmlFor={`health-filter-${ident}-${view}`}>
                表の内容で絞り込み
              </label>
              <TextInput
                id={`health-filter-${ident}-${view}`}
                maxLength={200}
                value={query}
                onChange={(_, next) => {
                  setQuery(next);
                  setPage(0);
                }}
              />
            </>
          )}
          {view === "vni" && vniMode === "resources" && csv && (
            <VniResources
              base={value.resource_base || `jobs/${ident}`}
              file={csv}
              request={request}
              canReadRaw={value.can_read_raw !== false}
            />
          )}
          {view !== "checklist" && !csv ? (
            <Alert isInline variant="info" title="未生成">
              {view === "vni"
                ? vniMode === "diff"
                  ? "保存済み前後差分は未生成です。nxos-overlay を含む after／rollback と固定 before の比較結果が必要です。"
                  : "VNI-MAP は nxos-overlay profile の生成物です。この実行には対象 CSV がありません。"
                : "この実行には Device Summary CSV がありません。"}
              他の世代のデータは表示しません。
            </Alert>
          ) : (
            table && (
              <>
                <p>
                  {matched} 件（全 {table.total} 件）。100
                  件ずつ表示します。検索は全件を対象とし、ダウンロードは絞り込みに関係なく全件です。
                </p>
                {canPreview && (
                  <div className="exception-actions">
                    <Button variant="secondary" aria-pressed={bulk} onClick={()=>{setBulk(!bulk);setPicked([])}}>
                      {bulk ? "一括選択を終了" : "複数行を選択"}
                    </Button>
                    {bulk && <Button variant="secondary" isDisabled={!picked.length}
                      onClick={() => setOrigin(picked.map(item => item.ref))}>
                      選択した結果から除外ルールを作成（{picked.length} 件）
                    </Button>}
                    {picked.length > 0 && <Button variant="link" onClick={() => setPicked([])}>選択を解除</Button>}
                    <Button variant="link" onClick={() => setOrigin([])}>全件から試算</Button>
                    {value.exceptionAccess.openRules && (
                      <Button variant="link" onClick={value.exceptionAccess.openRules}>登録済みルールを管理</Button>
                    )}
                    <ManualHelp api={request} topic="check-exceptions" label="試算の使い方" />
                    <small>同じ Profile・チェックを複数選択できます。試算後に管理者が登録できます。</small>
                  </div>
                )}
                {view === "checklist" && value.exceptionAccess && !value.can_read_raw &&
                  <p>除外試算には保存資料の詳細閲覧権限が必要です。</p>}
                {table?.cells_truncated && (
                  <Alert
                    isInline
                    variant="warning"
                    title="長いセルの表示を省略しています。原本の内容は変更していません。全文は raw またはダウンロードで確認できます。"
                  />
                )}
                {rows.length ? (
                  <>
                    <div
                      className="account-table-scroll"
                      tabIndex={0}
                      aria-label={`${labels[view]}の表を横スクロール`}
                    >
                      <table
                        className="account-table"
                        aria-label={
                          view === "checklist" ? "解析結果一覧" : labels[view]
                        }
                      >
                        <thead>
                          <tr>
                            {canPreview && bulk && <th scope="col">選択</th>}
                            {columns.map((name, index) => (
                              <th key={index} scope="col">
                                {name}
                              </th>
                            ))}
                            {view === "checklist" && <th scope="col">操作</th>}
                          </tr>
                        </thead>
                        <tbody>
                          {rows.map((row, index) => {
                            const ref = canPreview && ["FAIL", "WARN"].includes(row[3]) && table.exception_refs?.[index];
                            const group = JSON.stringify([row[1],row[2]]);
                            const checked = picked.some(item => item.ref === ref);
                            return (
                            <tr key={index}
                              tabIndex={-1}
                              ref={located !== null && table.row_indices?.[index] === located ? target : undefined}
                              data-located={located !== null && table.row_indices?.[index] === located}
                            >
                              {canPreview && bulk && <td>{ref && <input type="checkbox"
                                aria-label={`${row[0]} ${row[2]} を選択`}
                                checked={checked}
                                disabled={!!picked.length && (picked[0].group !== group || (!checked && picked.length >= 1000))}
                                onChange={() => setPicked(checked ? picked.filter(item => item.ref !== ref) : [...picked, {ref, group}])}
                              />}</td>}
                              {row.map((cell, col) => (
                                <td key={col}>
                                  {view === "checklist" && col === 5 ? (
                                    <CheckEvidence
                                      key={`${tableFile?.id}:${table.row_indices[index]}`}
                                      base={
                                        value.resource_base || `jobs/${ident}`
                                      }
                                      artifact={tableFile!.id}
                                      index={table.row_indices[index]}
                                      metadata={cell}
                                      canReadRaw={value.can_read_raw !== false}
                                      request={request}
                                    />
                                  ) : view === "checklist" && col === 3 && summary?.available && ["FAIL", "WARN"].includes(cell) ? (
                                    <>
                                      {summary.excluded.has(table.row_indices[index]) ? <><strong>除外済み</strong><div>元 {cell}</div></> : <>
                                        {summary.remaining[table.row_indices[index]]??cell}
                                        {summary.remaining[table.row_indices[index]]!==cell && <div>元 {cell}</div>}
                                      </>}
                                      {summary.partial.has(table.row_indices[index]) && <div>一部除外</div>}
                                      {summary.held.has(table.row_indices[index]) && <div>保留</div>}
                                    </>
                                  ) : view === "checklist" &&
                                    col === 3 &&
                                    cell === "NOT_APPLICABLE" ? (
                                    "N/A"
                                  ) : (
                                    cell
                                  )}
                                </td>
                              ))}
                              {view === "checklist" && <td className="exception-row-actions">
                                <AskRow id={ident} fabric={value.comparison_fabric} position={table.row_indices[index]} status={row[3]} artifact={tableFile!.id} />
                                {ref && <Button variant="link" onClick={() => setOrigin([ref])}>除外ルールを作成</Button>}
                              </td>}
                            </tr>
                          );})}
                        </tbody>
                      </table>
                    </div>
                    <div className="health-result-actions">
                      <Button
                        variant="secondary"
                        isDisabled={busy || page === 0}
                        onClick={() => setPage(page - 1)}
                      >
                        前の 100 件
                      </Button>
                      <span>
                        {page + 1} / {Math.ceil(matched / 100)} ページ
                      </span>
                      <Button
                        variant="secondary"
                        isDisabled={busy || !table.has_next}
                        onClick={() => setPage(page + 1)}
                      >
                        次の 100 件
                      </Button>
                    </div>
                  </>
                ) : (
                  <p>
                    {query
                      ? "条件に一致する行がありません。"
                      : "生成済みですが、表示する行がありません。未取得・未評価を正常とは扱いません。"}
                  </p>
                )}
              </>
            )
          )}
          {view === "devices" && (
            <p>
              ホスト別 Config・統合収集ログの取得は未対応です。生成済みの raw は
              raw タブで確認できます。
            </p>
          )}
          </>}
        </>
      )}
      {!tableView && (
        <>
          <p>
            機密情報を除去していないログを含みます。取得には機密情報のエクスポート権限が必要です。
          </p>
          {view === "raw" ? (
            <>
              <p>
                この実行の入力原本・前処理の保存ログ・コマンド別 raw
                を表示します。
              </p>
              {value.purpose === "after" && (
                <HealthLogComparison
                  key={ident + (value.comparison_fabric || "")}
                  ident={ident}
                  value={value}
                  request={request}
                />
              )}
            </>
          ) : value.scoped_batch ? (
            <p>この範囲では個別の成果物を取得できます。</p>
          ) : (
            <>
              <Button
                variant="primary"
                isDisabled={
                  busy ||
                  value.can_export_raw === false ||
                  value.archive_available === false
                }
                onClick={() => void artifact()}
              >
                一括 ZIP をダウンロード
              </Button>
              {value.archive_available === false && (
                <Alert
                  isInline
                  variant="info"
                  title="一括 ZIP はバックアップ未収録または未確認です。収録済みの個別成果物を取得してください。"
                />
              )}
              <p>
                この実行の原本・定義・生成物をまとめて取得します。
                {value.purpose === "after" &&
                  "比較に使用した before の固定コピーも含みます。"}{" "}
                Evidence Package・ホスト別 Config／統合ログ ZIP は未対応です。
              </p>
            </>
          )}
          <label htmlFor={`health-file-filter-${ident}-${view}`}>
            ファイル名で絞り込み
          </label>
          <TextInput
            id={`health-file-filter-${ident}-${view}`}
            value={query}
            onChange={(_, next) => {
              setQuery(next);
              setPage(0);
            }}
          />
          <div className="account-table-scroll">
            <table className="account-table" aria-label="成果物一覧">
              <thead>
                <tr>
                  {view === "raw" && <th>種類</th>}
                  <th>表示ソースデータ</th>
                  <th>サイズ</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {files
                  .filter((f) =>
                    f.path.toLowerCase().includes(query.toLowerCase()),
                  )
                  .slice(page * 100, (page + 1) * 100)
                  .map((file) => (
                    <tr key={file.id}>
                      {view === "raw" && <td>{file.category}</td>}
                      <td>
                        <code className="health-source-path">{file.path}</code>
                      </td>
                      <td>{file.size} bytes</td>
                      <td>
                        {!file.path.endsWith(".html") && (
                          <Button
                            variant="link"
                            isDisabled={busy}
                            onClick={() => void artifact(file)}
                          >
                            表示
                          </Button>
                        )}
                        <Button
                          variant="link"
                          isDisabled={busy || value.can_export_raw === false}
                          onClick={() => void artifact(file, true)}
                        >
                          ダウンロード
                        </Button>
                      </td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
          <div className="health-result-actions">
            <Button
              variant="secondary"
              isDisabled={page === 0}
              onClick={() => setPage(page - 1)}
            >
              前の 100 件
            </Button>
            <span>
              {page + 1} ページ（全{" "}
              {
                files.filter((f) =>
                  f.path.toLowerCase().includes(query.toLowerCase()),
                ).length
              }{" "}
              件）
            </span>
            <Button
              variant="secondary"
              isDisabled={
                (page + 1) * 100 >=
                files.filter((f) =>
                  f.path.toLowerCase().includes(query.toLowerCase()),
                ).length
              }
              onClick={() => setPage(page + 1)}
            >
              次の 100 件
            </Button>
          </div>
          {files.length === 0 && <p>対象ファイルは未生成です。</p>}
          {path && (
            <>
              <p>
                <code className="health-source-path">{path}</code>
              </p>
              {textPage && (
                <>
                  <p role="status">
                    表示範囲：{textPage.offset}〜{textPage.end_offset} /{" "}
                    {textPage.size} bytes（1 回最大 256 KiB）
                  </p>
                  {textPage.encoding_replaced && (
                    <Alert
                      isInline
                      variant="warning"
                      title="UTF-8 として表示できない文字を置換しています。原本はダウンロードで確認できます。"
                    />
                  )}
                  <div className="health-result-actions">
                    <Button
                      variant="secondary"
                      isDisabled={busy || !textPage.history.length}
                      onClick={() =>
                        void artifact(
                          textPage.file,
                          false,
                          textPage.history.at(-1),
                          textPage.history.slice(0, -1),
                        )
                      }
                    >
                      前の範囲
                    </Button>
                    <Button
                      variant="secondary"
                      isDisabled={busy || textPage.next_offset === null}
                      onClick={() =>
                        void artifact(
                          textPage.file,
                          false,
                          textPage.next_offset,
                          [...textPage.history, textPage.offset],
                        )
                      }
                    >
                      次の範囲
                    </Button>
                  </div>
                </>
              )}
              <pre aria-label="成果物の本文" className="health-raw-text">
                {text || "（空のファイル）"}
              </pre>
            </>
          )}
        </>
      )}
    </div>
  );
}
