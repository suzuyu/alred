import { topologyTime, collectedAtLabel } from "./topologyTime";
import { OverlayConvergence } from "./OverlayConvergence";
import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  FormGroup,
  FormSelect,
  FormSelectOption,
  Title,
  TextInput,
} from "@patternfly/react-core";
import { InlineJob, CliCode } from "./OfflineAnalysis";
import { downloadFile } from "./download";
type Request = (path: string, body?: object) => Promise<any>;
export function OverlayDiagnostics({
  project,
  scope,
  request,
}: {
  project: string;
  scope: string;
  request: Request;
}) {
  const [items, setItems] = useState<any[]>([]),
    [cursor, setCursor] = useState<number | null>(null);
  const [source, setSource] = useState(""),
    [sourceDetail, setSourceDetail] = useState<any>(null),
    [fabric, setFabric] = useState("");
  const [preview, setPreview] = useState<any>(null),
    [job, setJob] = useState<any>(null);
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [purpose, setPurpose] = useState("discover"),
    [expected, setExpected] = useState<string | null>(null),
    [expectedName, setExpectedName] = useState("");
  const saved = `projects/${encodeURIComponent(project)}/saved-results`;
  const base = `projects/${encodeURIComponent(project)}/overlay-diagnostics`;
  async function load(before?: number) {
    setError("");
    setBusy(true);
    try {
      const v = await request(
        saved +
          "?" +
          new URLSearchParams({
            scope_id: scope,
            profile: "nxos-overlay",
            state: "succeeded",
            ...(before ? { before: String(before) } : {}),
          }),
      );
      setItems((old) => (before ? [...old, ...v.items] : v.items));
      setCursor(v.next_before);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    if (project) void load();
  }, [project, scope]);
  useEffect(() => {
    let active = true;
    setSourceDetail(null);
    setFabric("");
    setPreview(null);
    if (!source) return;
    request(
      `${saved}/${source}/artifacts?scope_id=${encodeURIComponent(scope)}`,
    )
      .then((v) => {
        if (active) {
          setSourceDetail(v);
          setFabric(v.fabric_results?.[0]?.id || "");
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [source]);
  async function prepare() {
    setBusy(true);
    setError("");
    setPreview(null);
    try {
      const v = await request(base + "-preview", {
        scope_id: scope,
        after_job: source,
        fabric_id: fabric || null,
        change_set: purpose === "declared" ? expected : null,
      });
      setPreview({ ...v, request_key: crypto.randomUUID() });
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
        <section aria-label="Overlay 診断">
          <Title headingLevel="h1">Overlay 診断</Title>
          <p>
            保存済み before／after
            から新規変更を発見して評価します。機器へ接続せず、元の Operation
            の状態は変更しません。
          </p>
          {error && <Alert isInline variant="danger" title={error} />}
          {!project ? (
            <Alert
              isInline
              variant="info"
              title="Project を選択してください。"
            />
          ) : (
            <div style={{ display: "grid", gap: 16 }}>
              <FormGroup
                label="診断の目的"
                fieldId="overlay-diagnostic-purpose"
              >
                <FormSelect
                  id="overlay-diagnostic-purpose"
                  value={purpose}
                  onChange={(_, v) => {
                    setPurpose(v);
                    setPreview(null);
                  }}
                >
                  <FormSelectOption
                    value="discover"
                    label="変更前後を診断：新規変更を発見して確認"
                  />
                  <FormSelectOption
                    value="declared"
                    label="期待値ファイルと照合"
                  />
                  <FormSelectOption value="converge" label="収束状況を確認" />
                </FormSelect>
              </FormGroup>
              {purpose === "converge" ? (
                <OverlayConvergence
                  project={project}
                  scope={scope}
                  request={request}
                />
              ) : (
                <>
                  {purpose === "declared" && (
                    <FormGroup
                      label="期待値 YAML（OverlayChangeSet）"
                      fieldId="overlay-expected-file"
                    >
                      <input
                        id="overlay-expected-file"
                        type="file"
                        accept=".yaml,.yml"
                        onChange={async (e) => {
                          setExpected(null);
                          setExpectedName("");
                          setPreview(null);
                          setError("");
                          const file = e.target.files?.[0];
                          if (!file) return;
                          if (file.size > 2 * 1024 ** 2) {
                            setError(
                              "期待値 YAML は 2 MiB 以下にしてください。",
                            );
                            return;
                          }
                          try {
                            const text = new TextDecoder("utf-8", {
                              fatal: true,
                            }).decode(await file.arrayBuffer());
                            setExpected(text);
                            setExpectedName(file.name);
                          } catch {
                            setError(
                              "期待値 YAML は UTF-8 で保存してください。",
                            );
                          }
                        }}
                      />
                      <p>
                        {expectedName} / Snapshot と同じ変更
                        ID・対象機器を指定してください。
                      </p>
                    </FormGroup>
                  )}
                  <FormGroup
                    label="before を含む収集結果（after）"
                    fieldId="overlay-diagnostic-source"
                  >
                    <FormSelect
                      id="overlay-diagnostic-source"
                      value={source}
                      onChange={(_, v) => setSource(v)}
                    >
                      <FormSelectOption
                        value=""
                        label="nxos-overlay の after を選択してください"
                      />
                      {items
                        .filter((r) => r.purpose === "after")
                        .map((r) => (
                          <FormSelectOption
                            key={r.id}
                            value={r.id}
                            label={`${topologyTime(r.created_at)} JST / ${r.id}`}
                          />
                        ))}
                    </FormSelect>
                  </FormGroup>
                  {cursor && (
                    <Button
                      variant="secondary"
                      isDisabled={busy}
                      onClick={() => void load(cursor)}
                    >
                      以前の収集結果を読み込む
                    </Button>
                  )}
                  {!items.some((r) => r.purpose === "after") && (
                    <p>
                      選択できる結果がありません。「収集・正常性確認」で
                      nxos-overlay を含む before／after を収集してください。
                    </p>
                  )}
                  {sourceDetail?.fabric_results && (
                    <FormGroup
                      label="診断対象の Fabric"
                      fieldId="overlay-diagnostic-fabric"
                    >
                      <FormSelect
                        id="overlay-diagnostic-fabric"
                        value={fabric}
                        onChange={(_, v) => {
                          setFabric(v);
                          setPreview(null);
                        }}
                      >
                        {sourceDetail.fabric_results.map((f: any) => (
                          <FormSelectOption
                            key={f.id}
                            value={f.id}
                            label={f.name}
                            isDisabled={f.state !== "succeeded"}
                          />
                        ))}
                      </FormSelect>
                    </FormGroup>
                  )}
                  <Button
                    isDisabled={
                      busy ||
                      !source ||
                      !sourceDetail ||
                      (purpose === "declared" && expected === null)
                    }
                    onClick={() => void prepare()}
                  >
                    診断入力を確認
                  </Button>
                  {preview && (
                    <section aria-label="Overlay 診断の確認">
                      <Title headingLevel="h2">固定した診断入力</Title>
                      <p>
                        変更 ID：{preview.change_id} / 対象{" "}
                        {preview.hosts.length} 台
                      </p>
                      <p>{preview.hosts.join("、")}</p>
                      <p>取得 Job：{preview.source_job}{fabric && ` ／ Fabric：${fabric}`}</p>
                      <table className="account-table"><thead><tr><th>工程</th><th>{collectedAtLabel}</th></tr></thead><tbody>{Object.entries(preview.snapshots).map(([phase, item]: [string, any]) => <tr key={phase}><td>{phase}</td><td>{topologyTime(item.collected_at)}</td></tr>)}</tbody></table>
                      {preview.expected_sha256 && (
                        <p>期待値 SHA-256：{preview.expected_sha256}</p>
                      )}
                      <p>
                        設定・運用状態・既存通信への影響を、保存された観測範囲内で評価します。
                      </p>
                      <Button isDisabled={busy} onClick={() => void execute()}>
                        Overlay 診断を実行
                      </Button>
                      <details>
                        <summary>表示ソースデータ</summary>
                        {Object.entries(preview.snapshots).map(
                          ([phase, item]: [string, any]) => (
                            <p key={phase}>
                              {phase}：{item.path} / SHA-256 {item.sha256}
                            </p>
                          ),
                        )}
                      </details>
                    </section>
                  )}
                  {job && <InlineJob ident={job.id} request={request} />}
                </>
              )}
            </div>
          )}
        </section>
      </CardBody>
    </Card>
  );
}
export function OverlayDiagnosticResult({
  ident,
  value,
  request,
}: {
  ident: string;
  value: any;
  request: Request;
}) {
  const [filter, setFilter] = useState(""),
    [attention, setAttention] = useState("all"),
    [error, setError] = useState("");
  const checks = (value.data.checks || []).filter(
    (r: any) =>
      `${r.hostname || r.host || ""} ${r.resource} ${r.message}`.includes(
        filter,
      ) &&
      (attention === "all" || !["PASS", "NOT_APPLICABLE"].includes(r.result)),
  );
  async function download(file: any) {
    setError("");
    try {
      await downloadFile(request, `jobs/${ident}/artifacts/${file.id}`);
    } catch (e) {
      setError((e as Error).message);
    }
  }
  if (value.data.attempts) {
    const attempts = value.data.attempts;
    const last = attempts[attempts.length - 1];
    return (
      <section aria-label="Overlay 収束確認の結果">
        <Title headingLevel="h2">保存済み系列の収束確認</Title>
        <p>
          条件達成の履歴：{value.data.converged ? "あり" : "なし"} ／ 最終試行：
          {last?.result} ／ 末尾の連続成功回数：{last?.consecutive_passes} /{" "}
          {value.data.required_consecutive_passes}
        </p>
        <Alert
          isInline
          variant={
            last?.consecutive_passes >= value.data.required_consecutive_passes
              ? "info"
              : "warning"
          }
          title="保存済み観測の評価です。現在の安定性や設定保存の許可を意味しません。"
        />
        {error && <Alert isInline variant="danger" title={error} />}
        <table>
          <thead>
            <tr>
              <th>順序</th>
              <th>観測日時</th>
              <th>結果</th>
              <th>連続成功回数</th>
            </tr>
          </thead>
          <tbody>
            {attempts.map((a: any) => (
              <tr key={a.attempt}>
                <td>{a.attempt}</td>
                <td>
                  {value.convergence?.observations?.[a.attempt - 1] ||
                    "UNKNOWN"}
                </td>
                <td>{a.result}</td>
                <td>{a.consecutive_passes}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <details>
          <summary>表示ソースデータ</summary>
          {attempts.map((a: any) => (
            <p key={a.attempt}>{a.source_file}</p>
          ))}
        </details>
        <details>
          <summary>同等の CLI</summary>
          <CliCode code={value.cli} label="収束確認の CLI" />
        </details>
        {value.files
          .filter((f: any) => f.path.endsWith("/convergence.json"))
          .map((f: any) => (
            <Button key={f.id} onClick={() => void download(f)}>
              収束確認 JSON をダウンロード
            </Button>
          ))}
      </section>
    );
  }
  return (
    <section aria-label="Overlay 診断結果">
      <Title headingLevel="h2">Overlay 診断結果：{value.data.result}</Title>
      <p>
        OBSERVED_HEALTHY
        は発見した変更の観測結果です。登録済み期待値の照合を表す VERIFIED
        とは区別します。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <p>
        {Object.entries(value.data.sections || {})
          .map(([k, v]) => `${k}: ${v}`)
          .join(" / ")}
      </p>
      <FormGroup
        label="ホスト・リソース・詳細の検索"
        fieldId="overlay-diagnostic-query"
      >
        <TextInput
          id="overlay-diagnostic-query"
          value={filter}
          onChange={(_, v) => setFilter(v)}
        />
      </FormGroup>
      <FormGroup label="表示する判定" fieldId="overlay-diagnostic-attention">
        <FormSelect
          id="overlay-diagnostic-attention"
          value={attention}
          onChange={(_, v) => setAttention(v)}
        >
          <FormSelectOption value="all" label="すべて" />
          <FormSelectOption value="attention" label="要確認" />
        </FormSelect>
      </FormGroup>
      <div style={{ overflowX: "auto" }}>
        <table className="account-table">
          <thead>
            <tr>
              <th>区分</th>
              <th>ホスト</th>
              <th>リソース</th>
              <th>判定</th>
              <th>詳細</th>
            </tr>
          </thead>
          <tbody>
            {checks.map((r: any, i: number) => (
              <tr key={i}>
                <td>{r.section}</td>
                <td>{r.hostname || r.host}</td>
                <td>{r.resource}</td>
                <td>{r.result}</td>
                <td>{r.message}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!checks.length && (
        <p>
          表示条件に一致する判定はありません。判定対象がないことを正常とはみなしません。
        </p>
      )}
      <details>
        <summary>同等の CLI</summary>
        <CliCode label="Overlay 診断の同等 CLI" code={value.cli} />
        <p>CLI の再実行では別の空の operations root を指定してください。</p>
      </details>
      <div>
        {value.files
          .filter((f: any) =>
            /overlay\/(health-result.json|overlay-summary.md|discovered-changes.yaml)$/.test(
              f.path,
            ),
          )
          .map((f: any) => (
            <Button
              key={f.id}
              variant="secondary"
              onClick={() => void download(f)}
            >
              {f.path.split("/").pop()} を取得
            </Button>
          ))}
      </div>
      <details>
        <summary>表示ソースデータ</summary>
        {value.files
          .filter((f: any) => f.path.startsWith("inputs/"))
          .map((f: any) => (
            <p key={f.id}>
              {f.path} / SHA-256 {f.sha256}
            </p>
          ))}
      </details>
    </section>
  );
}
