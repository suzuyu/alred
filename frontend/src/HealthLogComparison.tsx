import { LogComparison } from "./LogComparison";
import React, { useState } from "react";
import {
  Alert,
  Button,
  FormGroup,
  FormSelect,
  FormSelectOption,
  Title,
} from "@patternfly/react-core";
import { CliCode } from "./OfflineAnalysis";
export function HealthLogComparison({
  ident,
  value,
  request,
}: {
  ident: string;
  value: any;
  request: (path: string) => Promise<any>;
}) {
  const [selection, setSelection] = useState<any>(null),
    [host, setHost] = useState(""),
    [command, setCommand] = useState(""),
    [result, setResult] = useState<any>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const item = selection?.items.find((r: any) => r.hostname === host);
  async function load() {
    setBusy(true);
    setError("");
    setResult(null);
    try {
      const v = await request(
        `${value.resource_base || `jobs/${ident}`}/log-comparison${value.comparison_fabric ? "?fabric_id=" + encodeURIComponent(value.comparison_fabric) : ""}`,
      );
      setSelection(v);
      setHost(
        v.items.find((r: any) => r.available)?.hostname ||
          v.items[0]?.hostname ||
          "",
      );
      setCommand("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function compare(offset = 0) {
    setBusy(true);
    setError("");
    setResult(null);
    try {
      const query = new URLSearchParams({
        scope_id: selection.scope || selection.project,
        before: item.selection.before.id,
        after: item.selection.after.id,
        comparison_offset: String(offset),
      });
      if (command) query.set("command_id", command);
      setResult(
        await request(
          `projects/${selection.project}/devices/${encodeURIComponent(host)}/log?${query}`,
        ),
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section aria-label="固定 before とのログ比較">
      <Title headingLevel="h3">before／after の統合ログ比較</Title>
      <p>
        この after で使用した before
        と比較します。最新ログへの差し替えは行いません。共通 catalog
        に両世代の成功ログが必要です。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      <Button variant="secondary" isDisabled={busy} onClick={() => void load()}>
        固定した before／after を確認
      </Button>
      {selection && (
        <>
          <FormGroup label="比較する機器" fieldId="health-log-host">
            <FormSelect
              id="health-log-host"
              isDisabled={busy}
              value={host}
              onChange={(_, v) => {
                setHost(v);
                setCommand("");
                setResult(null);
              }}
            >
              {selection.items.map((r: any) => (
                <FormSelectOption
                  key={r.hostname}
                  value={r.hostname}
                  label={r.hostname}
                />
              ))}
            </FormSelect>
          </FormGroup>
          {!item?.available ? (
            <Alert
              isInline
              variant="warning"
              title={item?.message || "比較できる機器がありません。"}
            />
          ) : (
            <>
              <p>
                before：{item.selection.before.collected_at} / after：
                {item.selection.after.collected_at}
              </p>
              <FormGroup label="ログの比較内容" fieldId="health-log-command">
                <FormSelect
                  id="health-log-command"
                  value={command}
                  isDisabled={busy}
                  onChange={(_, v) => {
                    setCommand(v);
                    setResult(null);
                  }}
                >
                  <FormSelectOption value="" label="全文" />
                  {item.selection.commands.map((id: string) => (
                    <FormSelectOption key={id} value={id} label={id} />
                  ))}
                </FormSelect>
              </FormGroup>
              {item.selection.warning && <p>{item.selection.warning}</p>}
              <Button isDisabled={busy} onClick={() => void compare()}>
                固定ログを比較
              </Button>
              <details>
                <summary>同等の CLI</summary>
                <CliCode
                  label="固定ログ比較の同等 CLI"
                  code={
                    result?.cli ||
                    item.selection.cli +
                      (command
                        ? " --command-id '" +
                          command.replaceAll("'", "'\\''") +
                          "'"
                        : "")
                  }
                />
              </details>
            </>
          )}
        </>
      )}
      {result && (
        <>
          <p>
            差分表示は秘密値を除去しています。時刻・カウンターも差分に含みます。
          </p>
          <LogComparison
            value={result.comparison}
            onPage={(offset) => void compare(offset)}
          />
          <details>
            <summary>統合差分</summary>
            <pre className="health-raw-text" aria-label="before after ログ差分">
              {result.diff || "差分はありません。"}
            </pre>
          </details>
        </>
      )}
    </section>
  );
}
