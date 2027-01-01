import { CliCode } from "./OfflineAnalysis";
import React, { useEffect, useState } from "react";
import {
  Alert,
  Spinner,
  Button,
  FormGroup,
  FormSelect,
  FormSelectOption,
} from "@patternfly/react-core";

export function DeviceLog({
  project,
  scope,
  hostname,
  initialRecord = "",
  generation,
  get,
}: {
  project: string;
  scope: string;
  hostname: string;
  initialRecord?: string;
  generation: string | null;
  get: (path: string) => Promise<any>;
}) {
  const [presentation, setPresentation] = useState("readable");
  const [value, setValue] = useState<any>(null);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [record, setRecord] = useState(initialRecord);
  const [commandId, setCommandId] = useState("");
  const [before, setBefore] = useState("");
  const [after, setAfter] = useState("");
  const [selection, setSelection] = useState<any>(null);
  const [selectionError, setSelectionError] = useState("");
  const [comparison, setComparison] = useState<{
    before: string;
    after: string;
    command: string;
  } | null>(null);
  const path = `projects/${encodeURIComponent(project)}/devices/${encodeURIComponent(hostname)}/log?scope_id=${encodeURIComponent(scope)}&presentation=${presentation}`;
  useEffect(() => {
    setCommandId("");
    setRecord(initialRecord);
    setBefore("");
    setAfter("");
    setComparison(null);
  }, [project, scope, hostname, generation, initialRecord]);
  useEffect(() => {
    let active = true;
    setValue(null);
    setError("");
    const query = new URLSearchParams({ record_id: record });
    if (comparison) {
      query.set("before", comparison.before);
      query.set("after", comparison.after);
      if (comparison.command) query.set("command_id", comparison.command);
    }
    get(path + "&" + query.toString())
      .then((data) => {
        if (active) setValue(data);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [path, generation, record, comparison, refresh]);
  useEffect(() => {
    let active = true;
    setSelection(null);
    setSelectionError("");
    if (!value?.record_id) return;
    const query = new URLSearchParams({
      selection_only: "true",
      after: after || value.record_id,
    });
    if (before) query.set("before", before);
    get(path + "&" + query.toString())
      .then((data) => {
        if (!active) return;
        setSelection(data.selection);
        if (!after) setAfter(data.selection?.after?.id || "");
        if (!before) setBefore(data.selection?.before?.id || "");
      })
      .catch((e) => {
        if (active) setSelectionError(e.message);
      });
    return () => {
      active = false;
    };
  }, [path, generation, value?.record_id, before, after]);
  const currentComparison =
    comparison &&
    comparison.before === before &&
    comparison.after === after &&
    comparison.command === commandId;
  const revisions = [...(value?.revisions || [])];
  for (const candidate of [selection?.before, selection?.after]) {
    if (candidate && !revisions.some((r: any) => r.id === candidate.id))
      revisions.push(candidate);
  }
  return (
    <section aria-label={`${hostname} の収集ログ`}>
      <FormGroup label="ログの表示形式" fieldId="log-presentation">
        <FormSelect
          id="log-presentation"
          value={presentation}
          onChange={(_, v) => setPresentation(v)}
        >
          <FormSelectOption
            value="readable"
            label="読みやすい表示（コマンド見出し付き）"
          />
          <FormSelectOption
            value="technical"
            label="収集情報付き表示（従来形式）"
          />
        </FormSelect>
      </FormGroup>
      {error ? (
        <>
          <Alert isInline variant="danger" title={error} />
          <Button
            onClick={() => {
              setRecord(initialRecord);
              setBefore("");
              setAfter("");
              setCommandId("");
              setComparison(null);
              setRefresh((n) => n + 1);
            }}
          >
            {initialRecord ? "指定の収集ログを再確認" : "最新成功ログに戻る"}
          </Button>
        </>
      ) : !value ? (
        <Spinner aria-label="収集ログを読み込み中" size="md" />
      ) : !value.available ? (
        <p>{value.message}</p>
      ) : (
        <>
          {value.presentation_warning && (
            <Alert isInline variant="info" title={value.presentation_warning} />
          )}
          <p>表示中ログの取得日時：{value.collected_at}</p>
          <p>
            ホスト単位の統合ログです。秘密値を除去して表示・取得します。Config
            と取得時点が異なる場合があります。
          </p>
          <FormGroup label="ログの取得世代（最新 50 件）" fieldId="log-record">
            <FormSelect
              id="log-record"
              value={record}
              onChange={(_, selected) => {
                setCommandId("");
                setRecord(selected);
                setBefore("");
                setAfter("");
                setComparison(null);
              }}
            >
              <FormSelectOption value="" label="最新成功ログ" />
              {revisions.map((r: any) => (
                <FormSelectOption
                  key={r.id}
                  value={r.id}
                  label={`${r.collected_at} / ${r.id.slice(0, 12)}`}
                />
              ))}
            </FormSelect>
          </FormGroup>
          <a
            className="pf-v6-c-button pf-m-secondary"
            href={`/api/v1/${path}&download=true&record_id=${value.record_id}`}
          >
            表示中の収集ログをダウンロード
          </a>
          <details>
            <summary>取得世代のログ比較</summary>
            <p>
              同じ機器の成功ログを比較します。時刻・カウンターも差分に含みます。入力は各
              16 MiB、差分は 4 MiB までです。
              比較先より前の最新成功ログを比較元候補にします。Health の before
              とは別です。 比較先を変更すると候補を選び直します。
            </p>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                if (before && after)
                  setComparison({ before, after, command: commandId });
              }}
            >
              {(
                [
                  ["before", "比較元ログ", before, setBefore],
                  ["after", "比較先ログ", after, setAfter],
                ] as const
              ).map(([id, label, selected, change]) => (
                <FormGroup key={id} label={label} fieldId={`log-${id}`}>
                  <FormSelect
                    id={`log-${id}`}
                    value={selected}
                    onChange={(_, v) => {
                      change(v);
                      if (id === "after") setBefore("");
                      setCommandId("");
                    }}
                  >
                    <FormSelectOption
                      value=""
                      label="取得世代を選択してください"
                    />
                    {revisions.map((r: any) => (
                      <FormSelectOption
                        key={r.id}
                        value={r.id}
                        label={`${r.collected_at} / ${r.id.slice(0, 12)}`}
                      />
                    ))}
                  </FormSelect>
                </FormGroup>
              ))}
              <FormGroup label="比較内容" fieldId="log-command">
                <FormSelect
                  id="log-command"
                  value={commandId}
                  onChange={(_, selected) => {
                    setCommandId(selected);
                  }}
                >
                  <FormSelectOption value="" label="全文" />
                  {(selection?.commands || []).map((id: string) => (
                    <FormSelectOption key={id} value={id} label={id} />
                  ))}
                </FormSelect>
              </FormGroup>
              {selectionError && (
                <Alert isInline variant="danger" title={selectionError} />
              )}
              {selection?.warning && <p>{selection.warning}</p>}
              {!selection && !selectionError && (
                <Spinner size="sm" aria-label="比較候補を確認中" />
              )}
              <p>比較する両世代で成功したコマンドを選択できます。</p>
              <Button
                type="submit"
                isDisabled={!before || !after || !selection || !!selectionError}
              >
                ログを比較
              </Button>
            </form>
          </details>
          <details>
            <summary>同等の CLI</summary>
            {selection?.cli ? (
              <CliCode
                code={
                  selection.cli +
                  (commandId
                    ? " --command-id '" +
                      commandId.replace(/'/g, "'\"'\"'") +
                      "'"
                    : "")
                }
                label="収集ログの同等 CLI"
              />
            ) : !comparison ? (
              <CliCode code={value.cli} label="収集ログの同等 CLI" />
            ) : (
              <p>比較元・比較先の確認後に CLI を表示します。</p>
            )}
          </details>
          {currentComparison &&
            value.diff !== null &&
            value.diff !== undefined && (
              <section aria-label="ログの比較結果">
                <p>
                  比較元：{comparison?.before} ／ 比較先：{comparison?.after} ／{" "}
                  {comparison?.command || "全文"}
                </p>
                <pre
                  style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                >
                  {value.diff || "差分はありません。"}
                </pre>
              </section>
            )}
          {value.truncated && (
            <Alert
              isInline
              variant="info"
              title="先頭 4 MiB を表示しています。全文はダウンロードしてください。"
            />
          )}
          <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
            {value.content}
          </pre>
          <details>
            <summary>表示ソースデータ</summary>
            <p style={{ overflowWrap: "anywhere" }}>{value.source_path}</p>
            <p>Record：{value.record_id}</p>
          </details>
        </>
      )}
    </section>
  );
}
