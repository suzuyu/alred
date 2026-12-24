import {useVerdicts,Verdict} from "./InspectionVerdicts";
import {
  hasPublishedResult,
  jobTitle,
  resultKinds,
  restoredDataLabel,
} from "./jobKinds";
import { JobConsole } from "./JobConsole";
import { downloadFile } from "./download";
import { OfflineResult, TemporaryData } from "./OfflineAnalysis";
import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Title,
  FormSelect,
  FormSelectOption,
  TextInput,
} from "@patternfly/react-core";
const labels: Record<string, string> = {
  queued: "待機中",
  running: "実行中",
  cancel_requested: "停止要求済み",
  succeeded: "成功",
  failed: "失敗",
  cancelled: "取消済み",
  unknown: "要確認",
};
export function Jobs({
  focus,
  projectId,
  request,
  temporaryOnly,
  onTemporaryOnlyChange,
}: {
  focus?: {id:string};
  projectId: string;
  temporaryOnly: boolean;
  onTemporaryOnlyChange: (value: boolean) => void;
  request: (path: string, body?: object) => Promise<any>;
}) {
  const [data, setData] = useState<any>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [reason, setReason] = useState(""),
    [selected, setSelected] = useState<any>(null);
  const index=useVerdicts(data?.items||[],projectId,"",request);
  const generation = useRef(0);
  const load = async (before?: number, quiet = false) => {
    const ticket = generation.current;
    setBusy(true);
    setError("");
    if (!quiet) setSelected(null);
    try {
      const value = await request(
        "jobs?" +
          new URLSearchParams({
            ...(temporaryOnly
              ? { temporary_only: "true" }
              : projectId
                ? { project_id: projectId }
                : {}),
            ...(before ? { before: String(before) } : {}),
          }),
      );
      if (ticket === generation.current) {
        setData(value);
        if (quiet)
          setSelected((old: any) =>
            old
              ? value.items.find((row: any) => row.id === old.id) || old
              : null,
          );
      }
    } catch (e) {
      if (ticket === generation.current) {
        setData(null);
        setSelected(null);
        setError((e as Error).message);
      }
    } finally {
      if (ticket === generation.current) setBusy(false);
    }
  };
  useEffect(() => {
    generation.current += 1;
    setData(null);
    setSelected(null);
    setReason("");
    void load();
    return () => {
      generation.current += 1;
    };
  }, [projectId, temporaryOnly]);
  useEffect(() => {
    if (
      busy ||
      !data?.items.some((row: any) =>
        ["queued", "running", "cancel_requested"].includes(row.state),
      )
    )
      return;
    const timer = window.setTimeout(() => void load(undefined, true), 2000);
    return () => window.clearTimeout(timer);
  }, [data, busy, projectId, temporaryOnly]);
  useEffect(() => {
    // Revalidate completed Project results as well as temporary-data expiry.
    if (!selected || selected.data_expired) return;
    let active = true,
      timer: number;
    const ident = selected.id;
    const poll = async () => {
      try {
        const value = await request(`jobs/${ident}`);
        if (!active) return;
        setSelected((old: any) => (old?.id === ident ? value : old));
        setData((old: any) =>
          old
            ? {
                ...old,
                items: old.items.map((row: any) =>
                  row.id === ident ? value : row,
                ),
              }
            : old,
        );
      } catch (e) {
        if (!active) return;
        setSelected(null);
        setError((e as Error).message);
        setData((old: any) =>
          old
            ? {
                ...old,
                items: old.items.filter((row: any) => row.id !== ident),
              }
            : old,
        );
        return;
      }
      if (active) timer = window.setTimeout(poll, 2000);
    };
    timer = window.setTimeout(poll, 2000);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [
    selected?.id,
    selected?.temporary,
    selected?.data_expired,
    projectId,
    temporaryOnly,
  ]);
  const detail = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!focus) return;
    let active = true;
    setReason("");
    void request("jobs/" + focus.id).then(row => {
      if (!active || (row.project_id && row.project_id !== projectId)) return;
      setSelected(row);
      requestAnimationFrame(() => detail.current?.focus());
    }).catch(e => {if(active) setError(e.message)});
    return () => { active=false };
  }, [focus]);
  async function act(row: any, download = false) {
    const ticket = generation.current;
    setBusy(true);
    setError("");
    try {
      if (download) {
        await downloadFile(request, `jobs/${row.id}/download`);
        return;
      }
      const value = await request(
        `jobs/${row.id}/${download ? "download" : "cancel"}`,
        download ? undefined : { reason },
      );
      if (ticket !== generation.current) return;
      if (download) {
        const url = URL.createObjectURL(
          new Blob(
            [
              Uint8Array.from(atob(value.content_base64), (c) =>
                c.charCodeAt(0),
              ),
            ],
            { type: "application/zip" },
          ),
        );
        const link = document.createElement("a");
        link.href = url;
        link.download = value.filename;
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      } else {
        setReason("");
        await load();
      }
    } catch (e) {
      if (ticket === generation.current) {
        setData(null);
        setSelected(null);
        setError((e as Error).message);
      }
    } finally {
      if (ticket === generation.current) setBusy(false);
    }
  }
  return (
    <Card>
      <CardBody>
        <Title headingLevel="h1">実行履歴</Title>
        <FormSelect
          aria-label="履歴の表示範囲"
          value={temporaryOnly ? "temporary" : "project"}
          onChange={(_, v) => onTemporaryOnlyChange(v === "temporary")}
        >
          <FormSelectOption
            value="project"
            label={projectId ? "選択 Project" : "閲覧可能な実行履歴"}
          />
          <FormSelectOption value="temporary" label="自分の一時解析" />
        </FormSelect>
        <p>
          選択範囲の job
          を表示します。ブラウザーを閉じても実行は続きます。「要確認」は結果を確定できない状態で、自動再実行しません。
        </p>
        <Button
          variant="secondary"
          isDisabled={busy}
          onClick={() => void load()}
        >
          実行状態を更新
        </Button>
        {error && <Alert isInline variant="danger" title={error} />}
        {data && (
          <>
            <div className="account-table-scroll">
              <table
                className="account-table"
                aria-label="実行ジョブ"
                style={{ whiteSpace: "nowrap" }}
              >
                <thead>
                  <tr>
                    <th>Job ID</th>
                    <th>処理</th>
                    <th>対象</th>
                    <th>状態</th>
                    <th>受付日時</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((row: any) => (
                    <tr key={row.id}>
                      <td>
                        <code>{row.id}</code>
                      </td>
                      <td>{jobTitle(row)}</td>
                      <td>{row.target_count} 台</td>
                      <td>
                        {labels[row.state]}
                        {row.kind==="health-snapshot"&&row.purpose==="inspection"&&row.input_source==="device"&&row.result?.assessment&&!row.result.purge&&<div><Verdict row={row} index={index}/></div>}
                        {row.temporary && "（一時解析）"}
                        {row.data_expired && "（期限切れ／削除済み）"}
                        {restoredDataLabel(row) &&
                          `（${restoredDataLabel(row)}）`}
                        {row.result?.purge &&
                          (row.result.purge.status === "deleted"
                            ? "（成果物整理済み）"
                            : "（成果物整理保留）")}
                      </td>
                      <td>{row.created_at}</td>
                      <td>
                        <Button
                          variant="link"
                          isDisabled={busy}
                          onClick={() => {
                            setSelected(row);
                            setReason("");
                          }}
                        >
                          詳細
                        </Button>
                        {hasPublishedResult(row) &&
                          row.restored_data_state !== "partial" &&
                          row.restored_archive_available !== false && (
                            <Button
                              variant="link"
                              isDisabled={busy}
                              onClick={() => void act(row, true)}
                            >
                              成果物をダウンロード
                            </Button>
                          )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {data.items.length === 0 && <p>表示できる job はありません。</p>}
            {data.next_before && (
              <Button
                isDisabled={busy}
                onClick={() => void load(data.next_before)}
              >
                次の履歴
              </Button>
            )}
          </>
        )}
        {selected && (
          <section ref={detail} tabIndex={-1} aria-label="job 詳細">
            <Title headingLevel="h2" style={{ overflowWrap: "anywhere" }}>
              Job {selected.id}
            </Title>
            <p>
              状態: {labels[selected.state]} / 公開台帳版:{" "}
              {selected.inventory_revision || "Project 未使用"}
            </p>
            {selected.error && (
              <Alert isInline variant="warning" title={selected.error} />
            )}
            {restoredDataLabel(selected) && (
              <Alert
                isInline
                variant="info"
                title={restoredDataLabel(selected)}
              >
                元の実行状態を保持しています。未収録データの自動補完や、この job
                の再実行は行いません。
              </Alert>
            )}
            <p>最終更新: {selected.updated_at}</p>
            {selected.input_source === "device" &&
              !selected.restored_data_state && (
                <JobConsole
                  key={selected.id}
                  ident={selected.id}
                  request={request}
                />
              )}
            <TemporaryData
              job={selected}
              request={request}
              onDeleted={() => {
                setSelected({ ...selected, data_expired: true, result: null });
                void load(undefined, true);
              }}
            />
            {selected.result && (
              <p>
                成果物 SHA-256:{" "}
                <code style={{ overflowWrap: "anywhere" }}>
                  {selected.result.sha256}
                </code>
              </p>
            )}
            {hasPublishedResult(selected) && resultKinds.has(selected.kind) && (
              <OfflineResult ident={selected.id} job={selected} request={request} />
            )}
            {["queued", "running", "cancel_requested"].includes(
              selected.state,
            ) && (
              <>
                <label htmlFor="job-cancel-reason">取消・停止の理由</label>
                <TextInput
                  id="job-cancel-reason"
                  value={reason}
                  onChange={(_, v) => setReason(v)}
                  maxLength={500}
                />
                <Button
                  variant="danger"
                  isDisabled={
                    busy ||
                    !reason.trim() ||
                    selected.state === "cancel_requested"
                  }
                  onClick={() => void act(selected)}
                >
                  {selected.state === "queued"
                    ? "待機 job を取消"
                    : "停止を要求"}
                </Button>
                <p>
                  停止要求は送信済み処理の取り消しを保証しません。状態を更新して結果を確認してください。
                </p>
              </>
            )}
          </section>
        )}
      </CardBody>
    </Card>
  );
}
