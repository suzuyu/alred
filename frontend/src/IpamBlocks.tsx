import React, { useMemo, useState } from "react";
import { cidrBound, format } from "./LabNetworkInput";
import {
  Space,
  Segment,
  bits,
  roots,
  within,
  prefix,
  labels,
  pageHosts,
} from "./ipamModel";

function percent(value: bigint, target: bigint) {
  // Match Decimal's round-half-even even for a /64 or a tied hundredth.
  const scaled = value * 10000n;
  const quotient = scaled / target,
    remainder = 2n * (scaled % target);
  const rounded =
    quotient +
    (remainder > target || (remainder === target && quotient % 2n === 1n)
      ? 1n
      : 0n);
  return (Number(rounded) / 100).toFixed(2);
}

export function Usage({
  s,
  compact = false,
}: {
  s: Pick<Segment, "stats">;
  compact?: boolean;
}) {
  const t = s.stats;
  const width = (n: number) => (100 * n) / Number(t.target) + "%";
  return (
    <div className="ip-usage">
      {!compact && <strong>ホスト利用状況　対象 {t.target} IP</strong>}
      <div className="ip-bar" aria-hidden>
        <i style={{ width: width(t.used) }} />
        <b style={{ width: width(t.reference) }} />
      </div>
      <div className="ip-stats">
        <span>
          利用記録 <b>{t.used}</b>（{t.rate}%）
        </span>
        <span>
          参考のみ <b>{t.reference}</b>（
          {percent(BigInt(t.reference), BigInt(t.target))}%）
        </span>
        <span>
          未観測 <b>{t.unseen}</b>（
          {percent(BigInt(t.unseen), BigInt(t.target))}%）
        </span>
      </div>
      {!compact && (
        <small>未観測には未確認の割当が含まれる可能性があります。</small>
      )}
    </div>
  );
}
// The backend assigns each address and real boundary to the most specific
// segment. Personal display lengths never change that ownership.
function aggregate(cidr: string, rows: Segment[]) {
  const [start, end] = cidrBound(cidr)!;
  const total = end - start + 1n;
  let area = 0n,
    excluded = 0n,
    used = 0,
    reference = 0;
  for (const t of rows) {
    area += BigInt(t.coverage.area);
    excluded += BigInt(t.coverage.excluded);
    used += t.stats.used;
    reference += t.stats.reference;
  }
  const target = total - excluded;
  const unseen = target - BigInt(used + reference);
  const rate = percent(BigInt(used), target);
  return {
    area,
    inside: unseen - (total - area),
    outside: total - area,
    stats: {
      used,
      reference,
      rate,
      target: String(target),
      unseen: String(unseen),
    },
  };
}

function GroupUsage({ cidr, segments }: { cidr: string; segments: Segment[] }) {
  const group = aggregate(cidr, segments);
  return (
    <div className="ip-group-usage">
      <strong>
        {group.stats.used} / {group.stats.target} IP
      </strong>
      <Usage s={group} compact />
      <details>
        <summary>実セグメントの占有範囲 {String(group.area)} IP</summary>
        実範囲内未観測 {String(group.inside)} IP　範囲外未確認{" "}
        {String(group.outside)} IP
        <br />
        未観測には予約・未確認の割当を含む場合があります。
      </details>
    </div>
  );
}

function partition(rows: Segment[], n?: number) {
  const leaves = rows.filter((s) => n === undefined || bits(s.cidr) <= n);
  const groups = new Map<string, Segment[]>();
  for (const s of rows) {
    if (n === undefined || bits(s.cidr) <= n) continue;
    const key = prefix(s.cidr, n);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(s);
  }
  // An exact real CIDR with children belongs inside the matching group.
  for (const t of leaves) groups.get(t.cidr)?.unshift(t);
  return { leaves: leaves.filter((t) => !groups.has(t.cidr)), groups };
}

export type Grouping = {
  parent?: string;
  length?: number;
  page?: number;
  listPages?: Record<string, number>;
};
const segmentPageSize = 256;

export function SegmentRows({
  items,
  scope = items,
  lengths,
  group,
  choose,
  open,
  embedded = false,
  listPage = 0,
  changeListPage,
}: {
  items: Segment[];
  scope?: Segment[];
  lengths?: number[];
  group: Grouping;
  choose: (g: Grouping) => void;
  open: (t: Segment, ip?: string) => void;
  embedded?: boolean;
  listPage?: number;
  changeListPage: (page: number) => void;
}) {
  const parent =
    lengths && group.parent && lengths.includes(bits(group.parent))
      ? group.parent
      : "";
  const n = parent
    ? lengths?.find((x) => x > bits(parent))
    : group.length === -1
      ? undefined
      : group.length !== undefined && lengths?.includes(group.length)
        ? group.length
        : lengths?.at(-1);
  const rows = parent ? items.filter((s) => within(parent, s.cidr)) : items;
  const { groups, leaves: actual } = partition(rows, n);
  const totals = scope === items ? groups : partition(scope, n).groups;
  const hosts = !!parent && n === undefined;
  const isLink = (t: Segment) =>
    t.af === 4 ? bits(t.cidr) >= 31 : bits(t.cidr) >= 127 && !!t.hosts.length;
  const leaves = hosts ? actual.filter((t) => !isLink(t)) : actual;
  // A more specific real /32 owns its evidence, including on a /31 link.
  const singles = new Set(
    hosts
      ? actual
          .filter((t) => bits(t.cidr) === 32 && t.af === 4)
          .map((t) => t.cidr.split("/")[0])
      : [],
  );
  const addresses = hosts
    ? actual.filter(isLink).flatMap((t) =>
        pageHosts(t, t.af === 4, "", 0)
          .rows.filter((h) => bits(t.cidr) !== 31 || !singles.has(h.ip))
          .map((h) => ({ h, t })),
      )
    : [];
  const count = groups.size + leaves.length;
  const lastPage = Math.max(0, Math.ceil(count / segmentPageSize) - 1);
  const first = Math.min(listPage, lastPage) * segmentPageSize;
  const end = Math.min(count, first + segmentPageSize);
  const visibleGroups = [...groups].slice(first, end);
  const visibleLeaves = leaves.slice(
    Math.max(0, first - groups.size),
    Math.max(0, end - groups.size),
  );
  const pages = Math.ceil(addresses.length / 256);
  const page = Math.max(0, Math.min(group.page ?? 0, pages - 1));
  return (
    <>
      {lengths && !embedded && (
        <div className="ip-row ip-levels">
          {parent && (
            <button className="ip-link" onClick={() => choose({})}>
              ‹ 全体
            </button>
          )}
          {parent && <strong>{parent}</strong>}
          <small>表示単位</small>
          <div className="ip-switch">
            {lengths.map((l) => (
              <button
                key={l}
                aria-pressed={l === n}
                onClick={() => choose({ length: l })}
              >
                /{l}
              </button>
            ))}
            <button
              aria-pressed={!hosts && n === undefined}
              onClick={() => choose({ length: -1 })}
            >
              実セグメント
            </button>
          </div>
        </div>
      )}
      {parent && rows.length > 0 && (
        <GroupUsage
          cidr={parent}
          segments={scope.filter((t) => within(parent, t.cidr))}
        />
      )}
      {lastPage > 0 && (
        <div className="ip-row">
          <span aria-live="polite">
            セグメント {first + 1}～{end} / {count} 行
          </span>
          <button
            disabled={!first}
            onClick={() => changeListPage(first / segmentPageSize - 1)}
          >
            前のセグメント
          </button>
          <button
            disabled={end === count}
            onClick={() => changeListPage(first / segmentPageSize + 1)}
          >
            次のセグメント
          </button>
        </div>
      )}
      {visibleGroups.length > 0 && (
        <div className="ip-scroll">
          <table className="ip-groups" aria-label="集約ブロック">
            <thead>
              <tr>
                <th>集約ブロック</th>
                <th>実セグメント</th>
                <th>ホスト利用状況</th>
              </tr>
            </thead>
            <tbody>
              {visibleGroups.map(([key, segments]) => {
                const all = totals.get(key) ?? segments;
                const counts = new Map<number, number>();
                for (const t of all) {
                  const len = bits(t.cidr);
                  counts.set(len, (counts.get(len) ?? 0) + 1);
                }
                return (
                  <tr key={key}>
                    <td>
                      <button
                        className="ip-link"
                        onClick={() => choose({ parent: key })}
                      >
                        {key}
                      </button>
                    </td>
                    <td>
                      <b>{all.length} 件</b>
                      <br />
                      {[...counts]
                        .sort(([a], [b]) => a - b)
                        .map(([l, count]) => "/" + l + " × " + count)
                        .join("　")}
                    </td>
                    <td>
                      <GroupUsage cidr={key} segments={all} />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {addresses.length > 0 && (
        <>
          <div className="ip-row">
            <strong>ホスト IP　{addresses.length} 行</strong>
            {pages > 1 && (
              <>
                <button
                  disabled={!page}
                  onClick={() => choose({ ...group, page: page - 1 })}
                >
                  前へ
                </button>
                {page + 1} / {pages}
                <button
                  disabled={page + 1 >= pages}
                  onClick={() => choose({ ...group, page: page + 1 })}
                >
                  次へ
                </button>
              </>
            )}
          </div>
          <div className="ip-scroll">
            <table aria-label="集約内のホスト IP">
              <thead>
                <tr>
                  <th>ホスト IP</th>
                  <th>状態</th>
                  <th>機器・IF</th>
                  <th>実セグメント</th>
                </tr>
              </thead>
              <tbody>
                {addresses
                  .slice(page * 256, (page + 1) * 256)
                  .map(({ t, h }) => (
                    <tr key={t.cidr + h.ip}>
                      <td>
                        <button
                          className="ip-link"
                          onClick={() => open(t, h.ip)}
                        >
                          {h.ip}/{t.af === 4 ? 32 : 128}
                        </button>
                      </td>
                      <td>
                        <span data-kind={h.status}>{labels[h.status]}</span>
                      </td>
                      <td>
                        {[
                          ...new Set(
                            h.evidence.map((f) =>
                              [f.host, f.interface].filter(Boolean).join(" · "),
                            ),
                          ),
                        ].join("、") || "—"}
                      </td>
                      <td>
                        <button
                          className="ip-link"
                          aria-label={h.ip + " の実セグメント " + t.cidr}
                          onClick={() => open(t)}
                        >
                          {t.cidr}
                        </button>
                      </td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      {visibleLeaves.map((t) => (
        <div className="ip-segment" key={t.cidr}>
          <div>
            <button className="ip-link" onClick={() => open(t)}>
              {t.cidr}
            </button>
            <small>
              {[...new Set(t.placements.map((p) => p.origin))].join("・")}　
              {" ／ "}
              {t.placements[0]?.interface}
            </small>
          </div>
          <Usage s={t} compact />
        </div>
      ))}

      {!rows.length && <p>この条件の実セグメントはありません。</p>}
    </>
  );
}

function Branch({
  label,
  expanded,
  selected,
  children,
}: {
  label: React.ReactNode;
  expanded: boolean;
  selected: boolean;
  children: () => React.ReactNode;
}) {
  const [open, setOpen] = useState(expanded || selected);
  React.useEffect(() => {
    if (selected) setOpen(true);
  }, [selected]);
  return (
    <details
      open={open}
      onToggle={(e) => {
        if (e.target === e.currentTarget) setOpen(e.currentTarget.open);
      }}
    >
      <summary>{label}</summary>
      {open && children()}
    </details>
  );
}

export function Tree({
  selectGroup,
  selected,
  items,
  lengths,
  open,
}: {
  selectGroup?: (parent: string) => void;
  selected?: string;
  items: Segment[];
  lengths: number[];
  open: (s: Segment) => void;
}) {
  function branch(rows: Segment[], depth: number): React.ReactNode {
    const n = lengths[depth];
    const { leaves, groups } = partition(rows, n);
    return (
      <>
        {leaves.map((s) => (
          <button
            className="ip-link"
            key={s.cidr}
            aria-current={s.cidr === selected ? "true" : undefined}
            aria-label={"実セグメント " + s.cidr}
            onClick={() => open(s)}
          >
            {s.cidr} <small>実</small>
          </button>
        ))}
        {[...groups].map(([key, list]) => {
          const label = (
            <>
              {key} <small>集約 · {list.length}</small>
            </>
          );
          const button = selectGroup ? (
            <button
              className="ip-link"
              aria-current={selected === key ? "true" : undefined}
              aria-label={"集約 " + key}
              onClick={(e) => {
                e.preventDefault();
                selectGroup(key);
              }}
            >
              {label}
            </button>
          ) : (
            label
          );
          return selectGroup &&
            depth === lengths.length - 1 &&
            list.every((t) => bits(t.cidr) >= (t.af === 4 ? 31 : 127)) ? (
            <React.Fragment key={key}>{button}</React.Fragment>
          ) : (
            <Branch
              key={key}
              label={button}
              expanded={
                depth < lengths.length - 1 && items.length <= segmentPageSize
              }
              selected={!!(selected && within(key, selected))}
            >
              {() => branch(list, depth + 1)}
            </Branch>
          );
        })}
      </>
    );
  }
  return (
    <aside className="ip-panel ip-tree">
      <h3>アドレス階層</h3>
      {branch(items, 0)}
    </aside>
  );
}
type Props = {
  s: Space;
  items: Segment[];
  af: number;
  lengths: number[];
  initial?: string;
  go: (segment: Segment, ip?: string) => void;
};
export function Blocks({ s, items, af, lengths, initial, go }: Props) {
  const [trail, setTrail] = useState<string[]>(initial ? [initial] : []),
    [empty, setEmpty] = useState(false),
    [custom, setCustom] = useState(
      s.layer === "underlay" || s.layer === "overlay",
    ),
    [page, setPage] = useState(0),
    [listPage, setListPage] = useState(0);
  const net = trail.at(-1);
  function navigate(path: string[]) {
    setPage(0);
    setListPage(0);
    setTrail(path);
  }
  const drill = (cidr: string) => navigate([...trail, cidr]);
  const explicit = items.find((t) => t.cidr === net);
  const assigned = useMemo(
    () => items.map((t) => ({ segment: t, bounds: cidrBound(t.cidr)! })),
    [items],
  );
  const publicItems =
    af === 4 ? items.filter((t) => !roots.some((r) => within(r, t.cidr))) : [];
  const registered = [
    ...new Set(
      s.ranges
        .filter(
          (r) => r.kind === "プール" && r.cidr.includes(":") === (af === 6),
        )
        .map((r) => r.cidr),
    ),
  ];
  const real = (list: Segment[]) => (
    <div className="ip-cards">
      {list.map((t) => (
        <article key={t.cidr}>
          <button className="ip-link" onClick={() => drill(t.cidr)}>
            {t.cidr}
          </button>
          <Usage compact s={t} />
        </article>
      ))}
    </div>
  );
  function childLength(base: string) {
    const n = bits(base);
    return Math.min(
      n + 8,
      (custom ? lengths : [16, 24]).find((k) => k > n) ?? 32,
    );
  }
  function cells(base: string) {
    const [start] = cidrBound(base)!;
    const n = bits(base);
    const next = childLength(base);
    const count = 2 ** (next - n);
    const step = 2n ** BigInt(32 - next);
    const result = [];
    const hosts = new Map(
      assigned.flatMap(({ segment }) =>
        segment.hosts.map((h) => [h.ip, h] as const),
      ),
    );
    for (let i = 0; i < count; i++) {
      const left = start + BigInt(i) * step,
        right = left + step - 1n;
      const matches = assigned.filter(
        ({ bounds }) => left <= bounds[1] && right >= bounds[0],
      );
      const ip = format(Number(left)),
        key = ip + "/" + next;
      const exact = matches.find((m) => m.segment.cidr === key)?.segment;
      const one = matches.reduce<Segment | undefined>(
        (best, m) =>
          !best || bits(m.segment.cidr) > bits(best.cidr) ? m.segment : best,
        undefined,
      );
      const host = hosts.get(ip);
      const edge = one?.edges.indexOf(ip) ?? -1;
      const group =
        next < 32 && matches.some((m) => bits(m.segment.cidr) > next)
          ? aggregate(
              key,
              matches.map((m) => m.segment).filter((t) => bits(t.cidr) >= next),
            )
          : undefined;
      const info =
        next === 32
          ? edge >= 0
            ? ["ネットワーク", "ブロードキャスト"][edge] +
              (host ? "・記録あり" : "")
            : host
              ? labels[host.status]
              : one
                ? "未観測"
                : "対象外"
          : group
            ? group.stats.used + " IP・" + group.stats.rate + "%"
            : exact
              ? exact.stats.rate + "%"
              : matches.length
                ? matches.length + " 件"
                : "記録なし";
      result.push(
        <button
          key={key}
          disabled={next === 32 && !one}
          title={key + " " + info}
          aria-label={key + " " + info}
          data-kind={
            next === 32
              ? edge >= 0
                ? "edge"
                : host?.status
              : matches.length
                ? "allocated"
                : ""
          }
          onClick={() => (next === 32 && one ? go(one, ip) : drill(key))}
        >
          <b>
            {next === 32
              ? "." + ip.split(".").pop()
              : ip
                  .split(".")
                  .slice(0, Math.ceil(next / 8))
                  .join(".")}
          </b>
          <small>{info}</small>
        </button>,
      );
    }
    return (
      <>
        <div className="ip-row">
          <h4>
            {base}　→　/{next}（{count} 区画）
          </h4>
          <span className="ip-fill" />
          <div className="ip-legend">
            {next === 32 ? (
              <>
                <span data-kind="used">利用記録</span>
                <span data-kind="reference">参考のみ</span>
                <span>未観測</span>
                <span data-kind="edge">境界</span>
              </>
            ) : (
              <>
                <span data-kind="allocated">実セグメントあり</span>
                <span>記録なし</span>
              </>
            )}
          </div>
        </div>
        <div className="ip-grid" data-level={next}>
          {result}
        </div>
      </>
    );
  }
  const inside = net
    ? items.filter((t) => within(net, t.cidr) && t !== explicit)
    : [];
  const parent = net
    ? items.filter((t) => within(t.cidr, net) && t !== explicit)
    : [];
  const ipv6 = af === 6;
  return (
    <section className="ip-panel" aria-label="ブロック図">
      <div className="ip-row">
        <button onClick={() => navigate([])}>全体俯瞰</button>
        {trail.map((t, i) => (
          <button key={i} onClick={() => navigate(trail.slice(0, i + 1))}>
            {t}
          </button>
        ))}
        {!ipv6 && (
          <>
            <label>
              <input
                type="checkbox"
                checked={custom}
                onChange={(e) => {
                  setPage(0);
                  setListPage(0);
                  setCustom(e.target.checked);
                }}
              />{" "}
              設定連動
            </label>
            {!net && (
              <label>
                <input
                  type="checkbox"
                  checked={empty}
                  onChange={(e) => setEmpty(e.target.checked)}
                />{" "}
                記録なしの範囲も表示
              </label>
            )}
          </>
        )}
      </div>
      {!net && !ipv6 && (
        <>
          {roots
            .filter((r) => empty || items.some((t) => within(r, t.cidr)))
            .map((r) => (
              <section key={r}>{cells(r)}</section>
            ))}
          {publicItems.length > 0 && (
            <>
              <h4>Public IP・その他の登録範囲</h4>
              {real(publicItems)}
            </>
          )}
        </>
      )}
      {!net && ipv6 && (
        <>
          <h4>IPv6 登録範囲</h4>
          {registered.map((r) => (
            <button key={r} onClick={() => drill(r)}>
              {r}
            </button>
          ))}
          {real(
            items.filter(
              (t) => !registered.some((r) => r !== t.cidr && within(r, t.cidr)),
            ),
          )}
        </>
      )}
      {explicit && (
        <>
          <Usage s={explicit} />
          <button onClick={() => go(explicit)}>ホスト一覧へ</button>
        </>
      )}
      {net && !ipv6 && bits(net) < 32 && cells(net)}
      {net && ipv6 && explicit && (
        <>
          <h4>記録 IP ／128</h4>
          <div className="ip-cards">
            {explicit.hosts.map((h) => (
              <button key={h.ip} onClick={() => go(explicit, h.ip)}>
                {h.ip}/128　{labels[h.status]}
              </button>
            ))}
          </div>
        </>
      )}
      {net && !!parent.length && (
        <>
          <h4>所属する実セグメント</h4>
          {parent.map((t) => (
            <button key={t.cidr} onClick={() => go(t)}>
              {t.cidr}
            </button>
          ))}
        </>
      )}
      {net &&
        !!inside.length &&
        (s.layer === "underlay" || s.layer === "overlay" ? (
          <>
            <h4>範囲内の一覧</h4>
            <SegmentRows
              embedded
              listPage={listPage}
              changeListPage={setListPage}
              items={inside}
              scope={explicit ? [explicit, ...inside] : inside}
              lengths={
                ipv6
                  ? [bits(net), ...lengths.filter((l) => l > bits(net))]
                  : [bits(net), childLength(net)].filter((l) => l < 32)
              }
              group={{ parent: net, page }}
              open={go}
              choose={(g) =>
                g.parent && g.parent !== net
                  ? drill(g.parent)
                  : setPage(g.page ?? 0)
              }
            />
          </>
        ) : (
          <>
            <h4>範囲内の実セグメント</h4>
            {real(inside)}
          </>
        ))}
      {!items.length && <p>この範囲の実セグメントはありません。</p>}
    </section>
  );
}
