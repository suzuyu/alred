import { ConfigDiff } from "./ConfigDiff";
import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  FormSelect,
  FormSelectOption,
  Spinner,
} from "@patternfly/react-core";

export function DeviceConfig({
  project,
  scope,
  hostname,
  generation,
  get,
}: {
  project: string;
  scope: string;
  hostname: string;
  generation: string | null;
  get: (path: string) => Promise<any>;
}) {
  const [downloadMode, setDownloadMode] = useState("sanitized");
  const [comparison, setComparison] = useState("git");
  const [selectedRecord, setSelectedRecord] = useState("");
  const [mode, setMode] = useState("sanitized"),
    [value, setValue] = useState<any>(null);
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [before, setBefore] = useState(""),
    [after, setAfter] = useState("");
  const [tab, setTab] = useState("config"),
    [diff, setDiff] = useState<string | null>(null);
  const path = `projects/${encodeURIComponent(project)}/devices/${encodeURIComponent(hostname)}/config?scope_id=${encodeURIComponent(scope)}&mode=${mode}&comparison=${comparison}${selectedRecord ? `&record_id=${selectedRecord}` : ""}`;
  useEffect(() => {
    let active = true;
    setValue(null);
    setError("");
    setBusy(true);
    setDiff(null);
    setBefore("");
    setAfter("");
    get(path)
      .then((data) => {
        if (active) {
          setValue(data);
          const entries = comparison === "git" ? data.history : data.revisions;
          setAfter(
            (comparison === "git"
              ? entries?.[0]?.commit_id
              : entries?.[0]?.id) || "",
          );
          setBefore(
            (comparison === "git"
              ? entries?.[1]?.commit_id
              : entries?.[1]?.id) || "",
          );
        }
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
  }, [path, generation]);
  useEffect(() => {
    let active = true;
    setDiff(null);
    if (tab === "diff" && before && after) {
      get(`${path}&before=${before}&after=${after}`)
        .then((data) => {
          if (active) setDiff(data.diff);
        })
        .catch((e) => {
          if (active) setError(e.message);
        });
    }
    return () => {
      active = false;
    };
  }, [path, before, after, tab, generation]);
  const pick = (
    label: string,
    selected: string,
    change: (v: string) => void,
  ) => (
    <label>
      {label}
      <FormSelect
        aria-label={label}
        value={selected}
        onChange={(_, v) => change(v)}
      >
        <FormSelectOption value="" label="選択してください" />
        {(comparison === "git"
          ? value?.history || []
          : value?.revisions || []
        ).map((item: any) => (
          <FormSelectOption
            key={item.commit_id || item.id}
            value={item.commit_id || item.id}
            label={
              comparison === "git"
                ? `${new Date(item.committed_at_unix * 1000).toLocaleString()} / ${item.commit_id.slice(0, 12)}`
                : `${new Date(item.collected_at).toLocaleString()} / ${item.id.slice(0, 12)}`
            }
          />
        ))}
      </FormSelect>
    </label>
  );
  return (
    <section aria-label={`${hostname} の Config`}>
      {error && <Alert isInline variant="danger" title={error} />}
      {busy && <Spinner aria-label="Config を読み込み中" size="md" />}
      {!busy && value && (
        <>
          {value.can_view_verbatim && (
            <label>
              保存内容の表示方式
              <FormSelect
                aria-label="保存内容の表示方式"
                value={mode}
                onChange={(_, v) => setMode(v)}
              >
                <FormSelectOption value="sanitized" label="秘密値除去版" />
                <FormSelectOption
                  value="verbatim"
                  label="原文版（秘密値を含む可能性あり）"
                />
              </FormSelect>
            </label>
          )}
          {!value.available ? (
            <p>{value.message}</p>
          ) : (
            <>
              <p>
                Config 取得日時：{value.collected_at} ／ Git 保存方式：
                {value.git_mode === "verbatim" ? "原文版" : "秘密値除去版"} ／
                保存状態：
                {value.git
                  ? value.git_current
                    ? "反映済み"
                    : "表示中 Config は未反映"
                  : "未保存"}
              </p>
              {value.git_warning && (
                <Alert isInline variant="warning" title={value.git_warning} />
              )}
              {selectedRecord && (
                <Button variant="link" onClick={() => setSelectedRecord("")}>
                  最新 Config に戻る
                </Button>
              )}
              <div className="account-toolbar">
                <label>
                  Config のダウンロード方式
                  <FormSelect
                    aria-label="Config のダウンロード方式"
                    value={
                      value.can_export_verbatim ? downloadMode : "sanitized"
                    }
                    onChange={(_, v) => setDownloadMode(v)}
                  >
                    <FormSelectOption value="sanitized" label="秘密値除去版" />
                    {value.can_export_verbatim && (
                      <FormSelectOption
                        value="verbatim"
                        label="原文版（秘密値を含む可能性あり）"
                      />
                    )}
                  </FormSelect>
                </label>
                <a
                  className="pf-v6-c-button pf-m-secondary"
                  href={`/api/v1/${path.replace(`&mode=${mode}`, `&mode=${value.can_export_verbatim ? downloadMode : "sanitized"}`)}&download=true&record_id=${value.record_id}`}
                >
                  Config をダウンロード
                </a>
              </div>
              <div
                className="account-toolbar"
                role="group"
                aria-label="Config の表示切り替え"
              >
                {[
                  ["config", "Config"],
                  ["history", "変更履歴"],
                  ["revisions", "取得履歴"],
                  ["diff", "差分比較"],
                ].map(([key, label]) => (
                  <Button
                    key={key}
                    variant={tab === key ? "primary" : "secondary"}
                    onClick={() => setTab(key)}
                  >
                    {label}
                  </Button>
                ))}
              </div>
              {tab === "config" && (
                <pre
                  style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                >
                  {value.content}
                </pre>
              )}
              {tab === "history" &&
                (value.history.length ? (
                  <ul>
                    {value.history.map((item: any) => (
                      <li key={item.commit_id}>
                        {new Date(
                          item.committed_at_unix * 1000,
                        ).toLocaleString()}{" "}
                        — <code>{item.commit_id}</code>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p>この保存方式の Git 履歴はありません。</p>
                ))}
              {tab === "revisions" && (
                <ul>
                  {(value.revisions || []).map((item: any) => (
                    <li key={item.id}>
                      <Button
                        variant="link"
                        onClick={() => {
                          setSelectedRecord(item.id);
                          setTab("config");
                        }}
                      >
                        {new Date(item.collected_at).toLocaleString()} /{" "}
                        {item.id.slice(0, 12)}
                      </Button>
                    </li>
                  ))}
                </ul>
              )}
              {tab === "diff" && (
                <>
                  <label>
                    比較方法
                    <FormSelect
                      aria-label="比較方法"
                      value={comparison}
                      onChange={(_, v) => setComparison(v)}
                    >
                      <FormSelectOption value="git" label="Git の変更履歴" />
                      <FormSelectOption
                        value="collection"
                        label="保存済みの取得世代"
                      />
                    </FormSelect>
                  </label>
                  {comparison === "git" && (
                    <p>
                      Git 保存方式：
                      {value.git_mode === "verbatim"
                        ? "原文版"
                        : "秘密値除去版"}
                      。差分は{" "}
                      {mode === "sanitized" || value.git_mode === "sanitized"
                        ? "秘密値除去版"
                        : "原文版"}
                      で表示します。
                    </p>
                  )}
                  {(comparison === "git" ? value.history : value.revisions)
                    .length < 2 && (
                    <Alert
                      isInline
                      variant="info"
                      title="比較には 2 世代以上の記録が必要です。Git 履歴が不足する場合は「保存済みの取得世代」も確認してください。"
                    />
                  )}
                  {pick("比較元の Config", before, setBefore)}
                  {pick("比較先の Config", after, setAfter)}
                  {diff !== null && (
                    <ConfigDiff
                      diff={diff}
                      emptyMessage={
                        mode === "sanitized" ||
                        (comparison === "git" && value.git_mode === "sanitized")
                          ? "秘密値除去後の差分はありません。原文の一致を示すものではありません。"
                          : "差分はありません。"
                      }
                    />
                  )}
                </>
              )}
              <details>
                <summary>表示ソースデータ</summary>
                <p style={{ overflowWrap: "anywhere" }}>{value.source_path}</p>
                <p>Record：{value.record_id}</p>
              </details>
            </>
          )}
        </>
      )}
    </section>
  );
}
