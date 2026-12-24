import React, { useEffect, useState } from "react";
type Request = (path: string, body?: object) => Promise<any>;
type Result = {
  result: string;
  fabric: string;
  excluded: number;
  raw: string;
  ignored_unknown: boolean;
};
type Index = Record<string, Result[]>;

export function useVerdicts(
  rows: any[],
  project: string,
  scope: string,
  request: Request,
) {
  const byProject = new Map<string, string[]>();
  for (const row of rows) {
    const id = row.project_id || project;
    if (
      id &&
      !row.temporary &&
      row.purpose === "inspection" &&
      row.input_source === "device" &&
      row.state === "succeeded" &&
      row.available !== false &&
      !row.result?.purge
    ) {
      if (!byProject.has(id)) byProject.set(id, []);
      byProject.get(id)!.push(row.id);
    }
  }
  const key = JSON.stringify([scope, [...byProject]]);
  const [reply, setReply] = useState<{
    key: string;
    items: Index;
    failed: boolean;
  }>();
  useEffect(() => {
    let active = true;
    async function load() {
      const items: Index = {};
      let failed = false;
      for (const [id, all] of byProject) {
        for (let n = 0; n < all.length; n += 200) {
          if (!active) return;
          try {
            const result = await request(
              "projects/" +
                encodeURIComponent(id) +
                "/check-exceptions/verdicts",
              { scope_id: scope || id, jobs: all.slice(n, n + 200) },
            );
            Object.assign(items, result.items);
          } catch {
            failed = true;
          }
        }
      }
      if (active) setReply({ key, items, failed });
    }
    void load();
    return () => {
      active = false;
    };
  }, [key]);
  return reply?.key === key ? reply : undefined;
}

const label = (s: string) => (s === "NOT_APPLICABLE" ? "N/A" : s);
export function Verdict({
  row,
  index,
}: {
  row: any;
  index?: { items: Index; failed: boolean };
}) {
  const raw = row.assessment || row.result?.assessment;
  const values = index?.items[row.id];
  if (!values?.length)
    return (
      <>
        {raw ? label(raw) : "未評価"}
        {raw &&
          row.input_source === "device" &&
          row.purpose === "inspection" && (
            <small>
              （元判定・
              {!index
                ? "確認中"
                : index.failed
                  ? "実績取得失敗"
                  : "実績未記録または確認不可"}
              ）
            </small>
          )}
      </>
    );
  return (
    <>
      {values.map((v) => (
        <div key={v.fabric}>
          {v.fabric}　
          <strong>
            運用判定 {label(v.result)}
            {v.result === "PASS" && v.excluded > 0
              ? "（除外あり）"
              : v.result === "NOT_APPLICABLE"
                ? "（評価対象なし）"
                : ""}
          </strong>
          （元 {label(v.raw)} ／ 除外 {v.excluded} 件）
          {v.ignored_unknown && <small>（UNKNOWN 参考）</small>}
        </div>
      ))}
      {!!row.result?.fabric_failed && (
        <small>収集失敗 {row.result.fabric_failed} Fabric</small>
      )}
    </>
  );
}

export function LatestInspection({
  project,
  scope,
  request,
}: {
  project: string;
  scope: string;
  request: Request;
}) {
  const [row, setRow] = useState<any>();
  const [failure, setFailure] = useState(false);
  const index = useVerdicts(row ? [row] : [], project, scope, request);
  useEffect(() => {
    let active = true;
    async function find() {
      let cursor = null;
      do {
        const data = await request(
          "projects/" +
            encodeURIComponent(project) +
            "/saved-results?input_source=device&state=succeeded&scope_id=" +
            encodeURIComponent(scope || project) +
            (cursor ? "&before=" + cursor : ""),
        );
        if (!active) return;
        const item = data.items.find(
          (s: any) =>
            s.purpose === "inspection" && s.available && !s.imported_at,
        );
        if (item) {
          setRow(item);
          return;
        }
        cursor = data.next_before;
      } while (cursor);
    }
    find().catch(() => {
      if (active) setFailure(true);
    });
    return () => {
      active = false;
    };
  }, [project, scope]);
  if (failure) return <p>通常点検の履歴を確認できません。</p>;
  return row ? (
    <section aria-label="直近の通常点検">
      <h2>直近の通常点検</h2>
      <p>
        選択範囲で閲覧できる最新の成功結果　
        {new Date(row.completed_at).toLocaleString()}
      </p>
      <Verdict row={row} index={index} />
    </section>
  ) : null;
}
