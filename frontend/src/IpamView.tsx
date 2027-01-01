import React, { useState, useRef } from "react";
import { cidrBound } from "./LabNetworkInput";
import {
  Access,
  View,
  Layer,
  Space,
  Member,
  Segment,
  Settings,
  Request,
  layers,
  listLengths,
  hierarchy,
  memberLabel,
  vniLabel,
  stamp,
} from "./ipamModel";
import {
  Progress,
  Dialog,
  ExportForm,
  HierarchyForm,
  useExport,
} from "./IpamControls";
import { Blocks, Tree, SegmentRows, Grouping } from "./IpamBlocks";
import { Hosts, initial, Position } from "./IpamHosts";
import "./ipam.css";

type Props = {
  view: View;
  project: string;
  scope: string;
  request: Request;
  reload: () => void;
  sharing: (members: Member[]) => React.ReactNode;
};
export function IpamView(props: Props) {
  const base = "projects/" + props.project + "/allocations/ipam";
  return (
    <Workspace
      key={props.view.user}
      a={{ ...props, base }}
      sharing={props.sharing}
    />
  );
}
type Search = { query: string; fabric: string; af: number };
type Prefs = {
  personal: Settings;
  filters: Record<string, Search[]>;
  columns: Record<string, { width: number; pin: boolean }>;
};
function preferences(id: string): Prefs {
  const empty = { personal: {}, filters: {}, columns: {} };
  try {
    const p = JSON.parse(localStorage.getItem(id) || "null");
    if (
      p?.personal &&
      p.filters &&
      p.columns &&
      [p.personal, p.filters, p.columns].every(
        (v) => typeof v === "object" && !Array.isArray(v),
      ) &&
      Object.values(p.filters).every(
        (rows) =>
          Array.isArray(rows) &&
          rows.length <= 12 &&
          rows.every(
            (r) =>
              typeof r?.query === "string" &&
              r.query.length <= 128 &&
              typeof r.fabric === "string" &&
              [4, 6].includes(r.af),
          ),
      ) &&
      Object.values(p.columns as Prefs["columns"]).every(
        (c) =>
          typeof c?.pin === "boolean" &&
          Number.isInteger(c.width) &&
          c.width >= 140 &&
          c.width <= 390,
      ) &&
      Object.values(p.personal).every(
        (v) =>
          v &&
          typeof v === "object" &&
          Object.entries(v).every(
            ([field, ns]) =>
              Array.isArray(ns) &&
              ns.length > 0 &&
              ns.length <= 8 &&
              ns.every(
                (n, i) =>
                  Number.isInteger(n) &&
                  n >= 0 &&
                  n < (field.endsWith("4") ? 32 : 128) &&
                  (!i || ns[i - 1] < n),
              ),
          ),
      )
    )
      return p;
  } catch {
    /* Storage may be disabled. */
  }
  return empty;
}
function summary(s: Space) {
  return s.members.map((m) => (
    <div key={m.fabric + m.vrf}>
      <b>{memberLabel(m)}</b>　{m.vrf}　L3VNI {vniLabel(m)}
    </div>
  ));
}
function Workspace({ a, sharing }: { a: Access; sharing: Props["sharing"] }) {
  const { view } = a;
  const id = "alred.ipam.1." + view.user;
  const [prefs, setPrefs] = useState(() => preferences(id)),
    [storageError, setStorageError] = useState(false);
  const [layer, setLayer] = useState<Layer | "">(""),
    [key, setKey] = useState(""),
    [cidr, setCidr] = useState(""),
    [group, setGroup] = useState<Grouping>({}),
    [diagram, setDiagram] = useState(false),
    [search, setSearch] = useState<Search>({ query: "", fabric: "", af: 4 }),
    [pos, setPos] = useState<Position>(initial);
  const [modal, setModal] = useState(""),
    [selected, select] = useState<Space>(),
    [pair, setPair] = useState<Member[]>([]);
  const job = useExport(a);
  const origin = useRef<{
    key: string;
    layer: Layer | "";
    cidr: string;
    search: Search;
    pos: Position;
    group: Grouping;
    top: number;
    offsets: [number, number][];
    trigger: number;
  }>();
  const root = useRef<HTMLElement>(null);
  const spaces = view.spaces,
    space = spaces.find((s) => s.key === key);
  const { af, query, fabric } = search;
  const available = spaces.filter((s) => !layer || s.layer === layer);
  const visible = available.filter(
    (s) => !fabric || s.members.some((m) => m.fabric === fabric),
  );
  const active = space && space.segments.find((t) => t.cidr === cidr);
  const target = key || layer || "vrfs";
  const favorites = prefs.filters[target] || [];
  const columns = prefs.columns[target] || { pin: true, width: 172 };
  const config = (s: Space, m?: Member) => hierarchy(s, af, prefs.personal, m);
  const q = query.toLowerCase().trim();
  const matches = (s: Space) =>
    [
      s.name,
      layers[s.layer],
      ...s.members.flatMap((m) => [m.name, m.site, m.vrf, String(m.vni ?? "")]),
    ].some((v) => v.toLowerCase().includes(q));
  const items = (s: Space, totals = false) =>
    s.segments.filter(
      (t) =>
        t.af === af &&
        (totals || !fabric || t.placements.some((p) => p.fabric === fabric)) &&
        (totals ||
          matches(s) ||
          t.cidr.includes(q) ||
          t.hosts.some((h) => h.ip.includes(q)) ||
          t.placements.some((p) => p.interface.toLowerCase().includes(q))),
    );
  const filtered = visible.filter((s) => matches(s) || items(s).length);
  const choices = space ? [space] : filtered;
  const fab = [
    ...new Map(
      available.flatMap((s) => s.members).map((m) => [m.fabric, m]),
    ).values(),
  ];
  function save(next: Prefs) {
    setPrefs(next);
    try {
      localStorage.setItem(id, JSON.stringify(next));
      setStorageError(false);
    } catch {
      setStorageError(true);
    }
  }
  function saveColumn(next: Partial<typeof columns>) {
    save({
      ...prefs,
      columns: { ...prefs.columns, [target]: { ...columns, ...next } },
    });
  }
  function favorite(list: Search[]) {
    save({ ...prefs, filters: { ...prefs.filters, [target]: list } });
  }
  function filter(next: Partial<Search>) {
    setGroup({});
    setSearch({ ...search, ...next });
    setCidr("");
    setPos(initial);
    if (
      next.fabric &&
      space &&
      !space.members.some((m) => m.fabric === next.fabric)
    )
      setKey("");
  }
  function choose(s: Space, next: Grouping) {
    visit(s);
    setGroup(next);
  }
  function visit(s: Space, t?: Segment, ip?: string) {
    if (space !== s || !t || diagram) setGroup({});
    setKey(s.key);
    setLayer(s.layer);
    const family =
      t?.af ??
      (s.segments.some((r) => r.af === af) ? af : (s.segments[0]?.af ?? af));
    setSearch({
      ...search,
      query: layer && !ip ? query : "",
      af: family,
      fabric: s.members.some((m) => m.fabric === fabric) ? fabric : "",
    });
    setCidr(t?.cidr || "");
    setDiagram(false);
    setPos(initial);
    if (ip && t) {
      const full = t.af === 4;
      const page = full
        ? Number((cidrBound(ip + "/32")![0] - cidrBound(t.cidr)![0]) / 256n)
        : 0;
      setPos({ full, page, query: "=" + ip });
    }
  }
  function graph(s: Space) {
    const offsets = Array.from(
      root.current!.querySelectorAll<HTMLElement>(".ip-scroll,.ip-tree"),
      (el) => [el.scrollTop, el.scrollLeft] as [number, number],
    );
    const trigger = Array.from(
      root.current!.querySelectorAll("button"),
    ).indexOf(document.activeElement as HTMLButtonElement);
    origin.current = {
      layer,
      key,
      cidr,
      search,
      pos,
      group,
      top: window.scrollY,
      offsets,
      trigger,
    };
    if (s !== space) visit(s);
    else if (query) setSearch({ ...search, query: "" });
    setDiagram(true);
  }
  function restore() {
    if (!diagram) return;
    setDiagram(false);
    const o = origin.current;
    if (!o) return;
    setKey(o.key);
    setLayer(o.layer);
    setSearch(o.search);
    setCidr(o.cidr);
    setPos(o.pos);
    setGroup(o.group);
    requestAnimationFrame(() => {
      root.current
        ?.querySelectorAll<HTMLElement>(".ip-scroll,.ip-tree")
        .forEach((el, i) => {
          if (o.offsets[i]) {
            el.scrollTop = o.offsets[i][0];
            el.scrollLeft = o.offsets[i][1];
          }
        });
      root.current
        ?.querySelectorAll("button")
        [o.trigger]?.focus({ preventScroll: true });
      window.scrollTo(0, o.top);
    });
  }
  const close = () => setModal("");
  const settings = (s?: Space) => {
    select(s);
    setModal("settings");
  };
  const link = (members: Member[]) => {
    setPair(members);
    setModal("link");
  };
  const levels =
    space &&
    config(
      space,
      space.members.find((m) => m.fabric === fabric),
    );
  const membership = spaces.flatMap((s) => s.members);
  const all = !!layer && !space;
  const incomplete = view.generations.at(-1)?.incomplete;
  return (
    <section ref={root} className="ipam-view" aria-label="IP アドレス管理">
      <header className="ip-row">
        <h2>IP アドレス管理</h2>
        <div className="ip-tabs">
          {(["", "overlay", "underlay", "management"] as const).map((l) => (
            <button
              key={l}
              aria-pressed={layer === l}
              onClick={() => {
                setLayer(l);
                setGroup({});
                setDiagram(false);
                setCidr("");
                setSearch({ query: "", fabric: "", af: 4 });
                setPos(initial);
                const next = spaces.filter((s) => s.layer === l);
                setKey(l === "overlay" && next.length === 1 ? next[0].key : "");
              }}
            >
              {l ? layers[l] : "VRF 一覧"}
            </button>
          ))}
        </div>
        <span className="ip-fill" />
        <button className="primary" onClick={() => setModal("export")}>
          出力
        </button>
        <button onClick={() => settings(space)}>IPAM 設定</button>
      </header>
      {modal !== "export" && <Progress job={job} />}
      {storageError && (
        <p role="alert">
          個人設定はこの画面でのみ有効です。ブラウザーの保存設定を確認してください。
        </p>
      )}
      {view.lab && (
        <p className="ip-band">
          仮想ラボ ／ 本番観測とは別管理　
          {view.lab_ranges.map((r) => "保護範囲 " + r).join("・")}
        </p>
      )}
      {(!view.coverage.complete || !!view.notices.length) && (
        <details
          className={
            incomplete || !view.coverage.complete ? "ip-warning" : "ip-note"
          }
        >
          <summary>
            {incomplete
              ? "最新の収集結果に未確認の項目があります"
              : !view.coverage.complete
                ? "構成情報に未確認の項目があります"
                : "履歴の表示・比較範囲について"}
          </summary>
          {[...view.notices, ...view.coverage.issues.map((i) => i.message)].map(
            (n, i) => (
              <p key={i}>{n}</p>
            ),
          )}
        </details>
      )}
      {!layer ? (
        <>
          <div className="ip-summary">
            <div>
              VRF・アドレス空間<b>{spaces.length}</b>共有{" "}
              {spaces.filter((s) => s.shared).length}
            </div>
            <div>
              Fabric<b>{fab.length}</b>基盤・拠点{" "}
              {new Set(fab.map((m) => m.site_id)).size}
            </div>
            <div>
              共有 VRF の配置
              <b>
                {spaces
                  .filter((s) => s.shared)
                  .reduce((n, s) => n + s.members.length, 0)}
              </b>
              登録済みの配置
            </div>
            <div>
              L3VNI 未確認
              <b>
                {
                  spaces
                    .filter((s) => s.layer === "overlay")
                    .flatMap((s) => s.members)
                    .filter((m) => !m.vni).length
                }
              </b>
              Overlay の配置
            </div>
          </div>
          <div className="ip-row ip-band">
            <strong>Fabric 間の VRF 紐付け</strong>
            <span className="ip-fill">名前または L3VNI 番号が一致する候補</span>
            {membership.some((m) => m.manage) && (
              <button onClick={() => link([])}>手動で選択</button>
            )}
            <button onClick={() => setModal("candidates")}>
              候補を確認　{view.candidates.length}
              {view.candidates_truncated ? "＋" : ""}
            </button>
          </div>
        </>
      ) : (
        <div className="ip-row ip-band">
          <label>
            {layers[layer]}
            <select
              aria-label="対象 VRF"
              value={key}
              onChange={(e) => {
                const value = e.target.value;
                const chosen = spaces.find((s) => s.key === value);
                setKey(value);
                filter({
                  query: "",
                  af:
                    chosen && !chosen.segments.some((t) => t.af === af)
                      ? (chosen.segments[0]?.af ?? af)
                      : af,
                });
                if (!value) setDiagram(false);
              }}
            >
              {!diagram && (
                <option value="">
                  {layer === "overlay" ? "VRF を選択" : "全 Fabric 表"}
                </option>
              )}
              {visible.map((s) => (
                <option key={s.key} value={s.key}>
                  {s.name} ／ {s.members.map((m) => m.name).join("・")}
                </option>
              ))}
            </select>
          </label>
          <span className="ip-fill" />
          <div className="ip-switch">
            <button aria-pressed={!diagram} onClick={restore}>
              一覧
            </button>
            <button
              aria-pressed={diagram}
              disabled={!space}
              onClick={() => space && !diagram && graph(space)}
            >
              ブロック図
            </button>
          </div>
        </div>
      )}
      <div className="ip-row ip-search">
        {!diagram && (
          <input
            type="search"
            className="ip-fill"
            placeholder="VRF・Fabric・拠点・L3VNI・IP を検索"
            aria-label="IPAM 検索"
            value={query}
            maxLength={128}
            onChange={(e) => filter({ query: e.target.value })}
          />
        )}
        {!diagram && (
          <select
            aria-label="Fabric 絞り込み"
            value={fabric}
            onChange={(e) => filter({ fabric: e.target.value })}
          >
            <option value="">全 Fabric</option>
            {fab.map((m) => (
              <option key={m.fabric} value={m.fabric}>
                {memberLabel(m)}
              </option>
            ))}
          </select>
        )}
        <div className="ip-switch">
          {[4, 6].map((n) => (
            <button
              key={n}
              aria-pressed={af === n}
              onClick={() => filter({ af: n })}
            >
              IPv{n}
            </button>
          ))}
        </div>
        {!diagram && (
          <>
            <button onClick={() => filter({ query: "", fabric: "" })}>
              条件解除
            </button>
            <button onClick={() => setModal("filters")}>
              検索条件（{favorites.length}）
            </button>
          </>
        )}
      </div>
      {!layer && (
        <div className="ip-panel">
          <h3>
            VRF 一覧　<small>{filtered.length} 件</small>
          </h3>
          <div className="ip-scroll ip-vrfs" tabIndex={0}>
            <table>
              <thead>
                <tr>
                  <th>VRF・アドレス空間</th>
                  <th>種別</th>
                  <th>配置先・ローカル VRF・L3VNI</th>
                  <th>実セグメント</th>
                  <th>集約単位</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((s) => (
                  <tr key={s.key}>
                    <td>
                      <button className="ip-link" onClick={() => visit(s)}>
                        {s.name}
                      </button>
                      <br />
                      <small>
                        {s.shared
                          ? "共有"
                          : s.members[0].vrf_id
                            ? "ローカル"
                            : "管理外"}
                      </small>
                    </td>
                    <td>{layers[s.layer]}</td>
                    <td>{summary(s)}</td>
                    <td>
                      {items(s).length} 件<br />
                      {items(s)
                        .slice(0, 1)
                        .map((t) => (
                          <button
                            className="ip-link"
                            key={t.cidr}
                            onClick={() => visit(s, t)}
                          >
                            {t.cidr}
                          </button>
                        ))}
                    </td>
                    <td>
                      {listLengths(config(s).lengths)}
                      <br />
                      <small>{config(s).source}</small>
                    </td>
                    <td>
                      <button onClick={() => graph(s)}>ブロック図</button>{" "}
                      <button onClick={() => settings(s)}>設定</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
      {!choices.length && (
        <p>
          対象の記録がありません。表示範囲と検索条件、保存済み Config
          を確認してください。
        </p>
      )}
      {layer && space && (
        <div className="ip-row">
          <div className="ip-fill">{summary(space)}</div>
          {fabric && space.shared && (
            <small>
              選択 Fabric の実セグメントを表示。利用数は共有 VRF 全体です。
            </small>
          )}
          <small>
            {levels?.source} ／ {listLengths(levels!.lengths)}
          </small>
          {(!!space.ranges.length || !!space.unplaced.length) && (
            <details>
              <summary>プール・予約・未分類</summary>
              {space.ranges.map((r, i) => (
                <p key={i}>
                  {r.kind} {r.cidr} {r.state}
                </p>
              ))}
              {space.unplaced.map((f, i) => (
                <p key={i}>
                  {f.ip}　{f.source}　{stamp(f.at)}
                  {"origin" in f && (
                    <>
                      　経路リーク　{f.origin || "取込元未確認"} → {f.vrf}
                      （参考のみ）
                    </>
                  )}
                </p>
              ))}
            </details>
          )}
        </div>
      )}
      {diagram && space ? (
        <Blocks
          key={key + af}
          s={space}
          items={items(space, true)}
          af={af}
          lengths={levels!.lengths}
          initial={cidr || group.parent}
          go={(s, ip) => visit(space, s, ip)}
        />
      ) : (
        layer && (
          <div className={all ? "" : "ip-layout"}>
            {space && (
              <Tree
                selected={active?.cidr ?? group.parent}
                selectGroup={
                  layer === "underlay" || layer === "overlay"
                    ? (parent) => choose(space, { parent })
                    : undefined
                }
                items={items(space)}
                lengths={levels!.lengths}
                open={(t) => visit(space, t)}
              />
            )}
            {active && space ? (
              <Hosts
                key={key + cidr}
                a={a}
                t={active}
                s={space}
                job={job}
                pos={pos}
                change={setPos}
                width={columns.width}
                pin={columns.pin}
                setWidth={(width) => saveColumn({ width })}
                setPin={(pin) => saveColumn({ pin })}
                back={() => setCidr("")}
              />
            ) : (
              <section className="ip-panel">
                <h3>
                  {layer === "underlay"
                    ? all
                      ? "Fabric 別の集約一覧"
                      : "Underlay 一覧"
                    : all
                      ? layer === "overlay"
                        ? "配置別の集約一覧"
                        : "配置別の実セグメント"
                      : "セグメント一覧"}
                </h3>
                {choices.map((s) => (
                  <section key={s.key}>
                    {all && (
                      <div className="ip-row ip-band">
                        <button className="ip-link" onClick={() => visit(s)}>
                          {s.name}
                        </button>
                        <div className="ip-fill">{summary(s)}</div>
                        <button onClick={() => graph(s)}>ブロック図</button>
                      </div>
                    )}
                    <SegmentRows
                      items={items(s)}
                      scope={items(s, true)}
                      lengths={
                        s.layer === "underlay" || s.layer === "overlay"
                          ? (levels ?? config(s)).lengths
                          : undefined
                      }
                      group={group}
                      listPage={group.listPages?.[s.key]}
                      changeListPage={(page) =>
                        setGroup({
                          ...group,
                          listPages: { ...group.listPages, [s.key]: page },
                        })
                      }
                      choose={(g) => choose(s, g)}
                      open={(t, ip) => visit(s, t, ip)}
                    />
                  </section>
                ))}
              </section>
            )}
          </div>
        )
      )}
      {modal === "settings" && (
        <HierarchyForm
          space={selected}
          a={a}
          personal={prefs.personal}
          save={(personal) => {
            setGroup({});
            save({ ...prefs, personal });
          }}
          close={close}
        />
      )}
      {modal === "export" && (
        <ExportForm a={a} s={space} close={close} job={job} />
      )}
      {modal === "filters" && (
        <Dialog title="検索条件" close={close}>
          <p>
            このブラウザーに対象別で保存します。検索語に秘密情報を入力しないでください。
          </p>
          <button
            onClick={() =>
              favorite(
                [
                  search,
                  ...favorites.filter(
                    (v) => JSON.stringify(v) !== JSON.stringify(search),
                  ),
                ].slice(0, 12),
              )
            }
          >
            現在の条件を保存
          </button>
          {favorites.map((f, i) => (
            <div className="ip-row" key={i}>
              <button
                onClick={() => {
                  filter(f);
                  close();
                }}
              >
                IPv{f.af} ／ {f.fabric || "全 Fabric"} ／ {f.query || "すべて"}
              </button>
              <button
                onClick={() => favorite(favorites.filter((_, n) => i !== n))}
              >
                削除
              </button>
            </div>
          ))}
        </Dialog>
      )}
      {modal === "link" && (
        <Dialog title="Fabric 間の VRF 紐付け" close={close}>
          {sharing(pair)}
        </Dialog>
      )}
      {modal === "candidates" && (
        <Dialog title="紐付け候補" close={close}>
          <p>
            共有設定を保存するまでは独立した空間です。経路の接続や VNI
            の変更は行いません。
          </p>
          {!view.candidates.length && <p>一致する候補はありません。</p>}
          {view.candidates.map((c) => {
            const members = [c.left, c.right].map(
              (k) => spaces.find((s) => s.key === k)!.members[0],
            );
            return (
              <article key={c.left + c.right}>
                <b>{c.reason} 一致</b>
                {members.map((m) => (
                  <p key={m.fabric}>
                    {memberLabel(m)} ／ {m.vrf} ／ L3VNI {vniLabel(m)}
                  </p>
                ))}
                {members.every((m) => m.manage && m.vrf_id) ? (
                  <button onClick={() => link(members)}>共有設定を確認</button>
                ) : (
                  <small>両方の VRF の登録と管理権限が必要です。</small>
                )}
              </article>
            );
          })}
        </Dialog>
      )}
    </section>
  );
}
