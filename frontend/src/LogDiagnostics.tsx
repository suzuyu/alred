import React, { useEffect, useState, useRef } from "react";
import {
  Card,
  CardBody,
  Alert,
  Button,
  Checkbox,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextArea,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { CliCode, InlineJob } from "./OfflineAnalysis";
import { downloadFile } from "./download";
type Request = (path: string, body?: object) => Promise<any>;

export function LogDiagnostics({
  project,
  scope,
  request,
}: {
  project: string;
  scope: string;
  request: Request;
}) {
  const [rows, setRows] = useState<any[]>([]),
    [selected, setSelected] = useState<string[]>([]);
  const [filter, setFilter] = useState(""),
    [severity, setSeverity] = useState("4"),
    [windowHours, setWindowHours] = useState("0");
  const [sourceMode, setSourceMode] = useState("latest"),
    [sourceJob, setSourceJob] = useState("");
  const [sources, setSources] = useState<any[]>([]),
    [sourceCursor, setSourceCursor] = useState<number | null>(null);
  const [sourcesLoading, setSourcesLoading] = useState(false);
  const sourceGeneration = useRef(0);
  async function loadSources(cursor?: number) {
    const ticket = ++sourceGeneration.current;
    setSourcesLoading(true);
    try {
      const value = await request(
        `projects/${encodeURIComponent(project)}/saved-results?` +
          new URLSearchParams({
            scope_id: scope,
            input_source: "device",
            state: "succeeded",
            ...(cursor ? { before: String(cursor) } : {}),
          }),
      );
      if (ticket !== sourceGeneration.current) return;
      setSources((old) => (cursor ? [...old, ...value.items] : value.items));
      setSourceCursor(value.next_before ?? null);
    } catch (e) {
      if (ticket === sourceGeneration.current) setError((e as Error).message);
    } finally {
      if (ticket === sourceGeneration.current) setSourcesLoading(false);
    }
  }
  const [include, setInclude] = useState(""),
    [exclude, setExclude] = useState("");
  const [preview, setPreview] = useState<any>(null),
    [job, setJob] = useState<any>(null);
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [inventoryLoading, setInventoryLoading] = useState(true);
  const base = `projects/${encodeURIComponent(project)}/log-diagnostics`;
  useEffect(() => {
    let active = true;
    sourceGeneration.current++;
    setSourceMode("latest");
    setSourceJob("");
    setSources([]);
    setSourceCursor(null);
    setSourcesLoading(false);
    setPreview(null);
    setJob(null);
    setRows([]);
    setSelected([]);
    setInventoryLoading(!!project);
    if (!project) return;
    request(
      `projects/${encodeURIComponent(project)}/inventory?scope_id=${encodeURIComponent(scope)}`,
    )
      .then((v) => {
        if (active) {
          setRows(v.rows);
          setSelected(v.rows.map((r: any) => r.hostname));
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      })
      .finally(() => {
        if (active) setInventoryLoading(false);
      });
    return () => {
      active = false;
      sourceGeneration.current++;
    };
  }, [project, scope]);
  const visible = rows.filter((r) => r.hostname.includes(filter));
  function changed() {
    setPreview(null);
  }
  async function prepare() {
    setBusy(true);
    setError("");
    setPreview(null);
    try {
      const confirmation = await request(base + "-preview", {
        scope_id: scope,
        source_job: sourceMode === "result" ? sourceJob : null,
        hostnames: selected,
        severity: Number(severity),
        window_hours: Number(windowHours),
        include_patterns: include
          .split("\n")
          .map((x) => x.trim())
          .filter(Boolean),
        exclude_patterns: exclude
          .split("\n")
          .map((x) => x.trim())
          .filter(Boolean),
      });
      setPreview({ ...confirmation, request_key: crypto.randomUUID() });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function execute() {
    setBusy(true);
    setError("");
    try {
      setJob(
        await request(base + "-jobs", {
          scope_id: scope,
          confirmation: preview.confirmation,
          request_key: preview.request_key,
        }),
      );
      setPreview(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Card>
      <CardBody>
        <section aria-label="ログ確認・差分収集">
          <Title headingLevel="h1">ログ確認・差分収集</Title>
          <p>目的・対象・条件 → 実行内容の確認 → 機器別の結果</p>
          {!project ? (
            <Alert
              isInline
              variant="info"
              title="Project を選択してください。"
            />
          ) : (
            <>
              {error && <Alert isInline variant="danger" title={error} />}
              <FormGroup label="確認する内容" fieldId="logging-purpose">
                <FormSelect id="logging-purpose" value="logging">
                  <FormSelectOption value="logging" label="機器ログを確認" />
                  <FormSelectOption
                    value="baseline"
                    label="保存済み Config と現在を比較して収集（未対応）"
                    isDisabled
                  />
                  <FormSelectOption
                    value="native"
                    label="未保存の設定差分を確認（未対応）"
                    isDisabled
                  />
                </FormSelect>
              </FormGroup>
              <p>
                保存済みログを解析します。機器へ接続しません。機器からの取得は後続の実装です。
              </p>
              <fieldset
                disabled={busy || inventoryLoading}
                style={{ border: 0, padding: 0, display: "grid", gap: 16 }}
              >
                <legend>対象機器</legend>
                <FormGroup
                  label="保存済みログの取得元"
                  fieldId="logging-source-mode"
                >
                  <FormSelect
                    id="logging-source-mode"
                    value={sourceMode}
                    onChange={(_, v) => {
                      setSourceMode(v);
                      setSourceJob("");
                      changed();
                      if (v === "result") void loadSources();
                    }}
                  >
                    <FormSelectOption
                      value="latest"
                      label="機器別の最新保存済みログ"
                    />
                    <FormSelectOption
                      value="result"
                      label="指定した機器収集の結果"
                    />
                  </FormSelect>
                </FormGroup>
                {sourceMode === "result" && (
                  <>
                    <FormGroup
                      label="使用する収集結果"
                      fieldId="logging-source-job"
                    >
                      <FormSelect
                        id="logging-source-job"
                        value={sourceJob}
                        isDisabled={sourcesLoading}
                        onChange={(_, v) => {
                          setSourceJob(v);
                          changed();
                        }}
                      >
                        <FormSelectOption
                          value=""
                          label={
                            sourcesLoading
                              ? "収集結果を読込中"
                              : "収集結果を選択してください"
                          }
                        />
                        {sources.map((i) => (
                          <FormSelectOption
                            key={i.id}
                            value={i.id}
                            label={`${i.created_at} / ${i.purpose} / ${i.target_count} 台 / ${i.id}`}
                          />
                        ))}
                      </FormSelect>
                    </FormGroup>
                    {sourceCursor && (
                      <Button
                        variant="link"
                        isDisabled={sourcesLoading}
                        onClick={() => void loadSources(sourceCursor)}
                      >
                        以前の収集結果を読み込む
                      </Button>
                    )}
                    <p>
                      選択結果に含まれない機器は確認不能になります。別世代の最新ログでは補完しません。
                    </p>
                  </>
                )}
                <FormGroup label="ホスト名の部分一致" fieldId="logging-filter">
                  <TextInput
                    id="logging-filter"
                    value={filter}
                    onChange={(_, v) => setFilter(v)}
                  />
                </FormGroup>
                <Button
                  variant="secondary"
                  onClick={() => {
                    setSelected(rows.map((r) => r.hostname));
                    changed();
                  }}
                >
                  すべて選択
                </Button>{" "}
                <Button
                  variant="secondary"
                  onClick={() => {
                    setSelected(visible.map((r) => r.hostname));
                    changed();
                  }}
                >
                  絞り込んだ機器を選択
                </Button>{" "}
                <Button
                  variant="link"
                  onClick={() => {
                    setSelected([]);
                    changed();
                  }}
                >
                  選択解除
                </Button>
                <p>
                  選択 {selected.length} 台 / 表示 {visible.length} 台
                </p>
                <div style={{ maxHeight: 300, overflow: "auto" }}>
                  {visible.map((r) => (
                    <Checkbox
                      key={r.hostname}
                      id={`logging-${r.hostname}`}
                      label={r.hostname}
                      isChecked={selected.includes(r.hostname)}
                      onChange={(_, v) => {
                        setSelected(
                          v
                            ? [...selected, r.hostname]
                            : selected.filter((h) => h !== r.hostname),
                        );
                        changed();
                      }}
                    />
                  ))}
                </div>
                <FormGroup
                  label="重大度（指定値以下を抽出）"
                  fieldId="logging-severity"
                >
                  <FormSelect
                    id="logging-severity"
                    value={severity}
                    onChange={(_, v) => {
                      setSeverity(v);
                      changed();
                    }}
                  >
                    {Array.from({ length: 8 }, (_, i) => (
                      <FormSelectOption
                        key={i}
                        value={String(i)}
                        label={String(i)}
                      />
                    ))}
                  </FormSelect>
                </FormGroup>
                <FormGroup
                  label="解析基準日時からの期間"
                  fieldId="logging-window"
                >
                  <FormSelect
                    id="logging-window"
                    value={windowHours}
                    onChange={(_, v) => {
                      setWindowHours(v);
                      changed();
                    }}
                  >
                    {[
                      ["0", "全期間"],
                      ["1", "1 時間"],
                      ["24", "24 時間"],
                      ["168", "7 日"],
                    ].map(([v, label]) => (
                      <FormSelectOption key={v} value={v} label={label} />
                    ))}
                  </FormSelect>
                </FormGroup>
                <FormGroup
                  label="追加の抽出文字列（1 行 1 条件）"
                  fieldId="logging-include"
                >
                  <TextArea
                    id="logging-include"
                    value={include}
                    onChange={(_, v) => {
                      setInclude(v);
                      changed();
                    }}
                  />
                </FormGroup>
                <FormGroup
                  label="除外文字列（1 行 1 条件・除外を優先）"
                  fieldId="logging-exclude"
                >
                  <TextArea
                    id="logging-exclude"
                    value={exclude}
                    onChange={(_, v) => {
                      setExclude(v);
                      changed();
                    }}
                  />
                </FormGroup>
                <Button
                  isDisabled={
                    !selected.length ||
                    busy ||
                    inventoryLoading ||
                    (sourceMode === "result" && (!sourceJob || sourcesLoading))
                  }
                  onClick={() => void prepare()}
                >
                  入力と対象を確認
                </Button>
              </fieldset>
              {preview && (
                <section aria-label="ログ解析の実行確認">
                  <Title headingLevel="h2">実行内容の確認</Title>
                  <p>
                    {preview.count} 台 / 入力原本{" "}
                    {(preview.source_bytes / 1024 / 1024).toFixed(2)} MiB
                  </p>
                  <ul aria-label="解析する対象機器">
                    {preview.hostnames.map((host: string) => (
                      <li key={host}>{host}</li>
                    ))}
                  </ul>
                  <p>
                    解析基準日時：{preview.conditions.reference_time}
                    。確認した取得世代を固定して解析します。
                  </p>
                  <p>
                    取得元：
                    {preview.conditions.source_job ||
                      "機器別の最新保存済みログ"}
                  </p>
                  {!!preview.missing.length && (
                    <Alert
                      isInline
                      variant="warning"
                      title={`${preview.missing.length} 台は収集ログがありません。確認不能として表示します。`}
                    />
                  )}
                  <Button isDisabled={busy} onClick={() => void execute()}>
                    ログを解析
                  </Button>
                  <p>
                    同等の CLI
                    と再現入力は解析完了後に同じ画面から取得できます。
                  </p>
                </section>
              )}
              {job && <InlineJob ident={job.id} request={request} />}
            </>
          )}
        </section>
      </CardBody>
    </Card>
  );
}

export function LogDiagnosticResult({
  ident,
  value,
  request,
}: {
  ident: string;
  value: any;
  request: Request;
}) {
  const [error, setError] = useState(""),
    [text, setText] = useState("");
  const [filter, setFilter] = useState("");
  const [detail, setDetail] = useState<any>(null);
  const generation = useRef(0);
  useEffect(
    () => () => {
      generation.current++;
    },
    [ident],
  );
  const rows = value.data.hosts.filter((r: any) => r.hostname.includes(filter));
  async function show(host: string) {
    const ticket = ++generation.current;
    const file = value.files.find((f: any) => f.path === `hosts/${host}.json`);
    setText("");
    setDetail(null);
    setError("");
    try {
      const v = await request(`jobs/${ident}/artifacts/${file.id}?text=true`);
      if (ticket !== generation.current) return;
      if (!v.next_offset) {
        setDetail(JSON.parse(v.text));
        return;
      }
      setText(
        v.text +
          (v.next_offset ? "\n（続きはファイルを取得してください）" : ""),
      );
    } catch (e) {
      setError((e as Error).message);
    }
  }
  async function download(file: any) {
    setError("");
    try {
      await downloadFile(request, `jobs/${ident}/artifacts/${file.id}`);
    } catch (e) {
      setError((e as Error).message);
    }
  }
  const labels: Record<string, string> = {
    MATCH: "条件該当あり",
    NO_MATCH: "条件該当なし",
    UNKNOWN: "確認不能／要確認",
  };
  return (
    <section aria-label="機器ログの解析結果">
      <Title headingLevel="h2">機器ログの解析結果</Title>
      <p>
        対象 {value.data.hosts.length} 台 / 条件該当{" "}
        {value.data.hosts.reduce((n: number, r: any) => n + r.matched, 0)}{" "}
        件。該当は障害確定を意味しません。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <p>
        解析基準日時：{value.data.conditions.reference_time} / 重大度：
        {value.data.conditions.severity} 以下 / 期間：
        {value.data.conditions.window_hours
          ? value.data.conditions.window_hours + " 時間"
          : "全期間"}
      </p>
      <p>
        取得元：{value.data.conditions.source_job || "機器別の最新保存済みログ"}
      </p>
      <FormGroup
        label="結果のホスト名フィルター"
        fieldId="logging-result-filter"
      >
        <TextInput
          id="logging-result-filter"
          aria-label="結果のホスト名フィルター"
          value={filter}
          onChange={(_, v) => setFilter(v)}
        />
      </FormGroup>
      <div style={{ overflowX: "auto" }}>
        <table className="account-table">
          <thead>
            <tr>
              <th>ホスト</th>
              <th>状態</th>
              <th>解析件数</th>
              <th>該当件数</th>
              <th>警告</th>
              <th>取得日時</th>
              <th>詳細</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r: any) => (
              <tr key={r.hostname}>
                <th>{r.hostname}</th>
                <td>{labels[r.state]}</td>
                <td>{r.total}</td>
                <td>{r.matched}</td>
                <td>{r.error || r.warnings}</td>
                <td>{r.collected_at || "未取得"}</td>
                <td>
                  <Button variant="link" onClick={() => void show(r.hostname)}>
                    該当ログ・根拠
                  </Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <details>
        <summary>同等の CLI</summary>
        <CliCode code={value.cli} label="ログ確認の同等 CLI" />
      </details>
      <p>
        再現入力は一括成果物に含みます。サーバー上では表示されたディレクトリで実行できます。
      </p>
      <div>
        {value.files
          .filter((f: any) =>
            [
              "check-logging.txt",
              "logging-summary.csv",
              "logging-result.json",
            ].includes(f.path),
          )
          .map((f: any) => (
            <Button
              key={f.id}
              variant="secondary"
              onClick={() => void download(f)}
            >
              {f.path} を取得
            </Button>
          ))}
      </div>
      {detail && (
        <section aria-label="該当ログの詳細">
          <Title headingLevel="h3">{detail.hostname} の該当ログ</Title>
          {detail.skipped && (
            <Alert
              isInline
              variant="warning"
              title="ログを解析できません。show logging の成功応答を含む収集・共通 catalog への登録を確認してください。"
            />
          )}
          {detail.warnings.map((w: any, i: number) => (
            <Alert key={i} isInline variant="warning" title={w.message} />
          ))}
          {!detail.matches.length && (
            <p>
              該当ログはありません。機器別一覧の状態と警告も確認してください。
            </p>
          )}
          {detail.matches.map((m: any, i: number) => (
            <article key={i}>
              <p>
                {m.timestamp_text} / 重大度 {m.severity ?? "不明"} /{" "}
                {m.match_reasons.join("、")}
              </p>
              <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
                {m.raw_lines.join("\n")}
              </pre>
            </article>
          ))}
        </section>
      )}
      {text && (
        <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
          {text}
        </pre>
      )}
      <details>
        <summary>表示ソースデータ</summary>
        {value.data.hosts.map((r: any) => (
          <p key={r.hostname}>
            {r.hostname}：{r.record_id || "未取得"} / {r.raw_sha256 || "なし"}
          </p>
        ))}
      </details>
    </section>
  );
}
