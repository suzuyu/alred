import { DefinitionPublication } from "./DefinitionPublication";
import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Form,
  FormGroup,
  TextInput,
  Title,
} from "@patternfly/react-core";

type Difference = {
  hostname: string;
  field: string;
  before: unknown;
  after: unknown;
};
type Reference = {
  source: string | null;
  path: string;
  error?: string;
  code?: string;
  current: string;
  confirmation: string;
  sha256: string;
  changes: Difference[];
  added: {
    hostname: string;
    ip: string;
    device_type: string;
    role: string;
    site: string;
    infrastructure: string;
    fabric_ids: string[];
  }[];
  updated: string[];
  classification_changes: {
    hostname: string;
    before: { infrastructure: string; fabric_ids: string[] };
    after: { infrastructure: string; fabric_ids: string[] };
  }[];
  blockers: string[];
  definition_updates: { fabric_id: string; added_members: string[] }[];
  omitted: string[];
  count: number;
  cli?: string;
  other_changes: string[];
};
type Props = {
  projectId: string;
  busy: boolean;
  get: (path: string) => Promise<any>;
  change: (path: string, body: object, revision?: number) => Promise<any>;
  onPlan: (plan: any) => void;
  onPublished?: () => void;
};
export function ReferenceChanges({
  projectId,
  busy,
  get,
  change,
  onPlan,
  onPublished,
}: Props) {
  const [data, setData] = useState<{
    entries: Reference[];
    iam_revision: number;
  } | null>(null);
  const [selected, setSelected] = useState<Reference | null>(null);
  const [error, setError] = useState("");
  const [tick, setTick] = useState(0);
  const [loading, setLoading] = useState(false);
  const [reason, setReason] = useState("");
  const [password, setPassword] = useState("");
  const [page, setPage] = useState(0);
  useEffect(() => {
    let live = true;
    setData(null);
    setSelected(null);
    setPassword("");
    setReason("");
    setError("");
    setLoading(true);
    get(`projects/${encodeURIComponent(projectId)}/reference-changes`)
      .then((result) => {
        if (live) setData(result);
      })
      .catch((e) => {
        if (live) setError(e.message);
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [projectId, tick]);
  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!selected || !data) return;
    setError("");
    try {
      const plan = await change(
        `projects/${encodeURIComponent(projectId)}/reference-plan`,
        {
          source: selected.source,
          confirmation: selected.confirmation,
          revision: data.iam_revision,
          reason,
          current_password: password,
        },
        data.iam_revision,
      );
      setSelected(null);
      setReason("");
      onPlan(plan);
    } catch (e) {
      setError((e as Error).message);
      setSelected(null);
    } finally {
      setPassword("");
    }
  };
  return (
    <section aria-label="ローカル台帳の変更確認">
      <Title headingLevel="h2">ローカル hosts.yaml・定義の変更</Title>
      <p>
        サーバー上の変更ファイルから追加・更新を確認できます。再アップロードは不要です。省略された機器は維持します。既存機器の所属変更・削除は下の通常の台帳取込で確認してください。
      </p>
      <Button
        variant="secondary"
        isDisabled={busy || loading}
        onClick={() => setTick((t) => t + 1)}
      >
        ローカル変更を再確認
      </Button>
      {loading && <p role="status">ローカル台帳を確認中…</p>}
      {error && <Alert isInline variant="danger" title={error} />}
      {data && !data.entries.length && (
        <p>未反映のローカル変更はありません。</p>
      )}
      {data && data.entries.length > 0 && (
        <div className="account-table-scroll">
          <table className="account-table" aria-label="変更された参照ファイル">
            <thead>
              <tr>
                <th>参照ファイル</th>
                <th>状態</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {data.entries.map((entry) => (
                <tr key={entry.path}>
                  <th scope="row" style={{ overflowWrap: "anywhere" }}>
                    {entry.path}
                  </th>
                  <td>
                    {entry.error
                      ? `取込不可: ${entry.error}`
                      : `追加 ${entry.added.length} 台 / 更新 ${entry.updated.length} 台 / 所属変更 ${entry.classification_changes.length} 台 / 省略 ${entry.omitted.length} 台${entry.blockers.length ? "（要確認・取込保留）" : ""}`}
                  </td>
                  <td>
                    {!entry.error && entry.source && (
                      <Button
                        variant="link"
                        isDisabled={busy}
                        onClick={() => {
                          setSelected(entry);
                          setPage(0);
                          setError("");
                          setPassword("");
                          setReason("");
                        }}
                      >
                        差分を確認
                      </Button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {selected?.source === "definitions" && <DefinitionPublication key={projectId} project={projectId} get={get} change={change} open onPublished={() => {setTick(t=>t+1); onPublished?.();}} />}
      {selected && selected.source !== "definitions" && (
        <>
          <Title headingLevel="h3">ローカル台帳の取込確認</Title>
          <p style={{ overflowWrap: "anywhere" }}>
            {selected.path} / 基準公開版: {selected.current}
          </p>
          <p>
            入力 {selected.count} 台 / 追加 {selected.added.length} 台 / 更新{" "}
            {selected.updated.length} 台 / 属性差分 {selected.changes.length} 件
          </p>
          {selected.blockers.length > 0 && (
            <Alert
              isInline
              variant="warning"
              title="分類・対象範囲の確認が必要です。取込案の作成を保留しています。"
            >
              <ul>
                {selected.blockers.map((message) => (
                  <li key={message}>{message}</li>
                ))}
              </ul>
            </Alert>
          )}
          {selected.added.length > 0 && (
            <ChangeRows
              key={selected.confirmation + "added"}
              label="追加する機器と分類先"
              columns={[
                "Hostname",
                "管理 IP",
                "OS",
                "Role",
                "Site",
                "基盤",
                "Fabric",
              ]}
              rows={selected.added.map((r) => [
                r.hostname,
                r.ip,
                r.device_type,
                r.role,
                r.site || "未分類",
                r.infrastructure || "未分類",
                r.fabric_ids.join(", ") || "未分類",
              ])}
            />
          )}
          {selected.definition_updates.length > 0 && (
            <Alert
              isInline
              variant="info"
              title="Fabric の members 定義も更新します。既存の所属機器は維持します。"
            >
              <ul>
                {selected.definition_updates.map((change) => (
                  <li key={change.fabric_id}>
                    {change.fabric_id}: 新規 {change.added_members.length} 台を
                    members
                    に追加します。対象は上の「追加する機器と分類先」で確認してください。
                  </li>
                ))}
              </ul>
            </Alert>
          )}
          {selected.classification_changes.length > 0 && (
            <ChangeRows
              key={selected.confirmation + "membership"}
              label="既存機器の所属変更（保留）"
              columns={[
                "Hostname",
                "基盤（公開済み）",
                "基盤（取込後）",
                "Fabric（公開済み）",
                "Fabric（取込後）",
              ]}
              rows={selected.classification_changes.map((r) => [
                r.hostname,
                r.before.infrastructure || "未分類",
                r.after.infrastructure || "未分類",
                r.before.fabric_ids.join(", ") || "未所属",
                r.after.fabric_ids.join(", ") || "未所属",
              ])}
            />
          )}
          {!selected.changes.length &&
            !selected.added.length &&
            !selected.blockers.length && (
              <Alert
                isInline
                variant="info"
                title="機器属性の変更はありません。公開すると参照コピーの書式を正規化します。"
              />
            )}
          {selected.omitted.length > 0 && (
            <Alert
              isInline
              variant="warning"
              title={`入力から省略された ${selected.omitted.length} 台は削除せず維持します。`}
            >
              <details>
                <summary>維持する機器</summary>
                <pre
                  style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                >
                  {selected.omitted.join("\n")}
                </pre>
              </details>
            </Alert>
          )}
          {selected.other_changes.length > 0 && (
            <Alert
              isInline
              variant="warning"
              title="他の参照ファイルにも手編集があります。変更を整理して再確認するまで取込案は作成できません。"
            >
              <ul>
                {selected.other_changes.map((path) => (
                  <li key={path}>{path}</li>
                ))}
              </ul>
            </Alert>
          )}
          {selected.changes.length > 0 && (
            <>
              <Title headingLevel="h3">既存機器の属性変更</Title>
              <div className="account-table-scroll" tabIndex={0}>
                <table
                  className="account-table"
                  style={{ minWidth: "40rem" }}
                  aria-label="ローカル台帳の属性差分"
                >
                  <thead>
                    <tr>
                      <th>Hostname</th>
                      <th>属性</th>
                      <th>公開済み</th>
                      <th>取込後</th>
                    </tr>
                  </thead>
                  <tbody>
                    {selected.changes
                      .slice(page * 50, (page + 1) * 50)
                      .map((diff, i) => (
                        <tr key={i}>
                          <th scope="row">{diff.hostname}</th>
                          <td>{diff.field}</td>
                          <td>
                            {diff.before == null
                              ? "未設定"
                              : String(diff.before)}
                          </td>
                          <td>
                            {diff.after == null ? "未設定" : String(diff.after)}
                          </td>
                        </tr>
                      ))}
                  </tbody>
                </table>
              </div>
              <Button
                variant="secondary"
                isDisabled={!page}
                onClick={() => setPage((p) => p - 1)}
              >
                前の差分
              </Button>
              <span>
                {" "}
                {page * 50 + 1}〜
                {Math.min((page + 1) * 50, selected.changes.length)} 件{" "}
              </span>
              <Button
                variant="secondary"
                isDisabled={(page + 1) * 50 >= selected.changes.length}
                onClick={() => setPage((p) => p + 1)}
              >
                次の差分
              </Button>
            </>
          )}
          <Form onSubmit={submit}>
            <FormGroup label="取込理由" fieldId="reference-reason" isRequired>
              <TextInput
                id="reference-reason"
                value={reason}
                onChange={(_, value) => setReason(value)}
                maxLength={512}
                isRequired
              />
            </FormGroup>
            <FormGroup
              label="自分の現在のパスワード"
              fieldId="reference-password"
              isRequired
            >
              <TextInput
                id="reference-password"
                type="password"
                value={password}
                onChange={(_, value) => setPassword(value)}
                autoComplete="current-password"
                isRequired
              />
            </FormGroup>
            <Button
              type="submit"
              isDisabled={
                busy ||
                !reason.trim() ||
                !password ||
                selected.other_changes.length > 0 ||
                selected.blockers.length > 0
              }
            >
              再認証して取込案を作成
            </Button>
            <details>
              <summary>同等の CLI</summary>
              <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
                {selected.cli}
              </pre>
            </details>
            <Button
              variant="link"
              isDisabled={busy}
              onClick={() => {
                setSelected(null);
                setPassword("");
              }}
            >
              取込確認を閉じる
            </Button>
          </Form>
        </>
      )}
    </section>
  );
}

function ChangeRows({
  label,
  columns,
  rows,
}: {
  label: string;
  columns: string[];
  rows: string[][];
}) {
  const [page, setPage] = useState(0);
  return (
    <section aria-label={label}>
      <Title headingLevel="h3">{label}</Title>
      <div className="account-table-scroll" tabIndex={0}>
        <table
          className="account-table"
          style={{ minWidth: "40rem" }}
          aria-label={label}
        >
          <thead>
            <tr>
              {columns.map((c) => (
                <th key={c}>{c}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.slice(page * 50, (page + 1) * 50).map((row) => (
              <tr key={row[0]}>
                {row.map((value, i) =>
                  i ? (
                    <td key={i}>{value}</td>
                  ) : (
                    <th key={i} scope="row">
                      {value}
                    </th>
                  ),
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length > 50 && (
        <>
          <Button
            variant="secondary"
            isDisabled={!page}
            onClick={() => setPage(page - 1)}
          >
            前の 50 件
          </Button>
          <span>
            {" "}
            {page * 50 + 1}〜{Math.min(rows.length, (page + 1) * 50)} /{" "}
            {rows.length} 台{" "}
          </span>
          <Button
            variant="secondary"
            isDisabled={(page + 1) * 50 >= rows.length}
            onClick={() => setPage(page + 1)}
          >
            次の 50 件
          </Button>
        </>
      )}
    </section>
  );
}

export function ProjectChangeNotice({
  projectId,
  get,
  open,
}: {
  projectId: string;
  get: Props["get"];
  open: () => void;
}) {
  const [info, setInfo] = useState<any>(null);
  const [error, setError] = useState("");
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let live = true;
    setInfo(null);
    setError("");
    if (projectId)
      get(`projects/${encodeURIComponent(projectId)}/inventory`)
        .then((result) => {
          if (live) setInfo(result);
        })
        .catch((e) => {
          if (live) setError(e.message);
        });
    return () => {
      live = false;
    };
  }, [projectId, tick]);
  if (!projectId) return null;
  return (
    <>
      <Button variant="secondary" onClick={() => setTick((t) => t + 1)}>
        Project の状態を再確認
      </Button>
      {error && <Alert isInline variant="warning" title={error} />}
      {info?.can_manage && info.drift?.length > 0 && (
        <Alert
          isInline
          variant="warning"
          title={`選択 Project に未反映のローカル変更が ${info.drift.length} ファイルあります。`}
        >
          <p>
            表示中の機器情報は公開済み台帳です。ローカル変更は自動反映していません。
          </p>
          <Button variant="link" onClick={open}>
            ローカル変更の差分を確認
          </Button>
        </Alert>
      )}
    </>
  );
}
