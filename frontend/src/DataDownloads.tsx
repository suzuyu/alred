import { SupportCreate } from "./SupportPackages";
import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Checkbox,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { InventoryExport } from "./InventoryExport";
import { InlineJob, CliCode } from "./OfflineAnalysis";
import { downloadFile } from "./download";
type Request = (path: string, body?: object) => Promise<any>;
export function DataDownloads(props: {
  projectId: string;
  scopeId: string;
  busy: boolean;
  request: Request;
}) {
  const [kind, setKind] = useState("inventory");
  return (
    <>
      <Card>
        <CardBody>
          <FormGroup label="ダウンロードするデータ" fieldId="download-kind">
            <FormSelect
              id="download-kind"
              value={kind}
              onChange={(_, v) => setKind(v)}
            >
              <FormSelectOption value="inventory" label="機器台帳（hosts）" />
              <FormSelectOption value="evidence" label="Evidence Package" />
              <FormSelectOption value="support" label="Support Bundle" />
            </FormSelect>
          </FormGroup>
        </CardBody>
      </Card>
      {kind === "inventory" ? (
        <InventoryExport {...props} />
      ) : kind === "support" ? (
        <SupportCreate
          project={props.projectId}
          scope={props.scopeId}
          request={props.request}
        />
      ) : (
        <EvidenceCreate
          project={props.projectId}
          scope={props.scopeId}
          request={props.request}
        />
      )}
    </>
  );
}
function EvidenceCreate({
  project,
  scope,
  request,
}: {
  project: string;
  scope: string;
  request: Request;
}) {
  const [rows, setRows] = useState<any[]>([]),
    [selected, setSelected] = useState<string[]>([]),
    [root, setRoot] = useState("");
  const [sourceMode, setSourceMode] = useState("latest"),
    [sourceJob, setSourceJob] = useState("");
  const [sources, setSources] = useState<any[]>([]),
    [sourceCursor, setSourceCursor] = useState<number | null>(null);
  const [supplement, setSupplement] = useState(false);
  const [includeDciBoundaries, setIncludeDciBoundaries] = useState(false);
  async function loadSources(before?: number) {
    try {
      const value = await request(
        `projects/${project}/saved-results?` +
          new URLSearchParams({
            scope_id: scope,
            input_source: "device",
            state: "succeeded",
            ...(before ? { before: String(before) } : {}),
          }),
      );
      setSources((old) => (before ? [...old, ...value.items] : value.items));
      setSourceCursor(value.next_before);
    } catch (e) {
      setError((e as Error).message);
    }
  }
  const [profile, setProfile] = useState("digital-twin"),
    [mode, setMode] = useState("sanitized"),
    [ack, setAck] = useState(false),
    [cutoff, setCutoff] = useState("");
  const [preview, setPreview] = useState<any>(null),
    [job, setJob] = useState<any>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [inventoryLoading, setInventoryLoading] = useState(true);
  useEffect(() => {
    let active = true;
    setRows([]);
    setSelected([]);
    setInventoryLoading(!!project);
    if (project)
      request(
        `projects/${project}/inventory?scope_id=${encodeURIComponent(scope)}`,
      )
        .then((v) => {
          if (active) {
            setRows(v.rows);
            setSelected(v.rows.map((r: any) => r.hostname));
            setRoot(v.root);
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
    };
  }, [project, scope]);
  function reset() {
    setPreview(null);
    setError("");
  }
  async function prepare() {
    setBusy(true);
    reset();
    try {
      const p = await request(`projects/${project}/evidence-create-preview`, {
        scope_id: scope,
        hostnames: selected,
        profile,
        config_content: mode,
        acknowledge_sensitive_config: ack,
        at_or_before: sourceMode === "latest" ? cutoff || null : null,
        source_job: sourceMode === "result" ? sourceJob : null,
        supplement_missing: sourceMode === "result" && supplement,
        include_dci_boundaries: includeDciBoundaries,
      });
      setPreview({ ...p, request_key: crypto.randomUUID() });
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
        await request(`projects/${project}/evidence-create-jobs`, {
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
  const quote = (s: string) => "'" + s.replaceAll("'", "'\\''") + "'";
  const cli =
    sourceMode === "latest" && root
      ? `cd ${quote(root)}\nalred evidence-package create --project-dir . --latest-saved --profile ${profile} --config-content ${mode} --target-hosts ${selected.map(quote).join(" ")}${cutoff ? " --at-or-before " + quote(cutoff) : ""}${mode === "verbatim" ? " --acknowledge-sensitive-config" : ""}${includeDciBoundaries ? " --include-dci-boundaries" : ""} --keep-latest-packages 0`
      : "";
  return (
    <Card>
      <CardBody>
        <section aria-label="Evidence Package 作成">
          <Title headingLevel="h1">Evidence Package</Title>
          <p>
            最新の保存済みデータ、または指定した機器収集の結果から作成します。新しい機器アクセスは行いません。Health
            レポート用 profile は接続準備中です。
          </p>
          {error && <Alert isInline variant="danger" title={error} />}
          <fieldset
            disabled={busy || inventoryLoading}
            style={{
              display: "grid",
              gap: 16,
              border: 0,
              padding: 0,
              minWidth: 0,
            }}
          >
            <FormGroup label="作成元データ" fieldId="evidence-source-mode">
              <FormSelect
                id="evidence-source-mode"
                value={sourceMode}
                onChange={(_, v) => {
                  setSourceMode(v);
                  setSourceJob("");
                  setSupplement(false);
                  reset();
                  if (v === "result") void loadSources();
                }}
              >
                <FormSelectOption value="latest" label="最新の保存済みデータ" />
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
                  fieldId="evidence-source-job"
                >
                  <FormSelect
                    id="evidence-source-job"
                    value={sourceJob}
                    onChange={(_, v) => {
                      setSourceJob(v);
                      reset();
                    }}
                  >
                    <FormSelectOption
                      value=""
                      label="収集結果を選択してください"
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
                    onClick={() => void loadSources(sourceCursor)}
                  >
                    以前の収集結果を読み込む
                  </Button>
                )}
                <Checkbox
                  id="evidence-supplement"
                  label="不足する機器・成果物だけ、指定収集の完了時刻以前の最新で補完する"
                  isChecked={supplement}
                  onChange={(_, v) => {
                    setSupplement(v);
                    reset();
                  }}
                />
                <p>
                  指定した収集の
                  Config・ログは後日の最新へ差し替えません。補完した機器と取得時刻は作成前に確認できます。未登録・取得失敗の成果物は欠損として扱います。
                </p>
              </>
            )}
            <FormGroup label="用途（--profile）" fieldId="evidence-profile">
              <FormSelect
                id="evidence-profile"
                value={profile}
                onChange={(_, v) => {
                  setProfile(v);
                  reset();
                }}
              >
                <FormSelectOption
                  value="digital-twin"
                  label="digital-twin：ラボ生成用"
                />
                <FormSelectOption
                  value="ai-analysis"
                  label="ai-analysis：解析用（仮名化）"
                />
              </FormSelect>
            </FormGroup>
            <FormGroup label="Config の機密区分" fieldId="evidence-mode">
              <FormSelect
                id="evidence-mode"
                value={mode}
                onChange={(_, v) => {
                  setMode(v);
                  setAck(false);
                  reset();
                }}
              >
                <FormSelectOption value="sanitized" label="秘密値を除去" />
                <FormSelectOption
                  value="verbatim"
                  label="原文を含む（機密情報の取得権限が必要）"
                />
              </FormSelect>
            </FormGroup>
            {mode === "verbatim" && (
              <Checkbox
                id="evidence-ack"
                label="認証情報を含み得る原文 Config の持ち出しを確認しました"
                isChecked={ack}
                onChange={(_, v) => {
                  setAck(v);
                  reset();
                }}
              />
            )}
            {sourceMode === "latest" && (
              <FormGroup
                label="取得日時の上限（任意・タイムゾーン付き ISO 8601）"
                fieldId="evidence-cutoff"
              >
                <TextInput
                  id="evidence-cutoff"
                  value={cutoff}
                  onChange={(_, v) => {
                    setCutoff(v);
                    reset();
                  }}
                  placeholder="2026-09-26T12:00:00+09:00"
                />
              </FormGroup>
            )}
            <Checkbox
              id="evidence-dci-boundaries"
              label="DCI の PE・閉域参照を含める"
              isChecked={includeDciBoundaries}
              onChange={(_, value) => {
                setIncludeDciBoundaries(value);
                reset();
              }}
            />
            {includeDciBoundaries && (
              <p>
                全参加 BGW／RS が対象に含まれる DCI
                だけを採用します。境界は公開台帳版の登録情報です。
                匿名化時は事業者・閉域・PE
                の名前も変換します。機器アクセスは行いません。
              </p>
            )}
            <fieldset>
              <legend>対象機器</legend>
              <Checkbox
                id="evidence-all"
                label="すべて選択"
                isChecked={rows.length > 0 && selected.length === rows.length}
                onChange={(_, v) => {
                  setSelected(v ? rows.map((r) => r.hostname) : []);
                  reset();
                }}
              />
              {rows.map((r) => (
                <Checkbox
                  key={r.hostname}
                  id={"evidence-" + r.hostname}
                  label={r.hostname}
                  isChecked={selected.includes(r.hostname)}
                  onChange={(_, v) => {
                    setSelected(
                      v
                        ? [...selected, r.hostname]
                        : selected.filter((h) => h !== r.hostname),
                    );
                    reset();
                  }}
                />
              ))}
            </fieldset>
            <Button
              isDisabled={
                busy ||
                !selected.length ||
                (sourceMode === "result" && !sourceJob) ||
                (mode === "verbatim" && !ack)
              }
              onClick={() => void prepare()}
            >
              作成内容・取得時刻を確認
            </Button>
            <details>
              <summary>同等の CLI</summary>
              {sourceMode === "result" && !preview && (
                <Button
                  variant="link"
                  isDisabled={
                    busy ||
                    !sourceJob ||
                    !selected.length ||
                    (mode === "verbatim" && !ack)
                  }
                  onClick={() => void prepare()}
                >
                  固定入力の CLI を表示
                </Button>
              )}
              <CliCode
                label="Evidence 作成の同等 CLI"
                code={preview?.cli || cli}
              />
              <p>
                最新データの確認前 CLI
                は実行時の最新を選択します。指定結果と確認後の CLI
                は固定した世代を使用します。
              </p>
            </details>
            {preview && (
              <section aria-label="Evidence 作成確認">
                <Title headingLevel="h2">
                  固定した対象：{preview.count} 台
                </Title>
                <p>
                  原本サイズ合計：{preview.source_bytes.toLocaleString()}{" "}
                  bytes。機器・成果物ごとに取得時刻が異なります。
                </p>
                <p>
                  必要作業容量の目安：
                  {preview.working_bytes_estimate.toLocaleString()} bytes
                  （原本の分割・変換・圧縮のための一時領域。圧縮後のサイズとは異なります）。
                </p>
                {preview.missing.length > 0 && (
                  <Alert
                    isInline
                    variant="warning"
                    title="未取得データがあります。digital-twin の Config 欠損は作成エラーになります。"
                  />
                )}
                {preview.dci_boundary_domains !== undefined && (
                  <p>
                    DCI 境界：{preview.dci_boundary_domains} domain（全参加
                    BGW／RS を含む登録）。
                    取得日時の上限は収集データに適用し、境界登録の時刻とは異なります。
                  </p>
                )}
                <EvidenceSelection selection={preview} />
                <Button isDisabled={busy} onClick={() => void execute()}>
                  Evidence Package を作成
                </Button>
              </section>
            )}
          </fieldset>
          {job && <InlineJob ident={job.id} request={request} />}
        </section>
      </CardBody>
    </Card>
  );
}
export function EvidenceResult({
  ident,
  value,
  request,
}: {
  ident: string;
  value: any;
  request: Request;
}) {
  const [error, setError] = useState("");
  return (
    <section aria-label="Evidence Package 作成結果">
      <Title headingLevel="h2">Evidence Package 作成結果</Title>
      {error && <Alert isInline variant="danger" title={error} />}
      <p>
        機器別の固定した保存データから作成しました。単一時点での一斉収集ではありません。
      </p>
      {value.data.selection && (
        <EvidenceSelection selection={value.data.selection} />
      )}
      {value.data.missing?.length > 0 && (
        <Alert
          isInline
          variant="warning"
          title={`${value.data.missing.length} 件の未取得データを含む選択です。`}
        />
      )}
      {value.files
        .filter((f: any) => /\.(tar.gz|sha256)$/.test(f.path))
        .map((f: any) => (
          <Button
            key={f.id}
            variant="secondary"
            onClick={() =>
              void downloadFile(
                request,
                `jobs/${ident}/artifacts/${f.id}`,
              ).catch((e) => setError(e.message))
            }
          >
            {f.path.split("/").pop()} を取得
          </Button>
        ))}
      <details>
        <summary>同等の CLI</summary>
        <CliCode label="Evidence Package 再生成 CLI" code={value.cli} />
      </details>
      <details>
        <summary>表示ソースデータ</summary>
        <p>固定 snapshot：{value.data.source_snapshot}</p>
      </details>
    </section>
  );
}

function EvidenceSelection({ selection }: { selection: any }) {
  return (
    <section aria-label="採用データと取得日時">
      <p>
        比較基準：{selection.reference_time}
        （指定収集の完了時刻、指定時刻、または選択内の最新取得日時）
      </p>
      {selection.entries.some((e: any) => e.older) && (
        <Alert
          isInline
          variant="warning"
          title="基準より古い取得データを含みます。機器ごとの取得日時を確認してください。"
        />
      )}
      <div style={{ overflowX: "auto" }}>
        <table className="account-table">
          <thead>
            <tr>
              <th>機器</th>
              <th>種別</th>
              <th>取得日時</th>
              <th>採用元</th>
            </tr>
          </thead>
          <tbody>
            {selection.entries.map((e: any) => (
              <tr key={e.device_id + e.kind}>
                <td>{e.hostname || e.device_id}</td>
                <td>{e.kind}</td>
                <td>
                  {e.collected_at || "未取得"}
                  {e.older && <strong>（基準より古い取得）</strong>}
                </td>
                <td>
                  {(
                    {
                      selected: "指定した収集結果",
                      supplement: "基準時刻以前から補完",
                      missing: "未取得",
                      latest: "保存済み最新",
                    } as Record<string, string>
                  )[e.origin] || e.origin}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
