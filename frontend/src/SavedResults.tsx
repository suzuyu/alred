import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Title,
  TextInput,
  FormSelect,
  FormSelectOption,
  FormGroup,
} from "@patternfly/react-core";
import { HealthResult } from "./HealthResult";
import { CLIResultImport } from "./CLIResultImport";

type Request = (path: string) => Promise<any>;
export function SavedResults({
  project,
  scope,
  latest,
  request,
  change,
}: {
  project: string;
  scope: string;
  latest: boolean;
  request: Request;
  change: (path: string, body: any) => Promise<any>;
}) {
  const emptyFilters = {
    query: "",
    profile: "",
    state: "",
    input_source: "",
    since: "",
    until: "",
  };
  const [filters, setFilters] = useState(emptyFilters);
  const [applied, setApplied] = useState(emptyFilters);
  const [items, setItems] = useState<any[]>([]);
  const [next, setNext] = useState<number | null>(null);
  const [selected, setSelected] = useState<any>(null);
  const [value, setValue] = useState<any>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  function localTime(value: string) {
    return new Date(value).toLocaleString();
  }
  const base = `projects/${encodeURIComponent(project)}/saved-results`;
  const filterQuery = latest ? "" : new URLSearchParams(applied).toString();
  function scoped(path: string) {
    return request(
      path +
        (path.includes("?") ? "&" : "?") +
        `scope_id=${encodeURIComponent(scope || project)}`,
    ).catch((e) => {
      if ([401, 403, 404].includes(e.status)) {
        setValue(null);
        setItems([]);
        setError(e.message);
      }
      throw e;
    });
  }
  useEffect(() => {
    let active = true;
    setItems([]);
    setNext(null);
    setSelected(null);
    setValue(null);
    setError("");
    if (!project) return;
    setBusy(true);
    async function load() {
      let cursor: number | null = null;
      let collected: any[] = [];
      do {
        const result = await scoped(
          base + `?${filterQuery}` + (cursor ? `&before=${cursor}` : ""),
        );
        if (!active) return;
        collected = [...collected, ...result.items];
        cursor = result.next_before;
        if (!latest || collected.some((item) => item.available)) break;
      } while (cursor);
      if (active) {
        setItems(collected);
        setNext(cursor);
        if (latest)
          setSelected(collected.find((item) => item.available) || null);
      }
    }
    load()
      .catch((e) => {
        if (active) setError(e.message);
      })
      .finally(() => {
        if (active) setBusy(false);
      });
    return () => {
      active = false;
    };
  }, [project, scope, latest, refresh, filterQuery]);
  useEffect(() => {
    let active = true;
    setValue(null);
    setError("");
    if (!selected) return;
    setBusy(true);
    scoped(`${base}/${selected.id}/artifacts`)
      .then((result) => {
        if (active)
          setValue({ ...result, resource_base: `${base}/${selected.id}` });
      })
      .catch((e) => {
        if (active) setError(e.message);
      })
      .finally(() => {
        if (active) setBusy(false);
      });
    return () => {
      active = false;
    };
  }, [selected]);
  return (
    <section aria-label={latest ? "最新収集データ" : "収集結果"}>
      <Title headingLevel="h1">{latest ? "最新収集データ" : "収集結果"}</Title>
      <p>
        選択範囲全体の閲覧権限がある保存済み結果を表示します。機器へ接続しません。
      </p>
      <p>
        Web で実行した正常性確認と、取り込んだ CLI Health
        の結果が対象です。通常収集の一覧は今後追加します。最新
        Config・収集ログは機器一覧でも確認できます。
      </p>
      {!latest && project && !selected && (
        <CLIResultImport
          project={project}
          scope={scope}
          request={request}
          change={change}
          open={setSelected}
        />
      )}
      <Button
        variant="secondary"
        isDisabled={busy}
        onClick={() => setRefresh((n) => n + 1)}
      >
        最新の参照を更新
      </Button>
      {!latest && !selected && (
        <form
          className="account-toolbar"
          onSubmit={(e) => {
            e.preventDefault();
            if (
              filters.since &&
              filters.until &&
              filters.since > filters.until
            ) {
              setError("開始日は終了日以前にしてください。");
              return;
            }
            function boundary(value: string, nextDay: boolean) {
              if (!value) return "";
              const date = new Date(value + "T00:00:00");
              if (nextDay) date.setDate(date.getDate() + 1);
              return date.toISOString();
            }
            setApplied({
              ...filters,
              since: boundary(filters.since, false),
              until: boundary(filters.until, true),
            });
            setRefresh((n) => n + 1);
          }}
        >
          <p>実行開始日の範囲（{timezone}・両端の日を含む）</p>
          <FormGroup label="開始日" fieldId="saved-since">
            <TextInput
              type="date"
              id="saved-since"
              value={filters.since}
              onChange={(_, since) => setFilters({ ...filters, since })}
            />
          </FormGroup>
          <FormGroup label="終了日" fieldId="saved-until">
            <TextInput
              type="date"
              id="saved-until"
              value={filters.until}
              onChange={(_, until) => setFilters({ ...filters, until })}
            />
          </FormGroup>
          <FormGroup
            label="機器名・取得時 IP（部分一致）"
            fieldId="saved-query"
          >
            <TextInput
              id="saved-query"
              value={filters.query}
              onChange={(_, query) => setFilters({ ...filters, query })}
            />
          </FormGroup>
          <FormGroup label="Profile（完全一致）" fieldId="saved-profile">
            <TextInput
              id="saved-profile"
              value={filters.profile}
              onChange={(_, profile) => setFilters({ ...filters, profile })}
            />
          </FormGroup>
          <FormGroup label="実行状態" fieldId="saved-state">
            <FormSelect
              id="saved-state"
              value={filters.state}
              onChange={(_, state) => setFilters({ ...filters, state })}
            >
              {[
                ["", "すべて"],
                ["succeeded", "成功"],
                ["failed", "失敗"],
                ["running", "実行中"],
                ["queued", "待機"],
                ["cancelled", "取消済み"],
                ["unknown", "要確認"],
              ].map(([value, label]) => (
                <FormSelectOption key={value} value={value} label={label} />
              ))}
            </FormSelect>
          </FormGroup>
          <FormGroup label="取得方法" fieldId="saved-input-source">
            <FormSelect
              id="saved-input-source"
              value={filters.input_source}
              onChange={(_, input_source) =>
                setFilters({ ...filters, input_source })
              }
            >
              {[
                ["", "すべて"],
                ["device", "機器から収集"],
                ["upload", "外部ログ"],
                ["cli", "CLI 機器収集（取込）"],
              ].map(([value, label]) => (
                <FormSelectOption key={value} value={value} label={label} />
              ))}
            </FormSelect>
          </FormGroup>
          <Button type="submit" isDisabled={busy}>
            絞り込み
          </Button>
        </form>
      )}
      {error && <Alert isInline variant="danger" title={error} />}
      {busy && <p role="status">保存済みの結果を確認しています…</p>}
      {!project && <p>Project を選択してください。</p>}
      {latest &&
        selected &&
        items
          .slice(
            0,
            items.findIndex((item) => item.id === selected.id),
          )
          .some((item) => !item.available) && (
          <Alert
            isInline
            variant="warning"
            title="表示中の成功結果より新しい未完了・失敗の実行があります。収集結果の一覧で確認してください。"
          />
        )}
      {selected ? (
        <>
          {!latest && (
            <Button variant="link" onClick={() => setSelected(null)}>
              収集結果の一覧に戻る
            </Button>
          )}
          <p>
            固定した結果: <code>{selected.id}</code> ／ {selected.purpose} ／
            更新日時 {localTime(selected.completed_at)}（{timezone}）
          </p>
          {value && (
            <HealthResult
              key={selected.id}
              ident={selected.id}
              value={value}
              request={scoped}
            />
          )}
        </>
      ) : (
        !busy && (
          <>
            {latest ? (
              <p>表示できる成功済みの正常性確認結果がありません。</p>
            ) : (
              <div className="account-table-scroll">
                <table className="account-table" aria-label="保存済み収集結果">
                  <thead>
                    <tr>
                      <th>実行開始日時（{timezone}）</th>
                      <th>更新日時</th>
                      <th>目的</th>
                      <th>実行元</th>
                      <th>対象機器</th>
                      <th>Profile</th>
                      <th>実行状態</th>
                      <th>判定</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((item) => (
                      <tr key={item.id}>
                        <td>{localTime(item.created_at)}</td>
                        <td>{localTime(item.completed_at)}</td>
                        <td>{item.purpose}</td>
                        <td>
                          {item.input_source === "cli" ? "CLI" : "Web"}
                          {item.imported_at && (
                            <small>取込: {localTime(item.imported_at)}</small>
                          )}
                        </td>
                        <td>
                          {item.target_count} 台
                          <details>
                            <summary>機器名</summary>
                            {item.hosts?.join("、")}
                          </details>
                        </td>
                        <td>{item.profiles.join("、")}</td>
                        <td>{item.state}</td>
                        <td>{item.assessment || "未評価"}</td>
                        <td>
                          <Button
                            variant="link"
                            isDisabled={!item.available}
                            onClick={() => setSelected(item)}
                          >
                            詳細
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {items.length === 0 && <p>この範囲の収集結果はありません。</p>}
              </div>
            )}
            {!latest && next && (
              <Button
                isDisabled={busy}
                onClick={async () => {
                  setBusy(true);
                  try {
                    const result = await scoped(
                      `${base}?${filterQuery}&before=${next}`,
                    );
                    setItems((old) => [...old, ...result.items]);
                    setNext(result.next_before);
                  } catch (e: any) {
                    setError(e.message);
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                続きを表示
              </Button>
            )}
          </>
        )
      )}
    </section>
  );
}
