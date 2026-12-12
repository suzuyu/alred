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
  NumberInput,
  Title,
} from "@patternfly/react-core";
import { InlineJob, CliCode } from "./OfflineAnalysis";
import { downloadFile } from "./download";
type Request = (path: string, body?: object) => Promise<any>;
export function SupportCreate({
  project,
  scope,
  request,
}: {
  project: string;
  scope: string;
  request: Request;
}) {
  const [items, setItems] = useState<any[]>([]),
    [cursor, setCursor] = useState<number | null>(null),
    [source, setSource] = useState(""),
    [detail, setDetail] = useState<any>(null),
    [fabric, setFabric] = useState("");
  const [phase, setPhase] = useState("all"),
    [split, setSplit] = useState("none"),
    [max, setMax] = useState(100),
    [include, setInclude] = useState([true, true, true]);
  const [preview, setPreview] = useState<any>(null),
    [job, setJob] = useState<any>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const base = `projects/${project}/support-create`,
    saved = `projects/${project}/saved-results`;
  async function load(before?: number) {
    setBusy(true);
    setError("");
    try {
      const v = await request(
        saved +
          "?" +
          new URLSearchParams({
            scope_id: scope,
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
    setPreview(null);
    setDetail(null);
    setFabric("");
    if (source)
      request(
        `${saved}/${source}/artifacts?scope_id=${encodeURIComponent(scope)}`,
      )
        .then((v) => {
          if (active) {
            setDetail(v);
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
  function reset() {
    setPreview(null);
    setError("");
  }
  async function prepare() {
    setBusy(true);
    reset();
    try {
      const v = await request(base + "-preview", {
        scope_id: scope,
        source_job: source,
        fabric_id: fabric || null,
        phase,
        split,
        max_size_mib: max,
        include_generated_config: include[0],
        include_rollback_config: include[1],
        include_raw_logging: include[2],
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
        <section aria-label="Support Bundle 作成">
          <Title headingLevel="h1">Support Bundle</Title>
          <p>
            保存済み収集結果を固定して、秘密値除去・secret scan
            を通した障害解析用 Bundle
            を作成します。元結果の全対象の機密参照権限が必要です。インポートは提供しません。
          </p>
          {error && <Alert isInline variant="danger" title={error} />}
          <div style={{ display: "grid", gap: 16 }}>
            <FormGroup label="元の収集結果" fieldId="support-source">
              <FormSelect
                id="support-source"
                value={source}
                onChange={(_, v) => setSource(v)}
              >
                <FormSelectOption value="" label="収集結果を選択してください" />
                {items.map((r) => (
                  <FormSelectOption
                    key={r.id}
                    value={r.id}
                    label={`${r.created_at} / ${r.purpose} / ${r.id}`}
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
                以前の結果を読み込む
              </Button>
            )}
            {detail?.fabric_results && (
              <FormGroup label="Bundle の対象 Fabric" fieldId="support-fabric">
                <FormSelect
                  id="support-fabric"
                  value={fabric}
                  onChange={(_, v) => {
                    setFabric(v);
                    reset();
                  }}
                >
                  {detail.fabric_results.map((f: any) => (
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
            <FormGroup label="含める phase" fieldId="support-phase">
              <FormSelect
                id="support-phase"
                value={phase}
                onChange={(_, v) => {
                  setPhase(v);
                  reset();
                }}
              >
                {["all", "before", "after", "rollback"].map((v) => (
                  <FormSelectOption key={v} value={v} label={v} />
                ))}
              </FormSelect>
            </FormGroup>
            <FormGroup label="分割方法" fieldId="support-split">
              <FormSelect
                id="support-split"
                value={split}
                onChange={(_, v) => {
                  setSplit(v);
                  reset();
                }}
              >
                <FormSelectOption value="none" label="分割しない" />
                <FormSelectOption value="phase" label="phase ごと" />
                <FormSelectOption value="device" label="機器ごと" />
              </FormSelect>
            </FormGroup>
            <FormGroup label="各 Bundle の上限（MiB）" fieldId="support-max">
              <NumberInput
                inputName="support-max"
                inputAriaLabel="各 Bundle の上限（MiB）"
                value={max}
                min={1}
                max={1024}
                onMinus={() => {
                  setMax(Math.max(1, max - 1));
                  reset();
                }}
                onPlus={() => {
                  setMax(Math.min(1024, max + 1));
                  reset();
                }}
                onChange={(e) => {
                  setMax(Number((e.target as HTMLInputElement).value));
                  reset();
                }}
              />
            </FormGroup>
            {[
              "生成 Config を含む",
              "rollback Config を含む",
              "show logging を含む",
            ].map((label, index) => (
              <Checkbox
                key={label}
                id={"support-include-" + index}
                label={label}
                isChecked={include[index]}
                onChange={(_, v) => {
                  setInclude(include.map((n, i) => (i === index ? v : n)));
                  reset();
                }}
              />
            ))}
            <Button
              isDisabled={busy || !source || !detail}
              onClick={() => void prepare()}
            >
              Bundle の作成内容を確認
            </Button>
            {preview && (
              <section aria-label="Support Bundle 確認">
                <p>
                  変更 ID：{preview.change_id} / 対象：{preview.count} 台 /
                  元データ：{preview.source_bytes.toLocaleString()} bytes
                </p>
                <Button isDisabled={busy} onClick={() => void execute()}>
                  Support Bundle を作成
                </Button>
                <p>
                  同等 CLI
                  は、固定した再生成用入力の保存後に実行結果へ表示します。
                </p>
              </section>
            )}
            {job && <InlineJob ident={job.id} request={request} />}
          </div>
        </section>
      </CardBody>
    </Card>
  );
}
export function SupportResult({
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
    <section aria-label="Support Bundle 作成結果">
      <Title headingLevel="h2">Support Bundle 作成結果</Title>
      <p>
        変更 ID：{value.data.change_id} / phase：{value.data.phase}
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        {value.files
          .filter((f: any) => f.path.startsWith("packages/"))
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
      </div>
      <details>
        <summary>同等の CLI</summary>
        <CliCode label="Support Bundle の同等 CLI" code={value.cli} />
        <p>
          再生成用の private
          な入力はサーバー側に保管します。ダウンロードには含まれません。
        </p>
      </details>
    </section>
  );
}
