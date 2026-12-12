import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { InlineJob, CliCode } from "./OfflineAnalysis";
type Request = (path: string, body?: object) => Promise<any>;
export function OverlayConvergence({
  project,
  scope,
  request,
}: {
  project: string;
  scope: string;
  request: Request;
}) {
  const [items, setItems] = useState<any[]>([]),
    [start, setStart] = useState(""),
    [end, setEnd] = useState("");
  const [required, setRequired] = useState("2"),
    [preview, setPreview] = useState<any>(null),
    [job, setJob] = useState<any>(null);
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [refresh, setRefresh] = useState(0);
  const base = `projects/${project}/overlay-convergence`;
  useEffect(() => {
    let active = true;
    setPreview(null);
    setItems([]);
    setStart("");
    setEnd("");
    void request(`${base}-candidates?scope_id=${encodeURIComponent(scope)}`)
      .then((v) => {
        if (active) setItems(v.items);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [project, scope, refresh]);
  async function confirm() {
    setBusy(true);
    setError("");
    try {
      const v = await request(base + "-preview", {
        scope_id: scope,
        start_job: start,
        end_job: end,
        consecutive_passes: Number(required),
      });
      setPreview({ ...v, request_key: crypto.randomUUID() });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function run() {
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
    <section aria-label="保存済み Overlay の収束確認">
      <Title headingLevel="h2">収束状況を確認</Title>
      <p>
        同じ before
        を使った診断の開始・終了を指定します。途中の試行を省略せず、古い順に評価します。機器の再収集や定期監視は行いません。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <Button
        variant="secondary"
        isDisabled={busy}
        onClick={() => setRefresh((v) => v + 1)}
      >
        診断系列を更新
      </Button>
      {!items.length && (
        <p>
          選択できる診断がありません。まず保存済み after の Overlay
          診断を実行してください。
        </p>
      )}
      <fieldset disabled={busy} style={{ border: 0, padding: 0 }}>
        {[
          ["start", "開始の診断", start, setStart],
          ["end", "終了の診断", end, setEnd],
        ].map(([id, label, value, setter]: any) => (
          <FormGroup key={id} label={label} fieldId={`convergence-${id}`}>
            <FormSelect
              id={`convergence-${id}`}
              value={value}
              onChange={(_, v) => {
                setter(v);
                setPreview(null);
              }}
            >
              <FormSelectOption value="" label="診断を選択してください" />
              {items.map((i) => (
                <FormSelectOption
                  key={i.id}
                  value={i.id}
                  label={`${i.change_id} / ${new Date(i.created_at * 1000).toLocaleString()} / ${i.assessment} / ${i.id}`}
                />
              ))}
            </FormSelect>
          </FormGroup>
        ))}
        <FormGroup label="必要な連続成功回数" fieldId="convergence-required">
          <TextInput
            id="convergence-required"
            type="number"
            min={1}
            max={100}
            value={required}
            onChange={(_, v) => {
              setRequired(v);
              setPreview(null);
            }}
          />
        </FormGroup>
        <Button
          isDisabled={
            busy ||
            !start ||
            !end ||
            !Number.isInteger(Number(required)) ||
            Number(required) < 1 ||
            Number(required) > 100
          }
          onClick={() => void confirm()}
        >
          収束確認の入力を確認
        </Button>
        <Button
          variant="link"
          isDisabled={busy || !start || !end}
          onClick={() => void confirm()}
        >
          同等の CLI を表示
        </Button>
      </fieldset>
      {preview && (
        <section aria-label="収束確認の固定系列">
          <p>
            途中で条件を達成した履歴と、最後の観測結果は別に表示します。設定保存の許可には使いません。
          </p>
          <table>
            <thead>
              <tr>
                <th>順序</th>
                <th>観測日時</th>
                <th>診断結果</th>
              </tr>
            </thead>
            <tbody>
              {preview.attempts.map((a: any, i: number) => (
                <tr key={a.job}>
                  <td>{i + 1}</td>
                  <td>{a.observed_at}</td>
                  <td>{a.assessment}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <details>
            <summary>同等の CLI</summary>
            <CliCode code={preview.cli} label="収束確認の実行前 CLI" />
          </details>
          <Button isDisabled={busy} onClick={() => void run()}>
            保存済み系列の収束確認を実行
          </Button>
        </section>
      )}
      {job && <InlineJob ident={job.id} request={request} />}
    </section>
  );
}
