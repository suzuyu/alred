import { useVerdicts, Verdict } from "./InspectionVerdicts";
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
import { RuleList } from "./CheckRuleControls";
import { ExceptionTargets } from "./ExceptionTargets";
import {
  CheckExceptionPreview,
  type Additional,
} from "./CheckExceptionPreview";
import { HealthResult } from "./HealthResult";
import { CLIResultImport } from "./CLIResultImport";

type Request = (path: string) => Promise<any>;
export function RuleManagement({
  project,
  request,
  change,
  create,
}: {
  project: string;
  request: Request;
  change: (path: string, body: object) => Promise<any>;
  create?: () => void;
}) {
  const [creating, setCreating] = useState(false);
  const [profile, setProfile] = useState("");
  const [targets, setTargets] = useState<Additional[]>([]);
  const [rule, setRule] = useState<any>(null);
  const [revision, refresh] = useState(0);
  const root = `projects/${encodeURIComponent(project)}`;
  const original = rule?.policy.targets[0];
  return (
    <>
      {create && <Title headingLevel="h1">チェックルールの管理</Title>}
      {!project ? (
        <p>ヘッダーで Project を選択してください。</p>
      ) : (
        <>
          <p>
            選択中の Project
            全体のルールを表示します。ヘッダーの基盤・機器範囲では絞り込みません。
          </p>
          <Button onClick={() => setCreating(true)}>
            Project の機器から新規作成
          </Button>
          {profile && <p>新規作成の Profile　{profile}</p>}
          {creating && (
            <ExceptionTargets
              key={profile}
              project={project}
              post={change}
              profile={profile}
              original={[]}
              cancel={() => setCreating(false)}
              apply={(v) => {
                setTargets(v);
                setCreating(false);
              }}
            />
          )}
          {targets.length > 0 && (
            <CheckExceptionPreview
              initialTargets={targets}
              scope={project}
              base={targets[0].path.split("/artifacts/")[0]}
              artifact={targets[0].path.split("/").at(-3)!}
              generation={targets[0].generation}
              created={targets[0].created}
              origins={[]}
              get={request}
              post={change}
              close={() => {
                setTargets([]);
                refresh((v) => v + 1);
              }}
            />
          )}
          {create && (
            <Button variant="secondary" onClick={create}>
              収集結果から新規作成
            </Button>
          )}
          <RuleList
            profile={profile}
            selectProfile={(p) => {
              setProfile(p);
              setCreating(false);
            }}
            key={revision}
            root={root + "/check-exceptions"}
            get={request}
            post={change}
            edit={setRule}
          />
          {rule && (
            <CheckExceptionPreview
              rule={rule}
              scope={project}
              base={
                root + "/saved-results/" + encodeURIComponent(original.source)
              }
              generation={original.generation}
              artifact={original.artifact}
              origins={[]}
              created={original.created}
              post={change}
              get={(path) =>
                request(
                  path +
                    (path.includes("?") ? "&" : "?") +
                    "scope_id=" +
                    encodeURIComponent(project),
                )
              }
              changed={() => refresh((v) => v + 1)}
              close={() => setRule(null)}
            />
          )}
        </>
      )}
    </>
  );
}

export function SavedResults({
  project,
  scope,
  latest,
  request,
  change,
  exceptions = false,
  openRules,
}: {
  exceptions?: boolean;
  openRules?: () => void;
  project: string;
  scope: string;
  latest: boolean;
  request: Request;
  change: (path: string, body: any) => Promise<any>;
}) {
  const [rev, setRev] = useState(0);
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
  const index = useVerdicts(
    selected || latest ? [] : items,
    project,
    scope,
    change,
  );
  const [value, setValue] = useState<any>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  function localTime(value: string) {
    return new Date(value).toLocaleString();
  }
  const base = `projects/${encodeURIComponent(project)}/saved-results`;
  const filterQuery = latest
    ? ""
    : new URLSearchParams(
        exceptions
          ? { ...applied, state: "succeeded", input_source: "device" }
          : applied,
      ).toString();
  const available = (values: any[]) =>
    exceptions
      ? values.filter((v) => v.purpose === "inspection" && v.available)
      : values;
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
      const collected: any[] = [];
      const found = new Set<string>();
      const unavailable = new Set<string>();
      do {
        const result = await scoped(
          base + `?${filterQuery}` + (cursor ? `&before=${cursor}` : ""),
        );
        if (!active) return;
        cursor = result.next_before;
        if (!latest) {
          collected.push(...available(result.items));
          break;
        }
        for (const item of result.items) {
          const keys: string[] = item.fabric_ids?.length
            ? item.fabric_ids
            : [""];
          const remaining = keys.filter((key) => !found.has(key));
          if (!remaining.length) continue;
          let successful: Set<string> | undefined;
          if (item.available && item.check_fabric_states) {
            const batch = await scoped(`${base}/${item.id}/artifacts`);
            if (!active) return;
            successful = new Set(
              batch.fabric_results
                .filter((r: any) => r.state === "succeeded")
                .map((r: any) => r.id),
            );
          }
          for (const key of remaining) {
            if (!item.available || (successful && !successful.has(key))) {
              unavailable.add(key);
              continue;
            }
            found.add(key);
            collected.push({
              ...item,
              latestFabric: key,
              newerFailure: unavailable.delete(key),
            });
          }
        }
      } while (cursor);
      if (active) {
        if (latest) {
          setSelected(collected[0] || null);
          for (const key of unavailable)
            collected.push({ latestFabric: key, available: false });
        }
        setItems(collected);
        setNext(cursor);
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
          setValue({
            ...result,
            exceptionAccess:
              selected.input_source === "device" &&
              selected.purpose === "inspection" &&
              !selected.imported_at
                ? {
                    scope: scope || project,
                    post: change,
                    created: selected.created_at,
                  }
                : undefined,
            resource_base: `${base}/${selected.id}`,
          });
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
      {exceptions ? (
        <>
          <RuleManagement
            key={rev}
            project={project}
            request={request}
            change={change}
          />
          <Title headingLevel="h3">保存結果から新規作成</Title>
          <p>
            通常点検を選び、Checklist の FAIL・WARN
            行で「除外ルールを作成」を開いてください。
          </p>
        </>
      ) : (
        <>
          <Title headingLevel="h1">
            {latest ? "最新収集データ" : "収集結果"}
          </Title>
          <p>
            選択範囲全体の閲覧権限がある保存済み結果を表示します。機器へ接続しません。
          </p>
          <p>
            Web で実行した正常性確認と、取り込んだ CLI Health
            の結果が対象です。通常収集の一覧は今後追加します。最新
            Config・収集ログは機器一覧でも確認できます。
          </p>
        </>
      )}
      {!exceptions && !latest && project && !selected && (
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
          {!exceptions && (
            <>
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
            </>
          )}
          <Button type="submit" isDisabled={busy}>
            絞り込み
          </Button>
        </form>
      )}
      {error && <Alert isInline variant="danger" title={error} />}
      {busy && <p role="status">保存済みの結果を確認しています…</p>}
      {!project && <p>Project を選択してください。</p>}
      {latest && items.length > 0 && (
        <label>
          Fabric ごとの最新成功結果（{timezone}）
          <FormSelect
            aria-label="最新結果の Fabric"
            value={selected ? String(items.indexOf(selected)) : ""}
            onChange={(_, key) => {
              setValue(null);
              setSelected(items[Number(key)]);
            }}
          >
            {!selected && (
              <FormSelectOption value="" label="成功結果なし" isDisabled />
            )}
            {items.map((item, i) => (
              <FormSelectOption
                key={i}
                value={String(i)}
                isDisabled={!item.available}
                label={
                  (item.latestFabric || "Fabric 未特定") +
                  " ／ " +
                  (item.available
                    ? localTime(item.completed_at) +
                      (item.newerFailure ? "（新しい未完了・失敗等あり）" : "")
                    : "成功結果なし")
                }
              />
            ))}
          </FormSelect>
        </label>
      )}
      {latest && selected?.newerFailure && (
        <Alert
          isInline
          variant="warning"
          title="表示中の成功結果より新しい履歴に、未完了・失敗または成果物を利用できない実行があります。収集結果の一覧で確認してください。"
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
              key={JSON.stringify([selected.id, selected.latestFabric])}
              ident={selected.id}
              value={{
                ...value,
                latestFabric: selected.latestFabric,
                exceptionAccess: value.exceptionAccess && {
                  ...value.exceptionAccess,
                  post: change,
                  openRules,
                  changed: () => setRev((v) => v + 1),
                },
              }}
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
                          {item.fabric_ids?.join("、")} {item.target_count} 台
                          <details>
                            <summary>機器名</summary>
                            {item.hosts?.join("、")}
                          </details>
                        </td>
                        <td>{item.profiles.join("、")}</td>
                        <td>
                          {item.state}
                          {item.state === "succeeded" && !item.available && (
                            <small>成果物を利用できません</small>
                          )}
                        </td>
                        <td>
                          <Verdict row={item} index={index} />
                        </td>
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
                    setItems((old) => [...old, ...available(result.items)]);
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
