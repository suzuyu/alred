import React, { useEffect, useRef, useState } from "react";
import { Alert, Button, Title } from "@patternfly/react-core";
import "./check-exception.css";
import { ExceptionTargets } from "./ExceptionTargets";
import { RuleConfirmation, labels as ruleLabels } from "./CheckRuleControls";

type Device = {
  host: string;
  id: string;
  candidates: number;
  remaining: number;
  held: number;
};
type Finding = {
  row_ref: string;
  whole_row: boolean;
  previous_detail: string | null;
  comparison: "none" | "first" | "same" | "changed" | "unknown";
  ref: string;
  position: number;
  host: string;
  profile: string;
  check_id: string;
  severity: string | null;
  original: string;
  detail: string | null;
  reason: string | null;
  seconds: number | null;
  observed: string | null;
  device: string | null;
  state: "candidate" | "remaining" | "held";
  thresholds: number[] | null;
};
type Result = {
  inventory: string;
  generation: string;
  risk: "Low" | "Medium" | "High" | "Critical";
  warnings: string[];
  first_matches: number;
  changed: number;
  incomparable: number;
  hits: number;
  source: string;
  expires: number;
  devices: Device[];
  checks: number;
  events: number;
  skipped: number;
  unexecuted: number;
  candidates: number;
  remaining: number;
  remaining_checks: number;
  held_checks: number;
  all_matched: boolean;
  matched: number;
  rows: Finding[];
  fabric: string | null;
  page: number;
  next_cursor: string | null;
  previous_cursor: string | null;
  period: {
    start: string;
    end: string | null;
    state: "expired" | "scheduled" | "active";
    review_due: boolean;
  } | null;
};
type Props = {
  rule?: any;
  initialTargets?: Additional[];
  changed?: () => void;
  refreshChecklist?: () => void;
  openRules?: () => void;
  siblings?: any[];
  scope: string;
  base: string;
  artifact: string;
  generation: string;
  origins: string[];
  created: string;
  get: (path: string) => Promise<any>;
  post: (path: string, body: object) => Promise<any>;
  close: (position?: number) => void;
};
const initialFocus = "hits";
const labels = { candidate: "候補", remaining: "残る", held: "保留" };
const modes = {
  exact: "完全一致",
  contains: "部分一致",
  prefix: "前方一致",
  suffix: "後方一致",
  regex: "正規表現（全体一致）",
};
const periods = {
  days: "日数",
  date: "終了日（当日を含む）",
  datetime: "終了日時（含まない）",
  unlimited: "無期限",
};
const initial = {
  mode: "exact",
  term: "",
  ignore_case: false,
  result: "FAIL",
  on_change: "hold",
  reason: "",
  ticket: "",
  zone: Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Tokyo",
  start: "",
  scheduled: false,
  kind: "days",
  end: "30",
  review: "",
  example: "",
  counter: "",
};
const keyOf = (r: Finding) => JSON.stringify([r.profile, r.check_id]);
function displayInstant(instant: string, zone: string) {
  try {
    const text = new Intl.DateTimeFormat("ja-JP", {
      timeZone: zone,
      dateStyle: "medium",
      timeStyle: "long",
    }).format(new Date(instant));
    return text;
  } catch (error) {
    // The server may know an IANA zone that this browser does not support.
    if (error instanceof RangeError) return instant;
    throw error;
  }
}

function highlight(s: string, range: [number, number] | null) {
  const chars = Array.from(s);
  return range ? (
    <span>
      一致　{chars.slice(0, range[0])}
      <mark>{chars.slice(range[0], range[1])}</mark>
      {chars.slice(range[1])}
    </span>
  ) : (
    <span>不一致　{s}</span>
  );
}

type FabricSource = {
  path: string;
  created: string;
  generation: string;
  fabric: string | null;
};
export type Additional = FabricSource & {
  profile?: string;
  ids: string[];
  data: Result;
};
type Saved = {
  id: string;
  created_at: string;
  inspection_fabrics: string[];
  target_count: number;
};

function previewPath(base: string, artifact: string) {
  return (
    base +
    "/artifacts/" +
    encodeURIComponent(artifact) +
    "/check-exceptions/preview"
  );
}
function sources(base: string, created: string, groups: any[]): FabricSource[] {
  return groups.flatMap((group) => {
    const file = group.health_views?.checklist?.json;
    if (group.state !== "succeeded" || !file?.id || !file.sha256) return [];
    return [
      {
        path: previewPath(base, file.id),
        created,
        generation: file.sha256,
        fabric: group.id,
      },
    ];
  });
}

function DevicePicker({
  data,
  ids,
  setIds,
}: {
  data: Result;
  ids: string[];
  setIds: (ids: string[]) => void;
}) {
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(0);
  const term = query.trim().toLowerCase();
  const chosen = new Set(ids);
  const devices = data.devices.filter((d) =>
    (d.host + " " + d.id).toLowerCase().includes(term),
  );
  const matches = devices.map((d) => d.id);
  return (
    <section aria-label={"対象機器 " + (data.fabric || "起案元")}>
      <Title headingLevel="h4">対象機器（{ids.length} 台）</Title>
      <div className="exception-actions">
        <Button
          type="button"
          variant="secondary"
          isDisabled={ids.length === data.devices.length}
          onClick={() => setIds(data.devices.map((d) => d.id))}
        >
          全台を選択（{data.devices.length} 台）
        </Button>
        <Button
          type="button"
          variant="link"
          isDisabled={!ids.length}
          onClick={() => setIds([])}
        >
          全解除
        </Button>
        <small>
          この Fabric
          の保存結果で選択できる全台が対象です。検索やページに関係なく選択します。
        </small>
      </div>
      <details>
        <summary>選択した機器と公開 ID（{ids.length} 台）</summary>
        {data.devices
          .filter((d) => chosen.has(d.id))
          .map((d) => (
            <p key={d.id}>
              {d.host}（{d.id}）
            </p>
          ))}
      </details>
      <label>
        機器名・ID を検索
        <input
          type="search"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            setPage(0);
          }}
        />
      </label>
      {term && (
        <Button
          type="button"
          variant="secondary"
          isDisabled={matches.every((id) => chosen.has(id))}
          onClick={() => setIds([...new Set([...ids, ...matches])])}
        >
          検索結果を追加（{matches.length} 台）
        </Button>
      )}
      {!devices.length && <p>該当する機器はありません。</p>}
      <div className="exception-grid">
        {devices.slice(page * 10, page * 10 + 10).map((d) => (
          <label key={d.id}>
            <input
              type="checkbox"
              checked={chosen.has(d.id)}
              onChange={(e) =>
                setIds(
                  e.target.checked
                    ? [...ids, d.id]
                    : ids.filter((x) => x !== d.id),
                )
              }
            />{" "}
            {d.host}（{d.id}）
          </label>
        ))}
      </div>
      {devices.length > 10 && (
        <div>
          <Button
            type="button"
            variant="link"
            isDisabled={!page}
            onClick={() => setPage(page - 1)}
          >
            前の機器
          </Button>
          {page + 1} / {Math.ceil(devices.length / 10)}
          <Button
            type="button"
            variant="link"
            isDisabled={(page + 1) * 10 >= devices.length}
            onClick={() => setPage(page + 1)}
          >
            次の機器
          </Button>
        </div>
      )}
      {!ids.length && (
        <small>この Fabric の対象機器を 1 台以上選択してください。</small>
      )}
    </section>
  );
}

export function CheckExceptionPreview({
  scope,
  siblings = [],
  rule,
  changed,
  refreshChecklist,
  openRules,
  base: originalBase,
  artifact: originalArtifact,
  generation: originalGeneration,
  origins: originalOrigins,
  created: originalCreated,
  initialTargets,
  get,
  post,
  close,
}: Props) {
  const [picker, setPicker] = useState(false);
  const [primary, setPrimary] = useState<Additional | null>(
    initialTargets?.[0] ?? null,
  );
  const base = primary?.path.split("/artifacts/")[0] ?? originalBase;
  const path = primary?.path ?? previewPath(originalBase, originalArtifact);
  const generation = primary?.generation ?? originalGeneration;
  const created = primary?.created ?? originalCreated;
  const origins = primary ? [] : originalOrigins;
  const project = decodeURIComponent(base.split("/")[1]);
  const dialog = useRef<HTMLDialogElement>(null),
    heading = useRef<HTMLHeadingElement>(null);
  const [main, setMain] = useState<Result | null>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [step, setStep] = useState<"pick" | "edit" | "result">("pick");
  const [staleRows, setStaleRows] = useState(false);
  const [seed, setSeed] = useState<Finding[]>([]),
    [ids, setIds] = useState<string[]>([]);
  const [form, setForm] = useState(initial),
    [tested, setTested] = useState<([number, number] | null)[] | null>(null);
  const [query, setQuery] = useState("");
  const [compareNote, setCompareNote] = useState("");
  const [prior, setPrior] = useState<{ id: string; created_at: string }[]>([]);
  const [more, setMore] = useState<number | null>(null);
  const [baseline, setBaseline] = useState<{
    ident: string;
    artifact: string;
    generation: string;
  } | null>(null);
  const [reviewing, setReviewing] = useState(false),
    [success, setSuccess] = useState("");
  const [confirmed, setConfirmed] = useState<string[]>([]);
  const [broad, setBroad] = useState(false);
  const comparisonRoot = base.slice(0, base.lastIndexOf("/"));
  const appliedQuery = useRef("");
  const [focus, setFocus] = useState("all");
  const epoch = useRef(0);
  const scope_id = primary ? project : scope;
  const [extras, setExtras] = useState<Additional[]>([]);
  const [active, setActive] = useState<string | null>(null);
  const extra = extras.find((item) => item.path === active);
  const data = extra?.data ?? main;
  const selectedIds = extra?.ids ?? ids;
  const riskKey = active ?? path;
  const checkedRisk = confirmed.includes(riskKey);
  const [saved, setSaved] = useState<Saved[]>([]);
  const [next, setNext] = useState<number | null>(null);
  const [options, setOptions] = useState<FabricSource[]>([]);
  const [job, setJob] = useState("");
  const [notice, setNotice] = useState("");
  const expiry = extras.reduce(
    (t, item) => Math.min(t, item.data.expires),
    main?.expires ?? 0,
  );
  const hasFabric = (fabric: string | null) =>
    fabric === main?.fabric || extras.some((t) => t.data.fabric === fabric);
  function resetTargets() {
    setExtras([]);
    setActive(null);
    setSaved([]);
    setNext(null);
    setJob("");
    setOptions([]);
    setNotice("");
  }
  async function loadTargets(
    request: "list" | "job" | FabricSource,
    ident = "",
  ) {
    const id = ++epoch.current;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      if (request === "list") {
        const q = new URLSearchParams({
          input_source: "device",
          state: "succeeded",
          exception_targets: "true",
        });
        if (next) q.set("before", String(next));
        const reply = await get(comparisonRoot + "?" + q);
        if (id !== epoch.current) return;
        const items = reply.items.filter(
          (v: any) =>
            v.purpose === "inspection" &&
            v.available &&
            !v.imported_at &&
            v.inspection_fabrics?.some((f: string) => f !== main?.fabric) &&
            comparisonRoot + "/" + encodeURIComponent(v.id) !== base,
        );
        setSaved((old) => [...old, ...items]);
        setNext(reply.next_before);
        if (!items.length)
          setNotice(
            "このページには追加できる別 Fabric の通常点検がありません。",
          );
        return;
      }
      if (request === "job") {
        setOptions([]);
        setJob(ident);
        const item = saved.find((s) => s.id === ident);
        if (!item) return;
        const root = comparisonRoot + "/" + encodeURIComponent(ident);
        const reply = await get(root + "/artifacts");
        if (id !== epoch.current) return;
        const choices = reply.can_read_raw
          ? sources(
              root,
              item.created_at,
              reply.fabric_results ?? [
                {
                  id: item.inspection_fabrics[0],
                  state: "succeeded",
                  health_views: reply.health_views,
                },
              ],
            )
          : [];
        if (!choices.length) setNotice("詳細閲覧できる成功結果がありません。");
        setOptions(choices);
        return;
      }
      const result: Result = await post(request.path, {
        scope_id,
        generation: request.generation,
      });
      if (id !== epoch.current) return;
      if (
        !result.fabric ||
        (request.fabric && result.fabric !== request.fabric) ||
        result.inventory !== main?.inventory ||
        result.generation !== request.generation
      ) {
        clear("Fabric または台帳が変わりました。資料を再確認してください。");
        return;
      }
      if (hasFabric(result.fabric)) {
        setNotice(
          "Fabric " +
            result.fabric +
            " は選択済みです。同じ Fabric の結果は 1 件だけ選べます。",
        );
        return;
      }
      if (!result.devices.length) {
        setNotice("この保存結果に選択できる機器がありません。");
        return;
      }
      setExtras((old) => [
        ...old,
        { ...request, fabric: result.fabric, ids: [], data: result },
      ]);
      setNotice(
        "Fabric " +
          result.fabric +
          " を追加しました。対象機器を選択してください。",
      );
    } catch (e: any) {
      if (id === epoch.current) clear(e.message);
    } finally {
      if (id === epoch.current) setBusy(false);
    }
  }
  function addButton(item: FabricSource) {
    return (
      <Button
        type="button"
        variant="secondary"
        key={item.path}
        isDisabled={
          (!!item.fabric && hasFabric(item.fabric)) ||
          extras.some((x) => x.path === item.path)
        }
        onClick={() => void loadTargets(item)}
      >
        {item.fabric
          ? "Fabric " + item.fabric + " を追加"
          : "この保存結果の Fabric を追加"}
      </Button>
    );
  }

  const {
    mode,
    term,
    ignore_case,
    result,
    reason,
    ticket,
    zone,
    scheduled,
    start,
    kind,
    end,
    review,
    example,
    counter,
  } = form;
  const pattern = { mode, term, ignore_case };
  const draft = {
    devices: ids,
    baseline,
    on_change: form.on_change,
    condition: {
      ...pattern,
      result,
      profile: seed[0]?.profile ?? rule?.policy.condition.profile,
      check_id: seed[0]?.check_id ?? rule?.policy.condition.check_id,
    },
    reason,
    ticket,
    period: {
      zone,
      start: scheduled ? start : null,
      kind,
      end: kind === "days" ? Number(end) : kind === "unlimited" ? null : end,
      review: review || null,
    },
  };
  function edit(patch: Partial<typeof initial>) {
    setForm({ ...form, ...patch });
    setError("");
    setTested(null);
  }
  function clear(message: string) {
    setPicker(false);
    setPrimary(null);
    setReviewing(false);
    ++epoch.current;
    setMain(null);
    setIds([]);
    setSeed([]);
    setForm(initial);
    setFocus("all");
    setBaseline(null);
    setCompareNote("");
    setPrior([]);
    setMore(null);
    setConfirmed([]);
    setStep("pick");
    setTested(null);
    setError(message);
    setBusy(false);
    setQuery("");
    resetTargets();
  }
  async function compare(ident?: string) {
    const id = ++epoch.current;
    setBusy(true);
    setError("");
    setCompareNote("");
    try {
      if (ident === undefined) {
        const q = new URLSearchParams({
          input_source: "device",
          state: "succeeded",
          until: created,
        });
        if (more) q.set("before", String(more));
        const list = await get(comparisonRoot + "?" + q);
        if (id !== epoch.current) return;
        const available = list.items.filter(
          (item: any) =>
            item.available &&
            item.purpose === "inspection" &&
            !item.imported_at,
        );
        setPrior((old) => [...old, ...available]);
        setMore(list.next_before);
        if (!available.length)
          setCompareNote(
            "このページに比較できる過去の通常点検はありません。比較なしで続行できます。",
          );
      } else {
        setBaseline(null);
        if (!ident) return;
        const result = await get(
          comparisonRoot + "/" + encodeURIComponent(ident) + "/artifacts",
        );
        if (id !== epoch.current) return;
        const view = result.fabric_results
          ? result.fabric_results.find(
              (f: any) => f.id === data?.fabric && f.state === "succeeded",
            )
          : result;
        const file = view?.health_views?.checklist?.json;
        if (!file || !result.can_read_raw) {
          setCompareNote(
            "この結果は比較に使えません。別の結果を選ぶか、比較なしで続行できます。",
          );
          return;
        }
        setBaseline({ ident, artifact: file.id, generation: file.sha256 });
      }
    } catch (e: any) {
      if (id === epoch.current) setCompareNote(e.message);
    } finally {
      if (id === epoch.current) setBusy(false);
    }
  }
  async function run(
    action: "pick" | "result" | "test",
    cursor?: string | null,
    search = "",
    filter = action !== "result"
      ? "all"
      : step === "result"
        ? focus
        : initialFocus,
    targetPath = active,
  ) {
    const id = ++epoch.current;
    setBusy(true);
    setError("");
    if (action === "test") setTested(null);
    try {
      if (action === "test") {
        const response = await post(
          base.split("/saved-results/")[0] + "/check-exceptions/test",
          { scope_id, ...pattern, examples: [example, counter] },
        );
        if (id === epoch.current) {
          setTested(response.ranges);
          setBroad(response.broad);
        }
      } else {
        const fetchPreview = (
          target?: Additional,
          initialPage = false,
        ): Promise<Result> =>
          post(target?.path ?? path, {
            scope_id,
            generation: target?.generation ?? generation,
            source: target?.data.source ?? main?.source,
            row_refs: target ? [] : origins,
            cursor: initialPage ? null : cursor,
            query: initialPage ? "" : search,
            focus: initialPage ? initialFocus : filter,
            ...(action === "result"
              ? {
                  draft: target
                    ? { ...draft, devices: target.ids, baseline: null }
                    : draft,
                  events: target || primary ? [] : seed.map((s) => s.ref),
                }
              : {}),
          });
        const current = extras.find((t) => t.path === targetPath);
        const response = await fetchPreview(current);
        if (id !== epoch.current) return;
        if (action === "result" && step === "edit") {
          const updated: Additional[] = [];
          for (const target of extras) {
            const reply = await fetchPreview(target, true);
            if (id !== epoch.current) return;
            updated.push({ ...target, data: reply });
          }
          setExtras(updated);
          setConfirmed([]);
        }
        if (current)
          setExtras(
            extras.map((t) => (t === current ? { ...t, data: response } : t)),
          );
        else setMain(response);
        if (action === "pick" && step === "edit" && !primary) resetTargets();
        setActive(targetPath);
        setStep(action);
        setFocus(filter);

        if (
          action === "pick" &&
          !data &&
          origins.length &&
          response.matched === origins.length &&
          response.rows.length === origins.length &&
          new Set(response.rows.map((r) => r.row_ref)).size ===
            origins.length &&
          response.rows.every(
            (r) =>
              !r.reason &&
              r.detail &&
              r.device &&
              keyOf(r) === keyOf(response.rows[0]),
          )
        ) {
          begin(response.rows);
        }
        appliedQuery.current = search;
        setQuery(search);
        heading.current?.focus();
      }
    } catch (e: any) {
      if (id !== epoch.current) return;
      if (e.code === "WEBUI_CHECK_EXCEPTION_INPUT" && step === "edit") {
        setError(e.message);
        dialog.current?.scrollTo(0, 0);
      } else if (
        e.code === "WEBUI_CHECK_EXCEPTION_STALE" &&
        origins.length &&
        refreshChecklist
      ) {
        clear(e.message);
        setStaleRows(true);
      } else clear(e.message);
    } finally {
      if (id === epoch.current) setBusy(false);
    }
  }
  async function loadRule() {
    if (initialTargets) {
      useTargets(initialTargets);
      return;
    }
    if (!rule) return run("pick");
    const id = ++epoch.current;
    setBusy(true);
    try {
      const p = rule.policy;
      const loaded: Additional[] = [];
      for (const t of p.targets) {
        const url = previewPath(
          comparisonRoot + "/" + encodeURIComponent(t.source),
          t.artifact,
        );
        const data: Result = await post(url, {
          scope_id,
          generation: t.generation,
        });
        if (id !== epoch.current) return;
        const ids = Object.keys(t.devices);
        if (
          data.fabric !== t.fabric ||
          !ids.every((k) =>
            data.devices.some((d) => d.id === k && d.host === t.devices[k]),
          )
        )
          throw Error("対象機器が変わりました。");
        loaded.push({
          path: url,
          created: t.created,
          generation: t.generation,
          fabric: t.fabric,
          data,
          ids,
        });
      }
      const [first, ...rest] = loaded;
      setMain(first.data);
      setIds(first.ids);
      setExtras(rest);
      setForm({
        ...initial,
        ...p.condition,
        reason:
          rule.action === "edit"
            ? (rule.history.find(
                (entry: { version: number; action: string }) =>
                  entry.version === rule.version &&
                  ["create", "edit", "enable"].includes(entry.action),
              )?.reason ?? "")
            : "",
        on_change: p.on_change,
        ticket: p.ticket || "",
        ...p.period,
        end: String(p.period.end ?? ""),
        review: p.period.review || "",
        start: p.local_start,
        scheduled: true,
        example: p.condition.term,
      });
      setStep("edit");
      heading.current?.focus();
    } catch (e: any) {
      if (id === epoch.current)
        clear(
          e.message +
            " 元の保存結果と対象機器を再確認してください。資料を利用できない場合は旧ルールを終了し、新しい結果から作成してください。",
        );
    } finally {
      if (id === epoch.current) setBusy(false);
    }
  }
  useEffect(() => {
    const d = dialog.current!;
    d.showModal();
    void loadRule();
    return () => {
      epoch.current++;
      d.close();
    };
  }, []);
  useEffect(() => {
    if (!expiry) return;
    const timer = window.setTimeout(
      () => clear("試算の有効期限が切れました。元の結果を再確認してください。"),
      Math.max(0, expiry * 1000 - Date.now()),
    );
    return () => clearTimeout(timer);
  }, [expiry]);
  function begin(chosen: Finding[]) {
    const r = chosen[0];
    if (!r?.detail || !r.severity) return;
    if (!primary) {
      resetTargets();
      setIds([...new Set(chosen.map((s) => s.device!))]);
    }
    setSeed(chosen);
    setForm({
      ...initial,
      result: chosen.some((other) => other.severity !== r.severity)
        ? "both"
        : r.severity,
      term: r.detail,
      example: r.detail,
      counter: r.whole_row
        ? ""
        : r.detail.replace(
            /\((input|output)\)$/,
            r.detail.endsWith("(input)") ? "(output)" : "(input)",
          ),
    });
    setStep("edit");
    setBaseline(null);
    setTested(null);
    setError("");
    heading.current?.focus();
  }
  function useTargets(targets: Additional[]) {
    const [first, ...rest] = targets;
    resetTargets();
    setPrimary(first);
    setQuery("");
    appliedQuery.current = "";
    if (step === "pick") setSeed([]);
    setIds(first.ids);
    setMain(first.data);
    setExtras(rest);
    setConfirmed([]);
    setBaseline(null);
    setMore(null);
    setCompareNote("");
    setPrior([]);
    setPicker(false);
    setError("");
  }
  const groups = [{ path, data: main, ids }, ...extras];
  const pending = groups.filter(
    (t) =>
      t.data &&
      ["High", "Critical"].includes(t.data.risk) &&
      !confirmed.includes(t.path),
  );
  const matching = (t: (typeof groups)[number]) =>
    t.ids.filter((id) =>
      t.data?.devices.some((d) => id === d.id && d.candidates > 0),
    );
  const missing = [
    !term.trim() && "詳細",
    !ids.length && "対象機器（" + main?.fabric + "）",
    ...extras
      .filter((t) => !t.ids.length)
      .map((t) => "対象機器（" + t.fabric + "）"),
    !reason.trim() && "理由",
  ].filter(Boolean);
  const editing = step === "edit";
  const results = step === "result";
  function dismiss() {
    if (staleRows) refreshChecklist?.();
    close();
  }
  return (
    <dialog
      ref={dialog}
      className="exception-dialog"
      aria-labelledby="exception-title"
      onCancel={(e) => {
        e.preventDefault();
        dismiss();
      }}
    >
      <div className="exception-top">
        <h2 id="exception-title" ref={heading} tabIndex={-1}>
          除外ルールの設定
        </h2>
        <Button variant="link" onClick={dismiss}>
          {success ? "閉じる" : "取消・元の結果に戻る"}
        </Button>
      </div>
      {!results && !success && !reviewing && (
        <p>
          {rule
            ? "「更新内容を確認」で必要な影響試算を自動で行います。内容を確認し「更新を確定」を押してください。"
            : "試算だけでは登録されません。"}
          確定後の通常点検から有効期間内に適用します。元の判定・計画停止・作業の可否は変わりません。
        </p>
      )}
      {error && <Alert variant="danger" title={error} isInline />}
      {busy && <p role="status">確認しています…</p>}
      {success && (
        <Alert variant="success" isInline title={success}>
          {rule
            ? "「閉じる」を押して一覧の版を確認してください。"
            : "「IAM と管理」→「チェックルールの管理」で管理できます。"}
          {openRules && (
            <Button variant="link" onClick={openRules}>
              登録済みルールを管理
            </Button>
          )}
        </Alert>
      )}
      {!data &&
        !busy &&
        !success &&
        (staleRows ? (
          <>
            <p>
              本人確認や再起動の後は、Checklist
              を更新して対象の行を選び直してください。機器への再接続はありません。
            </p>
            <Button onClick={dismiss}>Checklist を再読み込み</Button>
          </>
        ) : initialTargets ? (
          <Button onClick={dismiss}>閉じて対象と資料を選び直す</Button>
        ) : (
          <Button onClick={() => void loadRule()}>資料を再確認</Button>
        ))}
      {reviewing && main && (
        <RuleConfirmation
          root={base.split("/saved-results/")[0] + "/check-exceptions"}
          get={get}
          post={post}
          change={{
            action: rule?.action ?? "create",
            id: rule?.id ?? "",
            version: rule?.version ?? 0,
            reason,
            targets: groups.map((t, i) => {
              const segments = t.path.split("/");
              return {
                ident: decodeURIComponent(segments[segments.length - 5]),
                artifact: decodeURIComponent(segments[segments.length - 3]),
                preview: {
                  scope_id,
                  generation: t.data!.generation,
                  source: t.data!.source,
                  row_refs: i ? [] : origins,
                  draft: i
                    ? { ...draft, devices: t.ids, baseline: null }
                    : draft,
                  events: i || primary ? [] : seed.map((s) => s.ref),
                },
              };
            }),
          }}
          old={rule}
          back={() => {
            setReviewing(false);
            heading.current?.focus();
          }}
          done={(msg) => {
            clear("");
            setSuccess(msg);
            changed?.();
            dialog.current?.scrollTo(0, 0);
          }}
        />
      )}
      {picker && (
        <ExceptionTargets
          project={project}
          post={post}
          profile={draft.condition.profile ?? primary?.profile}
          original={groups.map((t) => ({
            path: t.path,
            ids: t.ids,
            fabric: t.data!.fabric!,
          }))}
          apply={useTargets}
          cancel={() => setPicker(false)}
        />
      )}
      {primary && main && !picker && step === "pick" && (
        <div className="exception-actions">
          <Button variant="secondary" onClick={() => setPicker(true)}>
            Project 内から選択
          </Button>
          {extras.length > 0 && (
            <label>
              条件を選ぶ Fabric
              <select
                value={path}
                disabled={busy}
                onChange={(e) => {
                  const items = [{ ...primary, data: main, ids }, ...extras];
                  useTargets([
                    items.find((t) => t.path === e.target.value)!,
                    ...items.filter((t) => t.path !== e.target.value),
                  ]);
                }}
              >
                {groups.map((t) => (
                  <option key={t.path} value={t.path}>
                    {t.data?.fabric}
                  </option>
                ))}
              </select>
            </label>
          )}
          <p>
            対象機器の {primary.profile}{" "}
            の事象から、全対象で共通に使う条件を選択します。
          </p>
        </div>
      )}
      {data && !picker && !reviewing && (!busy || editing) && (
        <fieldset disabled={busy}>
          {results && extras.length > 0 && main && (
            <section aria-label="Fabric 別の試算結果">
              <Title headingLevel="h4">Fabric 別の試算結果</Title>
              <p>
                それぞれの警告と明細を選んで確認してください。判定・件数は
                Fabric ごとに独立しています。
              </p>
              {[{ path: null, data: main, created }, ...extras].map((t) => (
                <Button
                  key={t.path ?? "primary"}
                  variant={active === t.path ? "primary" : "secondary"}
                  aria-pressed={active === t.path}
                  className="exception-result-switch"
                  onClick={() => {
                    if (t.path !== active)
                      void run("result", null, "", initialFocus, t.path);
                  }}
                >
                  {t.path === null && !primary ? "起案元　" : ""}Fabric{" "}
                  {t.data.fabric} ／ {new Date(t.created).toLocaleString()} ／{" "}
                  {t.data.risk} ／ 候補 {t.data.candidates} 事象・保留{" "}
                  {t.data.held_checks} 検査
                </Button>
              ))}
            </section>
          )}

          <p>
            {data.fabric && "Fabric " + data.fabric + " ／ "}元の検査{" "}
            {data.checks} 件・識別済み {data.events} 事象・計画停止で省略{" "}
            {data.skipped} 台・未実施記録 {data.unexecuted} 件
          </p>
          <Title headingLevel="h3">
            {editing
              ? "2　試算条件を編集"
              : results
                ? "3　影響試算の結果"
                : "1　事象を選択"}
          </Title>
          {editing ? (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                if (missing.length || busy) return;
                if (rule) {
                  setError("");
                  setReviewing(true);
                  dialog.current?.scrollTo(0, 0);
                } else void run("result");
              }}
            >
              <p>
                {draft.condition.profile} ／ {draft.condition.check_id} ／{" "}
                {rule
                  ? "版 " +
                    rule.version +
                    " の" +
                    ruleLabels[rule.action] +
                    " ／ 期間・理由を再確認してください"
                  : seed[0].whole_row
                    ? "検査行全体"
                    : "帯域使用率の個別事象"}
                <br />
                {primary
                  ? "試算資料　" + data.fabric
                  : "起案元　" + (seed[0]?.host ?? data.fabric)}
                （{new Date(created).toLocaleString()}）
                {seed.some((r) => r.detail !== seed[0].detail) && (
                  <strong>
                    　選択した詳細が異なります。先頭の詳細から編集し、一致範囲を確認してください。
                  </strong>
                )}
              </p>
              <div className="exception-grid">
                <label>
                  対象の判定
                  <select
                    value={result}
                    onChange={(e) => edit({ result: e.target.value })}
                  >
                    <option>FAIL</option>
                    <option>WARN</option>
                    <option value="both">FAIL と WARN</option>
                  </select>
                </label>
                <label>
                  一致方式
                  <select
                    value={mode}
                    onChange={(e) => edit({ mode: e.target.value })}
                  >
                    {Object.entries(modes).map(([v, l]) => (
                      <option key={v} value={v}>
                        {l}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <label>
                詳細（必須）
                <textarea
                  required
                  maxLength={2048}
                  aria-label="詳細（必須）"
                  value={term}
                  onChange={(e) => edit({ term: e.target.value })}
                />
              </label>
              <label>
                <input
                  type="checkbox"
                  checked={ignore_case}
                  onChange={(e) => edit({ ignore_case: e.target.checked })}
                />{" "}
                大文字・小文字を区別しない（文字列は英字のみ、式は Unicode）
              </label>
              <p>
                正規表現は 128
                文字以内の全体一致です。複合アラームでは同じ行のほかの異常も候補に含まれます。
              </p>
              <div className="exception-grid">
                {(["example", "counter"] as const).map((k, i) => (
                  <label key={k}>
                    {i ? "反例" : "一致例"}
                    <textarea
                      maxLength={2048}
                      value={form[k]}
                      onChange={(e) => edit({ [k]: e.target.value })}
                    />
                    {tested && highlight(form[k], tested[i])}
                  </label>
                ))}
              </div>
              <Button
                type="button"
                variant="secondary"
                onClick={() => void run("test")}
              >
                一致テスト
              </Button>
              {tested && broad && (
                <Alert
                  isInline
                  variant="danger"
                  title="Critical　全件に一致する可能性があります。"
                />
              )}
              <Button
                type="button"
                variant="secondary"
                onClick={() => setPicker(true)}
              >
                Project 内から選択
              </Button>
              {primary ? (
                <section className="exception-target">
                  <strong>
                    選択した機器と資料（
                    {groups.reduce((n, g) => n + g.ids.length, 0)} 件）
                  </strong>
                  {groups.map((t) => (
                    <details key={t.path}>
                      <summary>
                        Fabric {t.data?.fabric} ／ {t.ids.length} 台 ／{" "}
                        {new Date(
                          t.path === path
                            ? created
                            : extras.find((x) => x.path === t.path)!.created,
                        ).toLocaleString()}
                      </summary>
                      {t.data?.devices
                        .filter((d) => t.ids.includes(d.id))
                        .map((d) => (
                          <p key={d.id}>
                            {d.host}（{d.id}）
                          </p>
                        ))}
                    </details>
                  ))}
                </section>
              ) : (
                <>
                  <div className="exception-target">
                    <strong>起案元　Fabric {data.fabric || "未指定"}</strong>
                    <DevicePicker data={data} ids={ids} setIds={setIds} />
                  </div>
                  <Title headingLevel="h4">別 Fabric を追加</Title>
                  <small>
                    同じ Project
                    の閲覧範囲内にある通常点検を使います。対象が見つからない場合は画面上部の機器範囲を確認してください。試算は
                    Fabric ごとに行います。
                  </small>
                  <div className="exception-actions">
                    {sources(base, created, siblings)
                      .filter(
                        (s) => s.path !== path && s.fabric !== data.fabric,
                      )
                      .map(addButton)}
                    {(!saved.length || next) && (
                      <Button
                        type="button"
                        variant="link"
                        onClick={() => void loadTargets("list")}
                      >
                        {next
                          ? "保存結果をさらに読み込む"
                          : "別の保存結果から探す"}
                      </Button>
                    )}
                  </div>
                  {saved.length > 0 && (
                    <label>
                      追加先の保存結果
                      <select
                        value={job}
                        onChange={(e) =>
                          void loadTargets("job", e.target.value)
                        }
                      >
                        <option value="">選択してください</option>
                        {saved.map((v) => (
                          <option key={v.id} value={v.id}>
                            {new Date(v.created_at).toLocaleString()} ／{" "}
                            {v.inspection_fabrics.join("、")} ／{" "}
                            {v.target_count} 台 ／ {v.id.slice(0, 8)}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                  <div className="exception-actions">
                    {options.map(addButton)}
                  </div>
                  {notice && <p role="status">{notice}</p>}
                  {extras.map((t) => (
                    <div key={t.path} className="exception-target">
                      <div className="exception-actions">
                        <strong>
                          Fabric {t.fabric} ／{" "}
                          {new Date(t.created).toLocaleString()}
                        </strong>
                        <Button
                          type="button"
                          variant="link"
                          onClick={() => {
                            setExtras(extras.filter((x) => x !== t));
                            setNotice("");
                          }}
                        >
                          Fabric {t.fabric} を外す
                        </Button>
                      </div>
                      <DevicePicker
                        data={t.data}
                        ids={t.ids}
                        setIds={(value) =>
                          setExtras(
                            extras.map((x) =>
                              x === t ? { ...x, ids: value } : x,
                            ),
                          )
                        }
                      />
                    </div>
                  ))}
                </>
              )}
              {extras.length > 0 && (
                <p>
                  各 Fabric に同じ条件を使います。
                  {primary
                    ? "資料の変更後は過去比較を行いません。"
                    : "過去との比較は起案元のみです。"}
                  {!rule && "即時開始は各資料の確認時刻が基準です。"}
                </p>
              )}
              <label>
                理由（必須・秘密値は入力不可）
                <input
                  value={reason}
                  maxLength={150}
                  required
                  onChange={(e) => edit({ reason: e.target.value })}
                />
              </label>
              <div className="exception-grid">
                <label>
                  チケット番号（任意）
                  <input
                    maxLength={80}
                    value={ticket}
                    onChange={(e) => edit({ ticket: e.target.value })}
                  />
                </label>
                <label>
                  地域
                  <input
                    required
                    value={zone}
                    onChange={(e) => edit({ zone: e.target.value })}
                  />
                </label>
                {!rule && (
                  <label>
                    開始
                    <select
                      value={scheduled ? "at" : "now"}
                      onChange={(e) =>
                        edit({ scheduled: e.target.value === "at" })
                      }
                    >
                      <option value="now">即時（仮）</option>
                      <option value="at">日時指定</option>
                    </select>
                  </label>
                )}
                {scheduled && (
                  <label>
                    開始日時
                    <input
                      required
                      type="datetime-local"
                      step="1"
                      value={start}
                      onChange={(e) => edit({ start: e.target.value })}
                    />
                  </label>
                )}
                <label>
                  適用期間
                  <select
                    value={kind}
                    onChange={(e) => edit({ kind: e.target.value, end: "" })}
                  >
                    {Object.entries(periods).map(([v, l]) => (
                      <option key={v} value={v}>
                        {l}
                      </option>
                    ))}
                  </select>
                </label>
                {kind !== "unlimited" && (
                  <label>
                    {kind === "days" ? "日数（1～3650）" : "終了"}
                    <input
                      required
                      type={
                        kind === "days"
                          ? "number"
                          : kind === "date"
                            ? "date"
                            : "datetime-local"
                      }
                      min={kind === "days" ? 1 : undefined}
                      max={kind === "days" ? 3650 : undefined}
                      value={end}
                      onChange={(e) => edit({ end: e.target.value })}
                    />
                  </label>
                )}
                <label>
                  見直し日（任意）
                  <input
                    type="date"
                    value={review}
                    onChange={(e) => edit({ review: e.target.value })}
                  />
                </label>
              </div>
              {rule && (
                <p>
                  開始日時は登録済みの値です。日数はこの開始日時から数えます。
                </p>
              )}
              <Title headingLevel="h4">詳細の変化を確認</Title>
              <p>
                過去の通常点検を選ぶと、同じ機器と検査の一致状況を比較します。指定しない場合は今回の結果だけを試算します。
              </p>
              <div className="exception-grid">
                <label>
                  比較元（任意）
                  <select
                    value={baseline?.ident || ""}
                    onChange={(e) => void compare(e.target.value)}
                  >
                    <option value="">比較しない</option>
                    {prior.map((item) => (
                      <option key={item.id} value={item.id}>
                        {new Date(item.created_at).toLocaleString()} ／{" "}
                        {item.id.slice(0, 8)}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  詳細が変化した場合
                  <select
                    value={form.on_change}
                    onChange={(e) => edit({ on_change: e.target.value })}
                  >
                    <option value="hold">保留して要確認に戻す（推奨）</option>
                    <option value="warn">候補に含めて警告する</option>
                    <option value="continue">候補に含める</option>
                  </select>
                </label>
              </div>
              {compareNote && <p role="status">{compareNote}</p>}
              {!primary && (!prior.length || more) && (
                <Button
                  type="button"
                  variant="link"
                  onClick={() => void compare()}
                >
                  {more ? "比較元をさらに読み込む" : "過去の通常点検を読み込む"}
                </Button>
              )}
              <div
                className={
                  rule
                    ? "exception-actions exception-update"
                    : "exception-actions"
                }
              >
                <Button
                  type="submit"
                  aria-describedby="exception-next-step"
                  isDisabled={missing.length > 0}
                >
                  {rule ? "更新内容を確認" : "影響を試算"}
                </Button>
                {rule && (
                  <Button
                    type="button"
                    variant="secondary"
                    isDisabled={missing.length > 0}
                    onClick={(event) => {
                      if (event.currentTarget.closest("form")?.reportValidity())
                        void run("result");
                    }}
                  >
                    影響を試算
                  </Button>
                )}
                <small role="status" id="exception-next-step">
                  {missing.length
                    ? "未入力・未選択の項目　" + missing.join("、")
                    : rule && "事前の試算は任意です。"}
                </small>
                {!rule && !primary && (
                  <Button
                    type="button"
                    variant="link"
                    onClick={() => void run("pick")}
                  >
                    事象を選び直す
                  </Button>
                )}
              </div>
            </form>
          ) : (
            <>
              {results && data.period ? (
                <div role="status">
                  <Alert
                    isInline
                    variant={
                      {
                        Low: "info",
                        Medium: "warning",
                        High: "warning",
                        Critical: "danger",
                      }[data.risk] as "info" | "warning" | "danger"
                    }
                    title={"警告レベル　" + data.risk}
                  >
                    {data.warnings.length > 0 ? (
                      <ul>
                        {data.warnings.map((w) => (
                          <li key={w}>{w}</li>
                        ))}
                      </ul>
                    ) : (
                      "選択した条件と対象を確認してください。"
                    )}
                  </Alert>
                  {!rule && ["High", "Critical"].includes(data.risk) && (
                    <label>
                      <input
                        type="checkbox"
                        checked={checkedRisk}
                        onChange={(e) =>
                          setConfirmed(
                            e.target.checked
                              ? [...confirmed, riskKey]
                              : confirmed.filter((key) => key !== riskKey),
                          )
                        }
                      />
                      警告と一致範囲を確認しました（この試算のみ）
                      <strong>
                        {checkedRisk ? "　確認済み" : "　確認待ち"}
                      </strong>
                    </label>
                  )}
                  <p>
                    <strong>
                      候補 {data.candidates} 事象 ／ 保留 {data.held_checks}{" "}
                      検査
                    </strong>
                    {" ／ "}対象 {selectedIds.length} 台のうち候補あり{" "}
                    {data.devices.filter((d) => d.candidates > 0).length} 台
                  </p>
                  {baseline && !extra ? (
                    <p>
                      比較元　
                      {new Date(
                        prior.find(
                          (item) => item.id === baseline.ident,
                        )!.created_at,
                      ).toLocaleString()}
                      <br />
                      初回一致 {data.first_matches} 件 ／ 詳細変化{" "}
                      {data.changed} 件 ／ 比較不能 {data.incomparable} 件<br />
                      初回一致は選択した 2
                      件の間で新しく一致したものです。比較不能は保留します。
                      詳細変化時は{" "}
                      {
                        (
                          {
                            hold: "保留",
                            warn: "警告付きで候補に含める",
                            continue: "候補に含める",
                          } as Record<string, string>
                        )[form.on_change]
                      }
                      。
                    </p>
                  ) : null}
                  {data.all_matched && (
                    <Alert
                      isInline
                      variant="warning"
                      title="すべて除外・要確認"
                    />
                  )}
                  <details>
                    <summary>
                      {draft.condition.check_id} ／{" "}
                      {result === "both" ? "FAIL と WARN" : result} ／{" "}
                      {modes[mode as keyof typeof modes]}
                      {" ／ "}
                      {
                        {
                          active: "期間内",
                          scheduled: "開始待ち",
                          expired: "期間終了",
                        }[data.period.state]
                      }
                      （{zone}）{data.period.review_due && " ／ 見直し期日到来"}
                    </summary>
                    <p>
                      {draft.condition.profile} ／ <code>{term}</code>
                    </p>
                    <p>
                      開始 {displayInstant(data.period.start, zone)}
                      <br />
                      終了{" "}
                      {data.period.end
                        ? displayInstant(data.period.end, zone)
                        : "無期限"}
                    </p>
                  </details>
                  {!rule && pending.length > 0 && (
                    <p>
                      警告の確認が必要です。対象 Fabric　
                      {pending.map((t) => t.data?.fabric).join("、")}
                    </p>
                  )}
                  <div className="exception-actions">
                    <Button
                      isDisabled={!rule && !!pending.length}
                      onClick={() => setReviewing(true)}
                    >
                      {rule ? "更新内容を確認" : "登録内容を確認"}
                    </Button>
                    <Button
                      variant="secondary"
                      onClick={() => {
                        setActive(null);
                        setStep("edit");
                        heading.current?.focus();
                      }}
                    >
                      条件を見直す
                    </Button>
                    {groups.some((t) => matching(t).length < t.ids.length) && (
                      <Button
                        variant="link"
                        isDisabled={!groups.some((t) => matching(t).length)}
                        onClick={() => {
                          const next = extras
                            .map((t) => ({
                              ...t,
                              profile: draft.condition.profile,
                              ids: matching(t),
                            }))
                            .filter((t) => t.ids.length);
                          const first = matching(groups[0]);
                          if (first.length) {
                            setIds(first);
                            setExtras(next);
                          } else useTargets(next);
                          setActive(null);
                          setStep("edit");
                          setConfirmed([]);
                          heading.current?.focus();
                        }}
                      >
                        候補のある機器だけに絞って編集
                      </Button>
                    )}
                  </div>
                </div>
              ) : (
                <p>
                  FAIL・WARN から対象を選んでください。同じ
                  Profile・チェックは複数選べます。検査行全体を対象にする場合は、ほかの異常も一致しないか確認してください。
                </p>
              )}
              <form
                className={
                  results
                    ? "exception-actions exception-filters"
                    : "exception-actions"
                }
                onSubmit={(e) => {
                  e.preventDefault();
                  void run(results ? "result" : "pick", null, query);
                }}
              >
                {results && (
                  <label>
                    試算明細の絞り込み
                    <select
                      value={focus}
                      onChange={(e) =>
                        void run(
                          "result",
                          null,
                          appliedQuery.current,
                          e.target.value,
                        )
                      }
                    >
                      <option value="all">すべて</option>
                      <option value="hits">条件一致（保留を含む）</option>
                      <option value="candidate">除外候補</option>
                      <option value="remaining">候補外（保留を除く）</option>
                      <option value="held">保留</option>
                      {baseline && (
                        <>
                          <option value="first">初回一致</option>
                          <option value="changed">詳細変化</option>
                          <option value="unknown">比較不能</option>
                        </>
                      )}
                    </select>
                  </label>
                )}
                <label>
                  機器・検査・詳細を検索
                  <input
                    type="search"
                    maxLength={100}
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                  />
                </label>
                <Button type="submit" variant="secondary">
                  検索
                </Button>
                {!results && (
                  <Button
                    type="button"
                    isDisabled={!seed.length}
                    onClick={() => begin(seed)}
                  >
                    条件を設定（{seed.length} 件）
                  </Button>
                )}
              </form>
              {!results && seed.length > 0 && (
                <p>
                  選択中　{seed[0].severity}　{seed[0].detail}
                  <Button variant="link" onClick={() => setSeed([])}>
                    選択を解除
                  </Button>
                </p>
              )}
              <p>
                {data.matched} 件 ／ {data.page + 1} ページ　確認期限{" "}
                {new Date(expiry * 1000).toLocaleTimeString()}
              </p>
              {!data.matched &&
                (results && !data.hits && focus === initialFocus ? (
                  <p>
                    条件に一致する事象はありません。「すべて」で元の判定も確認できます。
                  </p>
                ) : (
                  <p>
                    該当する明細がありません。絞り込みや検索条件を確認してください。
                  </p>
                ))}
              {data.rows.map((r) => (
                <article
                  key={r.ref}
                  className={results ? "exception-match" : undefined}
                >
                  <strong>
                    {r.host}
                    {(!results ||
                      r.profile !== draft.condition.profile ||
                      r.check_id !== draft.condition.check_id) && (
                      <>
                        {" "}
                        ／ {r.profile} ／ {r.check_id}
                      </>
                    )}
                    {(!results || r.original !== r.severity) && (
                      <> ／ 元 {r.original}</>
                    )}
                  </strong>
                  {r.detail && (
                    <p>
                      {r.severity}　{r.whole_row && "検査行全体　"}
                      {r.detail}
                      {r.seconds && "（" + r.seconds + " 秒）"}
                    </p>
                  )}
                  {r.comparison !== "none" && (
                    <p>
                      <strong>
                        {
                          {
                            same: "同一",
                            changed: "詳細変化",
                            first: "初回一致",
                            unknown: "比較不能",
                          }[r.comparison]
                        }
                      </strong>
                      {r.previous_detail && r.comparison !== "same" && (
                        <>比較元　{r.previous_detail}</>
                      )}
                    </p>
                  )}
                  {r.thresholds && (
                    <small>
                      WARN {r.thresholds[1]}%・FAIL {r.thresholds[2]}%　観測{" "}
                      {r.observed || "未確認"}
                    </small>
                  )}
                  {r.reason ? (
                    <p>保留　{r.reason}</p>
                  ) : results ? (
                    <strong className="exception-status">
                      {labels[r.state]}
                    </strong>
                  ) : (
                    <label>
                      <input
                        type="checkbox"
                        checked={seed.some((s) => s.ref === r.ref)}
                        disabled={
                          (!!primary &&
                            (!ids.includes(r.device ?? "") ||
                              primary.profile !== r.profile)) ||
                          (!!seed.length && keyOf(seed[0]) !== keyOf(r))
                        }
                        onChange={(e) =>
                          setSeed(
                            e.target.checked
                              ? [...seed, r]
                              : seed.filter((s) => s.ref !== r.ref),
                          )
                        }
                      />{" "}
                      この事象を選択
                    </label>
                  )}
                  {!extra && !primary && (
                    <Button variant="link" onClick={() => close(r.position)}>
                      元の検査と根拠へ
                    </Button>
                  )}
                </article>
              ))}
              {(data.previous_cursor || data.next_cursor) && (
                <div className="exception-actions">
                  {[data.previous_cursor, data.next_cursor].map((cur, i) => (
                    <Button
                      key={i}
                      variant="secondary"
                      isDisabled={!cur}
                      onClick={() =>
                        void run(
                          results ? "result" : "pick",
                          cur,
                          appliedQuery.current,
                        )
                      }
                    >
                      {i ? "次のページ" : "前のページ"}
                    </Button>
                  ))}
                </div>
              )}
              {results && (
                <details>
                  <summary>除外後の集計を確認</summary>
                  <p>
                    条件一致 {data.hits} 件 ／ 残る {data.remaining} 事象 ／
                    要対応 {data.remaining_checks}{" "}
                    検査（保留を含む）。対象期間内と仮定した試算です。PASS
                    には加算しません。
                  </p>
                </details>
              )}
            </>
          )}
        </fieldset>
      )}
    </dialog>
  );
}
