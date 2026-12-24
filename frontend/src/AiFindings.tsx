import React, { useEffect, useMemo, useRef, useState } from "react";
import { Alert, Button, Spinner } from "@patternfly/react-core";
import { CheckEvidence } from "./CheckEvidence";
import { Analysis, comparison, Result } from "./AiFindingAnalysis";

type Request = (path: string) => Promise<any>;
type Job = {
  id: string;
  completed_at: string;
  purpose: string;
  fabric_ids?: string[];
  available: boolean;
};
type FileRef = { id: string; sha256: string };
type Source = { name: string; fabric?: string; file: FileRef; raw: boolean };
type Row = [string, string, string, string];
type Endpoint = { node: string; interface: string } | null;
type Link = {
  code: string;
  local: Endpoint;
  observed: Endpoint;
  configured: Endpoint;
};
const states = ["FAIL", "WARN", "UNKNOWN", "PASS", "NOT_APPLICABLE"];
const title = (status: string) =>
  status === "NOT_APPLICABLE" ? "N/A" : status;
export const descriptionTopic = /description|ディ?スクリプション|ポート説明/i;
const terms: [RegExp, string][] = [
  [descriptionTopic, "description"],
  [/帯域/, "interface_utilization"],
  [/メモリ/, "memory"],
  [/電源|ファン|温度|環境/, "environment"],
  [/ログ検査/, "logging"],
  [/インター?フェー?ス|ポート状態/, "interface"],
  [/ポートチャネル/, "port_channel"],
];
const fault =
  /異常|不具合|障害|問題|エラー|原因候補|不一致|食い違|一致しな|間違|違って|誤り|おかし|ミス|mismatch/;
const interfaceError =
  /(?:インター?フェー?ス|ポート|\bif\b|\binterface\b)\s*(?:の\s*)?(?:エラー|errors?\b)/;
const explicit =
  /\b(fail|warn|unknown|pass|n\/a|not_applicable)\b|警告|判定不能|対象外/;
const normalize = (s: string) => s.normalize("NFKC").toLowerCase().trim();

// A requested remediation can mention config even when the first step is diagnosis.
export function diagnosisRequest(text: string) {
  const q = normalize(text);
  return (
    /原因|障害|不具合|不安定|対向|ミスマッチ|不一致|食い違|一致しな|mismatch/.test(
      q,
    ) ||
    (fault.test(q) && /修正|改善案|対処|提案|直し/.test(q))
  );
}

export function findingRequest(text: string) {
  const q = normalize(text);
  if (
    /方法|使い方|するには|とは|手順|ルール|除外|マニュアル|設定したい/.test(q)
  )
    return false;
  if (/\b(?:ai|webui)_[a-z_]+\b/.test(q)) return false;
  return (
    interfaceError.test(q) ||
    /^(?:異常|不具合|障害)(?:の|が|を)|全チェック|全てのチェック|すべてのチェック|チェック一覧|checklist|チェックリスト|チェック結果|判定結果|\b[a-z0-9]+(?:_[a-z0-9]+)+\b/.test(
      q,
    ) ||
    explicit.test(q) ||
    (fault.test(q) &&
      (descriptionTopic.test(q) ||
        /インター?フェー?ス|lldp|bgp|ntp|vpc|cpu|メモリ|帯域|機器|チェック|点検|収集結果|どこ|一覧|箇所/.test(
          q,
        )))
  );
}

function select(text: string, rows: Row[]) {
  const q = normalize(text);
  const requested = states.filter((_, i) =>
    [
      /\bfail\b|失敗/,
      /\bwarn\b|警告/,
      /\bunknown\b|判定不能/,
      /\bpass\b|合格/,
      /\bn\/a\b|対象外|not_applicable/,
    ][i].test(q),
  );
  const errors = interfaceError.test(q);
  const tokens =
    q.replace(interfaceError, " ").match(/[a-z0-9][a-z0-9_.-]*/g) ?? [];
  const keys = new Set(rows.map((r) => normalize(r[2])));
  const profiles = new Set(rows.map((r) => normalize(r[1])));
  const profile = tokens.filter((t) => profiles.has(t));
  const hostNames = new Set(rows.map(([h]) => normalize(h)));
  const requestedHosts = tokens.filter(
    (t) =>
      hostNames.has(t) &&
      !keys.has(t) &&
      !profiles.has(t) &&
      !explicit.test(t) &&
      /[0-9.-]/.test(t),
  );
  const topics = tokens.filter(
    (t) =>
      !profiles.has(t) &&
      !requestedHosts.includes(t) &&
      ![
        "fail",
        "warn",
        "pass",
        "unknown",
        "not_applicable",
        "checklist",
        "health",
        "check",
        "profile",
        "id",
        "n",
        "a",
        "show",
        "config",
      ].includes(t),
  );
  if (errors) topics.push("interface_error");
  for (const [pattern, term] of terms)
    if (pattern.test(q) && !(errors && term === "interface")) topics.push(term);
  const status = requested.length
    ? requested
    : errors || fault.test(q)
      ? ["FAIL", "WARN"]
      : states;
  const unresolved =
    /以外|除く|除いて|除外|ではない|じゃない|を含まな|がない|のない|でない|を除き|より多|未満|以上|以下|だけでな/.test(
      q,
    ) ||
    (!topics.length &&
      !requested.length &&
      !requestedHosts.length &&
      !profile.length &&
      !/全件|すべてのチェック|全チェック|判定別|チェック一覧|全てのチェック/.test(
        q,
      ) &&
      !/^(?:機器の|全体の|チェックの|checklist\s*の?|収集結果の|点検の)?(?:異常|不具合|問題|障害)/.test(
        q,
      ));
  const matches = new Set(
    [...keys].filter((id) =>
      topics.every((t) => (keys.has(t) ? id === t : id.includes(t))),
    ),
  );
  const selected: number[] = [];
  const counts: Record<string, number> = Object.fromEntries(
    states.map((s) => [s, 0]),
  );
  const hosts = new Set<string>();
  const checks = new Map<string, number>();
  let total = 0;
  rows.forEach(([host, p, k, s], i) => {
    if (
      !matches.has(normalize(k)) ||
      (requestedHosts.length && !requestedHosts.includes(normalize(host))) ||
      (profile.length && !profile.includes(normalize(p)))
    )
      return;
    total++;
    counts[s]++;
    if (!status.includes(s)) return;
    selected.push(i);
    hosts.add(host);
    const key = p + " ／ " + k;
    checks.set(key, (checks.get(key) ?? 0) + 1);
  });
  return {
    unresolved,
    selected,
    counts,
    hosts: hosts.size,
    checks,
    total,
    status,
    topics: [...new Set([...requestedHosts, ...profile, ...topics])],
  };
}

export function AiFindings({
  project,
  scope,
  scopeTitle,
  api,
  text,
  ask,
  eligible,
}: {
  project: string;
  scope: string;
  scopeTitle?: string;
  api: Request;
  text: string;
  ask: (
    seed: {
      id: string;
      fabric?: string;
      position: number;
      status: string;
      artifact: string;
      generation: string;
      comparisonJob?: string;
      comparisonFabric?: string;
    },
    query: string,
  ) => void;
  eligible: (id: string, fabric?: string) => boolean;
}) {
  const [query, edit] = useState(text);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [job, choose] = useState("");
  const [next, setNext] = useState<number | null>(null);
  const [sources, setSources] = useState<Source[]>([]);
  const [index, pick] = useState(0);
  const [busy, wait] = useState(false);
  const [error, fail] = useState("");
  const [data, setData] = useState<Result>();
  const [compareId, compareWith] = useState("");
  const [earlier, setEarlier] = useState<Result>();
  const matches = useMemo(
    () => data && earlier && comparison(data, earlier),
    [data, earlier],
  );
  const [page, turn] = useState(0);
  const [groupPage, setGroupPage] = useState(0);
  const [evidence, show] = useState<Evidence>();
  const root = "projects/" + encodeURIComponent(project) + "/saved-results";
  const scoped = "scope_id=" + encodeURIComponent(scope || project);
  const base = root + "/" + encodeURIComponent(job) + "/artifacts";
  const source = sources[index];
  const path = source && base + "/" + encodeURIComponent(source.file.id);
  const findings =
    path &&
    path +
      "/findings?" +
      scoped +
      "&generation=" +
      encodeURIComponent(source.file.sha256);
  function clear() {
    show(undefined);
    setData(undefined);
    setEarlier(undefined);
    turn(0);
    setGroupPage(0);
    fail("");
  }
  async function run(action: () => Promise<void>) {
    wait(true);
    fail("");
    try {
      await action();
    } catch (e) {
      clear();
      fail((e as Error).message);
      setSources([]);
      choose("");
      compareWith("");
      setJobs([]);
      setNext(null);
    } finally {
      wait(false);
    }
  }
  function load(before: number | null) {
    return run(async () => {
      const response = await api(
        root +
          "?" +
          scoped +
          "&state=succeeded" +
          (before ? "&before=" + before : ""),
      );
      setJobs((prev) => [
        ...(before ? prev : []),
        ...response.items.filter((j: Job) => j.available),
      ]);
      setNext(response.next_before);
    });
  }
  useEffect(() => {
    void load(null);
  }, []);
  function change(id: string) {
    clear();
    compareWith("");
    choose(id);
    pick(0);
    setSources([]);
    if (!id) return;
    void run(async () => setSources(await getSources(id)));
  }
  async function getSources(id: string): Promise<Source[]> {
    const summary = await api(
      root + "/" + encodeURIComponent(id) + "/artifacts?" + scoped,
    );
    const children = summary.fabric_results?.length
      ? summary.fabric_results
      : [
          {
            name:
              jobs.find((j) => j.id === id)?.fabric_ids?.join("、") ||
              "単一結果",
            state: "succeeded",
            health_views: summary.health_views,
          },
        ];
    return children
      .filter(
        (r: any) => r.state === "succeeded" && r.health_views?.checklist?.json,
      )
      .map((r: any) => ({
        name: r.name,
        fabric: r.id,
        file: r.health_views.checklist.json,
        raw: summary.can_read_raw,
      }));
  }
  const current = jobs.find((j) => j.id === job);
  const fabric =
    source?.fabric ??
    (current?.fabric_ids?.length === 1 ? current.fabric_ids[0] : undefined);
  const past = jobs.filter(
    (j) =>
      fabric &&
      j.id !== job &&
      j.fabric_ids?.includes(fabric) &&
      current &&
      Date.parse(j.completed_at) < Date.parse(current.completed_at),
  );
  async function aggregate() {
    const selected = await api(findings + (source.raw ? "&triage=true" : ""));
    if (compareId) {
      const older = past.find((j) => j.id === compareId);
      const prior =
        older &&
        (await getSources(compareId)).filter(
          (s) =>
            s.raw &&
            (s.fabric ??
              (older.fabric_ids?.length === 1
                ? older.fabric_ids[0]
                : undefined)) === fabric,
        );
      if (!prior || prior.length !== 1)
        throw Error(
          "比較元の同じ Fabric の原本を参照できません。保存結果と権限を確認してください。",
        );
      const file = prior[0].file;
      setEarlier(
        await api(
          root +
            "/" +
            encodeURIComponent(compareId) +
            "/artifacts/" +
            encodeURIComponent(file.id) +
            "/findings?" +
            scoped +
            "&triage=true&generation=" +
            encodeURIComponent(file.sha256),
        ),
      );
    }
    setData(selected);
  }
  const result = useMemo(() => data && select(query, data.rows), [query, data]);
  const size = 25;
  const proof = useRef<HTMLTableCellElement>(null);
  const summary = useRef<HTMLHeadingElement>(null);
  const table = useRef<HTMLTableElement>(null);
  useEffect(() => {
    if (evidence) proof.current?.scrollIntoView({ block: "center" });
  }, [evidence]);
  useEffect(() => {
    if (data) summary.current?.scrollIntoView({ block: "start" });
  }, [data]);
  function open(position: number, row: Row) {
    show(undefined);
    void run(async () => {
      const reply = await api(
        path + "?" + scoped + "&table=true&page=" + Math.floor(position / 100),
      );
      const original =
        reply.table.rows[reply.table.row_indices.indexOf(position)];
      if (
        reply.sha256 !== source.file.sha256 ||
        !original ||
        row.some((v, i) => v !== original[i])
      )
        throw Error("元の判定が変わりました。保存結果を選び直してください。");
      const links =
        source.raw &&
        /^(eos_)?lldp_description_consistency$/.test(row[2]) &&
        ["FAIL", "WARN"].includes(row[3])
          ? (await api(findings + "&position=" + position)).links
          : [];
      show({ position, detail: original[4], reason: original[5], links });
    });
  }
  return (
    <section className="ai-survey" aria-label="Checklist の調査">
      <h2>保存済み Checklist の調査</h2>
      <small>
        {scopeTitle || "ヘッダーの選択範囲"} ・
        集計と原因候補の表示は手元で行います。機器への接続、推論先への送信、履歴保存はありません。AI
        への質問は別途確認します。
      </small>
      {error && <Alert isInline variant="warning" title={error} />}
      {busy && (
        <p role="status">
          <Spinner size="md" /> 保存結果を確認中です。
        </p>
      )}
      <fieldset disabled={busy}>
        <label>
          調べたいこと
          <textarea
            rows={2}
            maxLength={2000}
            value={query}
            onChange={(e) => {
              clear();
              edit(e.target.value);
            }}
          />
        </label>
        <small>
          例「インターフェースのエラー箇所と原因候補」「description
          の間違いを教えて」「BGP の WARN
          を一覧に」「全チェックを判定別に集計」。チェック ID も指定できます。
        </small>
        <label>
          保存結果（完了日時）
          <select value={job} onChange={(e) => change(e.target.value)}>
            <option value="">選択してください</option>
            {jobs.map((j) => (
              <option key={j.id} value={j.id}>
                {new Date(j.completed_at).toLocaleString("ja-JP")} ・{" "}
                {j.fabric_ids?.join("、")} ・ {j.purpose} ・ {j.id.slice(0, 8)}
              </option>
            ))}
          </select>
        </label>
        {next && (
          <Button variant="link" onClick={() => load(next)}>
            以前の結果を読み込む
          </Button>
        )}
        {!busy && !jobs.length && !next && (
          <p>参照できる保存結果がありません。選択範囲を確認してください。</p>
        )}
        {error && (
          <Button variant="secondary" onClick={() => load(null)}>
            保存結果を再読込
          </Button>
        )}
        {job && !busy && !sources.length && (
          <p>この結果に参照できる Checklist はありません。</p>
        )}
        {source && (
          <label>
            調査する Fabric（成功分）
            <select
              value={index}
              onChange={(e) => {
                clear();
                compareWith("");
                pick(Number(e.target.value));
              }}
            >
              {sources.map((s, i) => (
                <option key={s.file.id} value={i}>
                  {s.name}
                </option>
              ))}
            </select>
          </label>
        )}
        {source?.raw && (
          <label>
            比較する過去の保存結果（同じ Fabric・任意）
            <select
              value={compareId}
              onChange={(e) => {
                clear();
                compareWith(e.target.value);
              }}
            >
              <option value="">比較しない</option>
              {past.map((j) => (
                <option key={j.id} value={j.id}>
                  {new Date(j.completed_at).toLocaleString("ja-JP")} ・{" "}
                  {j.id.slice(0, 8)}
                </option>
              ))}
            </select>
          </label>
        )}
        <Button
          isDisabled={!source || !query.trim() || busy}
          onClick={() => {
            clear();
            void run(aggregate);
          }}
        >
          この結果で集計
        </Button>
        {data &&
          result &&
          (result.unresolved ? (
            <Alert
              variant="warning"
              isInline
              title="条件を特定できません。除外・数値条件は使わず、チェック ID、判定または「全チェック」を指定してください。"
            />
          ) : (
            <>
              <h3 role="status" ref={summary}>
                該当 {result.selected.length} 件（{result.hosts} 台）／ 元の
                Checklist {data.rows.length} 件
              </h3>
              <p>
                適用条件　{result.topics.join(" ・ ") || "全チェック"} ／{" "}
                {result.status.map(title).join("・")}
              </p>
              <small>
                原判定を集計しています。除外・計画停止は反映しません。未実施記録{" "}
                {data.skipped} 件。現在の状態は未確認です。
              </small>
              {result.total === 0 ? (
                <p>
                  該当する検査記録がありません。正常かどうかは判断できません。
                </p>
              ) : (
                <>
                  <p>
                    判定で絞る前の内訳{"　"}
                    {states
                      .map((s) => title(s) + " " + result.counts[s] + " 件")
                      .join(" ／ ")}
                  </p>
                  {result.checks.size > 0 && (
                    <details>
                      <summary>
                        Profile・チェック別の該当件数（{result.checks.size}{" "}
                        種類）
                      </summary>
                      {Array.from(result.checks)
                        .slice(groupPage * size, (groupPage + 1) * size)
                        .map(([key, count]) => (
                          <p key={key}>
                            {key}　{count} 件
                          </p>
                        ))}
                      {result.checks.size > size && (
                        <div className="ai-time">
                          <Button
                            variant="link"
                            isDisabled={groupPage === 0}
                            onClick={() => setGroupPage(groupPage - 1)}
                          >
                            前の内訳
                          </Button>
                          {groupPage + 1} /{" "}
                          {Math.ceil(result.checks.size / size)}
                          <Button
                            variant="link"
                            isDisabled={
                              (groupPage + 1) * size >= result.checks.size
                            }
                            onClick={() => setGroupPage(groupPage + 1)}
                          >
                            次の内訳
                          </Button>
                        </div>
                      )}
                    </details>
                  )}
                  {earlier && (
                    <p>
                      過去と対応した判定{" "}
                      {result.selected.filter((i) => matches?.has(i)).length}{" "}
                      件。完了順、台帳
                      ID、検査条件や対応が確認できない行は比較しません。
                    </p>
                  )}
                  {!source.raw && (
                    <p>測定値と判定元の確認には原本の閲覧権限が必要です。</p>
                  )}
                  {result.selected.length > 0 && (
                    <small>
                      原因候補は保存された判定を基にした切り分けの目安です。現在の状態と原因は未確定です。
                    </small>
                  )}
                  {result.topics.some((t) => t.includes("description")) && (
                    <p>
                      双方向 LLDP
                      との不一致を確認します。両端で同じ不一致を記録する場合があります。UNKNOWN・N/A
                      は一致を意味しません。
                    </p>
                  )}
                  {!result.selected.length ? (
                    <p>指定した判定に該当する行はありません。</p>
                  ) : (
                    <>
                      <table ref={table} aria-label="該当する判定行">
                        <thead>
                          <tr>
                            <th>機器</th>
                            <th>Profile ／ チェック</th>
                            <th>原判定・根拠</th>
                          </tr>
                        </thead>
                        <tbody>
                          {result.selected
                            .slice(page * size, page * size + size)
                            .map((i, offset) => {
                              const row = data.rows[i];
                              const detail =
                                evidence?.position === i ? evidence : undefined;
                              return (
                                <React.Fragment key={i}>
                                  <tr>
                                    <td>{row[0]}</td>
                                    <td>
                                      <small>{row[1]}</small>
                                      <br />
                                      {row[2]}
                                    </td>
                                    <td>
                                      <strong>{title(row[3])}</strong>
                                      <br />
                                      <Button
                                        variant="link"
                                        isInline
                                        onClick={() =>
                                          detail
                                            ? show(undefined)
                                            : open(i, row)
                                        }
                                      >
                                        {detail ? "根拠を閉じる" : "根拠を開く"}
                                      </Button>
                                    </td>
                                  </tr>
                                  {(["FAIL", "WARN", "UNKNOWN"].includes(
                                    row[3],
                                  ) ||
                                    earlier) && (
                                    <tr>
                                      <td colSpan={3}>
                                        <Analysis
                                          expanded={offset === 0}
                                          data={data}
                                          index={i}
                                          earlier={earlier}
                                          previous={matches?.get(i)}
                                        />
                                        {["FAIL", "WARN"].includes(row[3]) &&
                                          (eligible(job, source.fabric) ? (
                                            <Button
                                              isInline
                                              variant="link"
                                              onClick={() =>
                                                ask(
                                                  {
                                                    id: job,
                                                    fabric: source.fabric,
                                                    comparisonJob: matches?.has(
                                                      i,
                                                    )
                                                      ? compareId
                                                      : undefined,
                                                    comparisonFabric: fabric,
                                                    position: i,
                                                    status: row[3],
                                                    artifact: source.file.id,
                                                    generation:
                                                      source.file.sha256,
                                                  },
                                                  query,
                                                )
                                              }
                                            >
                                              この行の原因を AI に質問
                                            </Button>
                                          ) : (
                                            <small>
                                              この行に利用できる AI
                                              の調査範囲・モデルがありません。
                                            </small>
                                          ))}
                                      </td>
                                    </tr>
                                  )}
                                  {detail && (
                                    <tr>
                                      <td ref={proof} colSpan={3}>
                                        <Proof
                                          detail={detail}
                                          raw={source.raw}
                                          row={row}
                                        />
                                        {source.raw && (
                                          <CheckEvidence
                                            base={
                                              root +
                                              "/" +
                                              encodeURIComponent(job)
                                            }
                                            artifact={source.file.id}
                                            index={i}
                                            metadata={detail.reason}
                                            canReadRaw
                                            label="この判定に使った保存原本を確認"
                                            request={(p) =>
                                              api(
                                                p +
                                                  "&" +
                                                  scoped +
                                                  "&generation=" +
                                                  encodeURIComponent(
                                                    source.file.sha256,
                                                  ),
                                              )
                                            }
                                          />
                                        )}
                                      </td>
                                    </tr>
                                  )}
                                </React.Fragment>
                              );
                            })}
                        </tbody>
                      </table>
                      {result.selected.length > size && (
                        <div className="ai-time">
                          <Button
                            variant="secondary"
                            isDisabled={page === 0}
                            onClick={() => {
                              show(undefined);
                              turn(page - 1);
                              table.current?.scrollIntoView({ block: "start" });
                            }}
                          >
                            前の 25 件
                          </Button>
                          {page + 1} /{" "}
                          {Math.ceil(result.selected.length / size)}
                          <Button
                            variant="secondary"
                            isDisabled={
                              (page + 1) * size >= result.selected.length
                            }
                            onClick={() => {
                              show(undefined);
                              turn(page + 1);
                              table.current?.scrollIntoView({ block: "start" });
                            }}
                          >
                            次の 25 件
                          </Button>
                        </div>
                      )}
                    </>
                  )}
                </>
              )}
            </>
          ))}
      </fieldset>
    </section>
  );
}
function endpoint(e: Endpoint) {
  return e ? e.node + " ／ " + (e.interface || "ポート不明") : "記録なし";
}

type Evidence = {
  position: number;
  detail: string;
  reason: string;
  links: Link[];
};
function Proof({
  detail,
  raw,
  row,
}: {
  detail: Evidence;
  raw: boolean;
  row: Row;
}) {
  return (
    <>
      <strong>元の Checklist　{detail.position + 1} 行目</strong>
      <p>{detail.detail}</p>
      <p style={{ whiteSpace: "pre-wrap" }}>{detail.reason}</p>
      {detail.links.length > 0 ? (
        <>
          <p>
            LLDP と description
            の不一致です。配線と設定のどちらに誤りがあるかは現地資料と照合してください。
          </p>
          {detail.links.map((l, n) => (
            <div key={n}>
              <strong>
                {l.code === "LLDP_DESC_DEVICE_CONFLICT"
                  ? "対向機器"
                  : "対向ポート"}
                の不一致
              </strong>
              <p>
                自端{"　"}
                {endpoint(l.local)}
              </p>
              <p>
                LLDP 観測先{"　"}
                {endpoint(l.observed)}
              </p>
              <p>
                description の解析先{"　"}
                {endpoint(l.configured)}
              </p>
            </div>
          ))}
        </>
      ) : (
        row[2].endsWith("lldp_description_consistency") &&
        ["WARN", "FAIL"].includes(row[3]) && (
          <p>
            {raw
              ? "この判定には接続先の診断記録がありません。"
              : "接続先の診断詳細には原本の閲覧権限が必要です。"}
          </p>
        )
      )}
    </>
  );
}
