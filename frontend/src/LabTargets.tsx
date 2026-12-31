import React, { useMemo, useRef, useState } from "react";
import { Alert, Button } from "@patternfly/react-core";
import { TopologyCanvas } from "./TopologyCanvas";

type Pair = [string, string];
export type LabDiagram = {
  model: any;
  records: Record<string, string>;
  observations: Record<string, { config: string | null; lldp: string | null }>;
  message: string;
  missing_config: string[];
  missing_lldp: string[];
  unresolved: string[];
  links: Pair[];
  pairs: Pair[];
};
type Host = {
  hostname: string;
  site: string;
  fabric_ids: string[];
  role: string;
};
type Group = { id: string; name: string; source: string; hosts: string[] };
const PAGE_SIZE = 50;

function Batch({
  label,
  hosts,
  selected,
  set,
}: {
  label: string;
  hosts: string[];
  selected: Set<string>;
  set: (hosts: string[], enabled: boolean) => void;
}) {
  const count = hosts.filter((h) => selected.has(h)).length;
  const mixed = count > 0 && count < hosts.length;
  return (
    <div className="lab-target-batch">
      <label>
        <input
          type="checkbox"
          disabled={!hosts.length}
          ref={(input) => {
            if (input) input.indeterminate = mixed;
          }}
          checked={!!hosts.length && count === hosts.length}
          onChange={(e) => set(hosts, e.target.checked)}
        />
        {label}（{count}/{hosts.length}）
      </label>
      {mixed && (
        <Button
          variant="link"
          onClick={() => set(hosts, false)}
          aria-label={label + " を解除"}
        >
          解除
        </Button>
      )}
    </div>
  );
}

type Point = { x: number; y: number };
function Range({ apply }: { apply: (hosts: string[]) => void }) {
  const start = useRef<Point | null>(null);
  const [box, setBox] = useState<React.CSSProperties>({});
  function clear() {
    start.current = null;
    setBox({});
  }
  return (
    <div
      className="lab-target-range"
      aria-hidden="true"
      onPointerDown={(e) => {
        if (!e.isPrimary || e.button !== 0) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        start.current = { x: e.clientX, y: e.clientY };
      }}
      onPointerMove={(e) => {
        const p = start.current;
        if (!p || !e.isPrimary) return;
        const bounds = e.currentTarget.getBoundingClientRect();
        setBox({
          left: Math.min(p.x, e.clientX) - bounds.left,
          top: Math.min(p.y, e.clientY) - bounds.top,
          width: Math.abs(e.clientX - p.x),
          height: Math.abs(e.clientY - p.y),
        });
      }}
      onPointerCancel={clear}
      onLostPointerCapture={clear}
      onPointerUp={(e) => {
        const p = start.current;
        if (!p || !e.isPrimary) return;
        const view = e.currentTarget.getBoundingClientRect();
        const hosts: string[] = [];
        // Screen coordinates include the current pan, zoom and parent group transforms.
        e.currentTarget.parentElement
          ?.querySelectorAll<HTMLElement>("[data-lab-device]")
          .forEach((el) => {
            const r = el.getBoundingClientRect(),
              x = r.left + r.width / 2,
              y = r.top + r.height / 2;
            if (
              x >= view.left &&
              x <= view.right &&
              y >= view.top &&
              y <= view.bottom &&
              x >= Math.min(p.x, e.clientX) &&
              x <= Math.max(p.x, e.clientX) &&
              y >= Math.min(p.y, e.clientY) &&
              y <= Math.max(p.y, e.clientY)
            )
              hosts.push(el.dataset.labDevice!);
          });
        clear();
        apply(hosts);
      }}
    >
      {box.width !== undefined && <div style={box} />}
    </div>
  );
}

export const minuteMs = 60_000;

export function acquisitionSpan(ms: number) {
  if (ms < 1000) return "1 秒未満";
  const parts = [];
  for (const [unit, label] of [
    [86400000, "日"],
    [3600000, "時間"],
    [minuteMs, "分"],
    [1000, "秒"],
  ] as const) {
    const count = Math.floor(ms / unit);
    if (count) parts.push(count + " " + label);
    ms %= unit;
    if (parts.length === 2) break;
  }
  return parts.join(" ") + (ms ? "以上" : "");
}

function Observations({
  rows,
  diagram,
  active,
}: {
  rows: Host[];
  diagram: LabDiagram;
  active: Set<string>;
}) {
  const sites = new Map<
    string,
    { count: number; config: number[]; lldp: number[] }
  >();
  const all: number[] = [];
  for (const row of rows) {
    if (!active.has(row.hostname)) continue;
    const name = row.site && row.site !== "UNKNOWN" ? row.site : "未所属";
    if (!sites.has(name)) sites.set(name, { count: 0, config: [], lldp: [] });
    const site = sites.get(name)!;
    site.count++;
    for (const kind of ["config", "lldp"] as const) {
      const value = diagram.observations[row.hostname]?.[kind];
      if (!value) continue;
      const time = Date.parse(value);
      if (Number.isFinite(time)) {
        site[kind].push(time);
        all.push(time);
      }
    }
  }
  const stamp = (time: number) =>
    new Date(time).toISOString().slice(0, 19).replace("T", " ");
  function range(times: number[]) {
    if (!times.length) return "未取得";
    const start = Math.min(...times),
      end = Math.max(...times);
    return stamp(start) + (start === end ? "" : " ～ " + stamp(end));
  }
  const counts = (kind: "config" | "lldp") =>
    [...sites.values()].reduce((sum, s) => sum + s[kind].length, 0);
  const span = all.length ? Math.max(...all) - Math.min(...all) : 0;
  return (
    <div className="lab-observations">
      <div className="lab-actions">
        <strong>選択 {active.size} 台</strong>
        <span>
          Config {counts("config")}/{active.size}
        </span>
        <span>
          LLDP {counts("lldp")}/{active.size}
        </span>
        {span > 0 && (
          <span>
            取得時刻の幅　{acquisitionSpan(span)}
            {span >= minuteMs && "。結線と対向を確認してください。"}
          </span>
        )}
      </div>
      {active.size > 0 && (
        <div style={{ overflow: "auto", maxHeight: "11rem" }}>
          <table className="account-table" aria-label="Site 別の取得日時">
            <thead>
              <tr>
                <th>Site</th>
                <th>台数</th>
                <th>Config 取得日時（UTC）</th>
                <th>LLDP 取得日時（UTC）</th>
              </tr>
            </thead>
            <tbody>
              {Array.from(sites, ([name, s]) => (
                <tr key={name}>
                  <th scope="row">{name}</th>
                  <td>{s.count}</td>
                  <td>{range(s.config)}</td>
                  <td>{range(s.lldp)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export function LabTargets({
  rows,
  ids,
  groups,
  fabrics,
  selected,
  change,
  diagram,
  loading,
  error,
  refresh,
  enabled,
  prompt,
  listOnly,
  toggleDiagram,
  locked,
  packaged = false,
}: {
  packaged?: boolean;
  rows: Host[];
  ids: Record<string, string>;
  groups: Group[];
  fabrics: { id: string; name: string }[];
  selected: string[];
  change: (hosts: string[]) => void;
  diagram: LabDiagram | null;
  loading: boolean;
  error: string;
  refresh: () => void;
  enabled: boolean;
  prompt: string;
  listOnly: boolean;
  toggleDiagram: () => void;
  locked: boolean;
}) {
  const panel = useRef<HTMLDivElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [expandError, setExpandError] = useState(false);
  React.useEffect(() => {
    const changed = () =>
      setExpanded(
        !!panel.current && document.fullscreenElement === panel.current,
      );
    document.addEventListener("fullscreenchange", changed);
    return () => document.removeEventListener("fullscreenchange", changed);
  }, []);
  const [query, search] = useState(""),
    [prefix, matchPrefix] = useState(false);
  const [page, move] = useState(0),
    [tool, choose] = useState("pan");
  const [undo, remember] = useState<string[] | null>(null);
  const active = useMemo(() => new Set(selected), [selected]);
  const words = query
    .toLowerCase()
    .split(/[\s,、]+/)
    .filter(Boolean);
  const visible = rows.filter(
    (r) =>
      !words.length ||
      words.some((w) =>
        prefix
          ? r.hostname.toLowerCase().startsWith(w)
          : r.hostname.toLowerCase().includes(w),
      ),
  );
  const matching = new Set(visible.map((r) => r.hostname));
  const outside = selected.filter((n) => !matching.has(n)).length;
  const hits = selected.length - outside;
  function set(hosts: string[], enabled: boolean) {
    if (locked) return;
    const targets = new Set(active);
    for (const host of hosts)
      if (matching.has(host)) {
        if (enabled) targets.add(host);
        else targets.delete(host);
      }
    if (targets.size === active.size) return;
    remember(selected);
    change(rows.filter((r) => targets.has(r.hostname)).map((r) => r.hostname));
  }
  const groupsByType = new Map<string, Map<string, string[]>>();
  function add(type: string, name: string, hosts: string[]) {
    if (!groupsByType.has(type)) groupsByType.set(type, new Map());
    const items = groupsByType.get(type)!;
    if (!items.has(name)) items.set(name, []);
    items.get(name)!.push(...hosts);
  }
  const assigned = new Set<string>();
  const counts = new Map<string, number>();
  for (const g of groups) counts.set(g.name, (counts.get(g.name) || 0) + 1);
  for (const g of groups) {
    const label = counts.get(g.name)! > 1 ? g.name + " ／ " + g.source : g.name;
    const hosts = g.hosts.filter((n) => matching.has(n));
    for (const name of hosts) assigned.add(name);
    if (hosts.length) add("デバイスグループ", label, hosts);
  }
  const allowed = new Map(fabrics.map((f) => [f.id, f.name]));
  for (const r of visible) {
    add("Site", r.site && r.site !== "UNKNOWN" ? r.site : "未所属", [
      r.hostname,
    ]);
    add("ロール", r.role && r.role !== "UNKNOWN" ? r.role : "未所属", [
      r.hostname,
    ]);
    const owned = r.fabric_ids.filter((id) => allowed.has(id));
    for (const id of owned)
      add("Fabric", allowed.get(id) + " (" + id + ")", [r.hostname]);
    if (!owned.length) add("Fabric", "未所属", [r.hostname]);
    if (groups.length && !assigned.has(r.hostname))
      add("デバイスグループ", "未所属", [r.hostname]);
  }
  const model = listOnly ? null : diagram?.model;
  const drawn = new Set<string>();
  const display = model && {
    ...model,
    nodes: model.nodes.map((node: any) => {
      const name = node.data.hostname;
      if (node.data.kind === "group")
        return {
          ...node,
          data: { ...node.data, labGroup: node.parentId ? "role" : "outer" },
        };
      if (node.data.kind !== "device") return node;
      drawn.add(name);
      return {
        ...node,
        data: {
          ...node.data,
          missingConfig: diagram!.missing_config.includes(name),
          picked: active.has(name),
          matched: matching.has(name),
        },
      };
    }),
  };
  const absent = selected.filter((n) => !drawn.has(n));
  const crossing = ([a, b]: Pair) => active.has(a) !== active.has(b);
  const warnings: [string, string[]][] = diagram
    ? [
        [
          "Config 不足・作成保留",
          diagram.missing_config.filter((n) => active.has(n)),
        ],
        [
          "LLDP なし（Config で生成可能）",
          diagram.missing_lldp.filter((n) => active.has(n)),
        ],
        ["対向未解決", diagram.unresolved.filter((n) => active.has(n))],
        [
          "選択境界のリンク",
          diagram.links.filter(crossing).map((pair) => pair.join(" ↔ ")),
        ],
        [
          "vPC ペアの片側",
          diagram.pairs.filter(crossing).map((pair) => pair.join(" ↔ ")),
        ],
        ["図にない選択機器", model ? absent : []],
      ]
    : [];
  return (
    <fieldset className="lab-targets">
      <legend>{packaged ? "生成する機器" : "対象機器"}</legend>
      <div className="lab-actions">
        <label>
          機器名で絞り込み
          <input
            id="lab-target-query"
            type="search"
            value={query}
            placeholder="例　adc bdc"
            onChange={(e) => {
              search(e.target.value);
              move(0);
            }}
          />
        </label>
        <label>
          <input
            type="checkbox"
            checked={prefix}
            onChange={(e) => {
              matchPrefix(e.target.checked);
              move(0);
            }}
          />
          前方一致
        </label>
        <Button
          variant="secondary"
          isDisabled={!matching.size || hits === matching.size}
          onClick={() => set([...matching], true)}
        >
          一致を追加
        </Button>
        <Button
          variant="secondary"
          isDisabled={!hits}
          onClick={() => set([...matching], false)}
        >
          一致を解除
        </Button>
        <Button
          variant="link"
          isDisabled={!undo}
          onClick={() => {
            if (undo) change(undo);
            remember(null);
          }}
        >
          1 操作戻す
        </Button>
      </div>
      <p role="status">
        選択 {selected.length} / {rows.length} 台　一致 {matching.size}{" "}
        台　絞り込み外の選択 {outside} 台{"　"}
        {model
          ? `図にない選択 ${absent.length} 台`
          : loading
            ? "構成図を作成中"
            : "構成図未生成"}
      </p>
      <p>
        空白で区切ると、いずれかの語に一致した機器を表示します。一括操作は全ページの一致機器に適用します。
      </p>
      <div className="lab-target-groups">
        {Array.from(groupsByType, ([type, items]) => (
          <details key={type}>
            <summary>
              {type}（{items.size}）
            </summary>
            {Array.from(items, ([name, hosts]) => (
              <Batch
                key={name}
                label={name}
                hosts={[...new Set(hosts)]}
                selected={active}
                set={set}
              />
            ))}
          </details>
        ))}
      </div>
      <div className="lab-target-grid">
        <div>
          <h3>機器一覧</h3>
          <label>
            <input
              id="evidence-all"
              type="checkbox"
              disabled={!matching.size}
              ref={(el) => {
                if (el) el.indeterminate = hits > 0 && hits < matching.size;
              }}
              checked={!!hits && hits === matching.size}
              onChange={(e) => set([...matching], e.target.checked)}
            />
            {words.length ? "一致をすべて選択" : "すべて選択"}
          </label>
          <div className="lab-target-list">
            {!matching.size && <p>一致する機器がありません。</p>}
            {visible.slice(page, page + PAGE_SIZE).map((r) => (
              <label key={ids[r.hostname] || r.hostname}>
                <input
                  type="checkbox"
                  checked={active.has(r.hostname)}
                  onChange={(e) => set([r.hostname], e.target.checked)}
                />
                {r.hostname}
              </label>
            ))}
          </div>
          {visible.length > PAGE_SIZE && (
            <div className="lab-actions">
              <Button
                variant="link"
                isDisabled={page === 0}
                onClick={() => move(page - PAGE_SIZE)}
              >
                前へ
              </Button>
              {page / PAGE_SIZE + 1} / {Math.ceil(visible.length / PAGE_SIZE)}
              <Button
                variant="link"
                isDisabled={page + PAGE_SIZE >= visible.length}
                onClick={() => move(page + PAGE_SIZE)}
              >
                次へ
              </Button>
            </div>
          )}
        </div>
        <div className="lab-target-diagram" ref={panel}>
          <div className="lab-actions">
            <h3>構成図</h3>
            <label hidden={expanded}>
              <input
                type="checkbox"
                checked={listOnly}
                onChange={toggleDiagram}
              />
              一覧のみで選択
            </label>
            {!listOnly && !packaged && (
              <Button
                variant="secondary"
                isDisabled={!enabled || loading}
                onClick={refresh}
              >
                構成図を更新
              </Button>
            )}
            {display && (
              <label>
                図の操作
                <select value={tool} onChange={(e) => choose(e.target.value)}>
                  <option value="pan">移動・機器をクリック</option>
                  <option value="add">矩形で追加</option>
                  <option value="remove">矩形で解除</option>
                </select>
              </label>
            )}
            {(expanded || (display && document.fullscreenEnabled)) && (
              <Button
                variant="link"
                onClick={async () => {
                  setExpandError(false);
                  try {
                    if (expanded) await document.exitFullscreen();
                    else await panel.current?.requestFullscreen();
                  } catch {
                    setExpandError(true);
                  }
                }}
              >
                {expanded ? "全画面を終了" : "全画面表示"}
              </Button>
            )}
          </div>
          {expandError && <p>全画面表示を切り替えられませんでした。</p>}
          {diagram && !packaged && (
            <Observations rows={rows} diagram={diagram} active={active} />
          )}
          {!listOnly && !enabled && (
            <div className="lab-empty-diagram">
              <svg
                width="48"
                height="40"
                viewBox="0 0 48 40"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                aria-hidden="true"
              >
                <rect x="16" y="2" width="16" height="10" rx="2" />
                <path d="M24 12V20H9V28M24 20H39V28" />
                <rect x="1" y="28" width="16" height="10" rx="2" />
                <rect x="31" y="28" width="16" height="10" rx="2" />
              </svg>
              <p>{prompt}</p>
            </div>
          )}
          {loading && <p role="status">保存資料から構成図を作成中…</p>}
          {(error || diagram?.message) && (
            <Alert
              isInline
              variant="warning"
              title={error || diagram?.message || ""}
            />
          )}
          {display && (
            <div className="lab-target-canvas">
              <TopologyCanvas
                key={String(expanded)}
                model={display}
                onHost={(n) => set([n], !active.has(n))}
              />
              {tool !== "pan" && (
                <Range apply={(names) => set(names, tool === "add")} />
              )}
            </div>
          )}
        </div>
      </div>
      {!!display && (
        <p>
          ✓
          と青枠が選択済み、薄い表示は絞り込み外です。実線は確定、破線は候補です。
        </p>
      )}
      {warnings
        .filter(([, items]) => items.length > 0)
        .map(([name, items]) => (
          <details key={name} open={name.includes("保留")}>
            <summary>
              {name}（{items.length}）
            </summary>
            {items.join("、")}
          </details>
        ))}
    </fieldset>
  );
}
